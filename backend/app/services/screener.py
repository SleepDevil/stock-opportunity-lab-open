from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import ast
import json
import math
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from app.config import AppConfig
from app.services.data_provider import AkShareProvider, MarketDataProvider
from app.services.learning import annotate_candidates_with_learning, call_with_timeout, read_learning_records_with_timeout
from app.services.name_theme import annotate_name_themes, detect_name_themes
from app.services.strategy import attach_buy_plan
from app.utils import json_records, normalize_trade_date

# 大盘弱势日需要防范次日抽血回调的纯防御/避险行业 ETF（酒ETF、红利ETF、银行ETF）。
DEFENSIVE_SECTOR_ETFS: set[str] = {"512690", "510880", "512800"}


NUMERIC_COLUMNS = [
    "最新价",
    "涨跌幅",
    "涨跌额",
    "成交量",
    "成交额",
    "振幅",
    "最高",
    "最低",
    "今开",
    "昨收",
    "量比",
    "换手率",
    "市盈率-动态",
    "市净率",
    "总市值",
    "流通市值",
    "涨速",
    "5分钟涨跌",
    "60日涨跌幅",
    "年初至今涨跌幅",
]

OUTPUT_COLUMNS = [
    "排名",
    "代码",
    "名称",
    "交易板块",
    "交易板块代码",
    "最新价",
    "涨跌幅",
    "成交额",
    "换手率",
    "量比",
    "总市值",
    "流通市值",
    "60日涨跌幅",
    "score",
    "名称题材",
    "名称联动确认",
    "学习样本数",
    "学习胜率%",
    "学习平均收益%",
    "学习动作",
    "学习提示",
    "机会标签",
    "计划低吸价",
    "计划买入上限",
    "突破确认价",
    "高开放弃价",
    "止损参考价",
    "第一止盈价",
    "单票仓位上限%",
    "单笔风险预算%",
    "行业",
    "上市时间",
    "买入策略",
    "走势点位",
]

ProgressCallback = Callable[[int, str], None]

REQUIRED_SCREEN_FACTORS = (
    "最新价",
    "涨跌幅",
    "成交额",
    "换手率",
    "量比",
    "总市值",
    "流通市值",
)

BOARD_LABELS = {
    "main": "主板",
    "startup": "创业板",
    "star": "科创板",
    "bse": "北交所",
    "unknown": "其他",
}


@dataclass
class ScreenRun:
    trade_date: str
    raw_count: int
    filtered_count: int
    target_count: int
    board_excluded_count: int
    excluded_boards: list[str]
    candidates: pd.DataFrame
    targets: pd.DataFrame
    report_paths: dict[str, str]


def run_screen(
    provider: MarketDataProvider,
    config: AppConfig,
    trade_date: str | None,
    refresh: bool,
    limit: int | None,
    enrich: bool,
    exclude_boards: list[str] | None = None,
    progress: ProgressCallback | None = None,
    include_trends: bool = True,
    require_complete_factors: bool = False,
) -> ScreenRun:
    def report(percent: int, message: str) -> None:
        if progress:
            progress(percent, message)

    normalized_date = normalize_trade_date(trade_date)
    excluded_board_codes = normalize_board_filters(exclude_boards)
    config.ensure_dirs()
    report(8, "读取全市场快照。")
    raw = provider.spot(normalized_date, refresh=refresh)
    if raw.attrs.get("stock_lab_cache_fallback"):
        report(12, "实时行情源暂不可用，已使用同日本地快照继续扫描。")
    elif raw.attrs.get("stock_lab_source") == "tencent_qt_spot":
        report(12, "东财实时行情源暂不可用，已使用腾讯全市场实时行情继续扫描。")
    elif raw.attrs.get("stock_lab_legacy_spot_fallback"):
        report(12, "东财实时行情源暂不可用，已使用 AkShare 旧版全 A 快照并结合最近缓存估算市值继续扫描。")
    report(20, f"快照读取完成：{len(raw)} 只股票，开始标准化。")
    normalized = normalize_spot(raw)
    if require_complete_factors:
        validate_required_screen_factors(normalized)
    report(30, "应用价格、成交额、换手率和市值筛选。")
    filtered, board_excluded_count = apply_filters(normalized, config, excluded_board_codes)
    report(42, f"筛选完成：{len(filtered)} 只入围，开始评分排序。")
    ranked = score_candidates(filtered, config)
    from app.services.news_theme import load_news_theme_scan, sources_as_of
    news = load_news_theme_scan(config, normalized_date) or {}
    sources = sources_as_of(news.get("source_items", []), normalized_date, before_time="15:00")
    ranked = annotate_name_themes(ranked, detect_name_themes(normalized, normalized_date, sources))

    size = limit or config.screen.max_candidates
    if not ranked.empty:
        report(47, "叠加 V2 短线高股性洗盘点火与避险防抽血复筛。")
        ranked = rerank_with_v2_short_term_hunter(
            ranked,
            provider,
            config,
            normalized_date,
            max_eval=max(size * 3, 60),
            refresh=refresh,
        )
    report(52, "评分排序完成，读取策略学习记录。")
    learning_records = screen_learning_records(config, progress=progress, as_of_date=normalized_date)
    report(56, f"策略学习记录读取完成：{len(learning_records)} 条。")
    target_pool = prepare_monitor_pool(ranked, config, learning_records=learning_records, progress=progress, as_of_date=normalized_date)
    candidates = ranked.head(size).copy()
    candidates.insert(0, "排名", range(1, len(candidates) + 1))
    report(64, f"生成 Top {len(candidates)} 候选价格计划。")
    candidates = attach_buy_plan(candidates, config.strategy)
    candidates = annotate_candidates_with_learning(config, candidates, records=learning_records, as_of_date=normalized_date)
    report(68, f"候选学习提示已生成：{len(candidates)} 只，开始补充候选详情。")
    candidates = enrich_candidates(candidates, provider, progress=progress) if enrich and not candidates.empty else candidates
    if include_trends:
        report(70, f"拉取候选走势图：共 {len(candidates)} 只。")
        candidates = attach_trend_points(candidates, provider, normalized_date, refresh=refresh, progress=progress)
    else:
        report(70, "收盘自动任务跳过批量走势图，页面将按需加载。")
        candidates["走势点位"] = [[] for _ in range(len(candidates))]
    if "行业" not in candidates.columns:
        candidates["行业"] = ""
    if "上市时间" not in candidates.columns:
        candidates["上市时间"] = ""
    for column in OUTPUT_COLUMNS:
        if column not in candidates.columns:
            candidates[column] = None
    candidates = candidates[OUTPUT_COLUMNS]
    report(92, "写入本地 CSV/JSON/Markdown 报告。")
    report_paths = persist_screen(config, normalized_date, candidates, target_pool)
    report(95, "筛选报告已落盘。")
    return ScreenRun(
        trade_date=normalized_date,
        raw_count=len(raw),
        filtered_count=len(filtered),
        target_count=len(target_pool),
        board_excluded_count=board_excluded_count,
        excluded_boards=excluded_board_codes,
        candidates=candidates,
        targets=target_pool,
        report_paths=report_paths,
    )


def validate_required_screen_factors(df: pd.DataFrame) -> None:
    missing = [
        column
        for column in REQUIRED_SCREEN_FACTORS
        if column not in df.columns or pd.to_numeric(df[column], errors="coerce").notna().sum() == 0
    ]
    if missing:
        raise RuntimeError(f"全市场快照缺少量化筛选因子：{'、'.join(missing)}；本次不覆盖收盘报告")


def normalize_spot(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "代码" in out.columns:
        out["代码"] = out["代码"].astype(str).str.zfill(6)
        board_pairs = out["代码"].map(classify_board)
        out["交易板块代码"] = board_pairs.map(lambda item: item[0])
        out["交易板块"] = board_pairs.map(lambda item: item[1])
    for column in NUMERIC_COLUMNS:
        if column in out.columns:
            out[column] = pd.to_numeric(out[column], errors="coerce")
    return out


def screen_learning_records(config: AppConfig, progress: ProgressCallback | None = None, as_of_date: str | None = None) -> list[dict[str, Any]]:
    try:
        records = list(read_learning_records_with_timeout(config).values())
    except Exception as exc:
        if progress:
            progress(56, f"策略学习记录读取失败，已跳过学习提示：{type(exc).__name__}")
        records = []
    if as_of_date:
        from app.services.trade_review import completed_learning_records
        try:
            records.extend(call_with_timeout(lambda: completed_learning_records(config, as_of_date), 2))
        except Exception as exc:
            if progress:
                progress(56, f"完整交易记忆读取失败：{type(exc).__name__}，继续使用已读取样本。")
    return records


def normalize_board_filters(values: list[str] | None) -> list[str]:
    normalized: list[str] = []
    aliases = {
        "创业板": "startup",
        "双创创业": "startup",
        "科创板": "star",
        "双创科创": "star",
        "北交所": "bse",
        "主板": "main",
    }
    for value in values or []:
        code = aliases.get(str(value), str(value))
        if code in BOARD_LABELS and code not in normalized:
            normalized.append(code)
    return normalized


def classify_board(code: str) -> tuple[str, str]:
    normalized = str(code).strip().zfill(6)
    if normalized.startswith(("300", "301", "302")):
        return "startup", BOARD_LABELS["startup"]
    if normalized.startswith(("688", "689")):
        return "star", BOARD_LABELS["star"]
    if normalized.startswith(("4", "8", "920")):
        return "bse", BOARD_LABELS["bse"]
    if normalized.startswith(("000", "001", "002", "003", "600", "601", "603", "605")):
        return "main", BOARD_LABELS["main"]
    return "unknown", BOARD_LABELS["unknown"]


def filter_report_boards(frame: pd.DataFrame, exclude_boards: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    excluded = normalize_board_filters(exclude_boards)
    if not excluded or frame.empty:
        return frame.copy(), 0
    if "代码" not in frame.columns:
        raise ValueError("报告缺少股票代码，无法核对板块排除设置。")
    blocked = frame["代码"].astype(str).map(lambda code: classify_board(code)[0] in excluded)
    return frame.loc[~blocked].copy(), int(blocked.sum())


def apply_filters(df: pd.DataFrame, config: AppConfig, exclude_boards: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    screen = config.screen
    mask = pd.Series(True, index=df.index)
    mask &= ~df["名称"].astype(str).str.contains(screen.exclude_name_regex, regex=True, na=False)
    mask &= df["最新价"].between(screen.min_price, screen.max_price)
    mask &= df["成交额"] >= screen.min_amount
    mask &= df["换手率"].between(screen.min_turnover, screen.max_turnover)
    mask &= df["量比"] >= screen.min_volume_ratio
    mask &= df["流通市值"].between(screen.min_float_market_cap, screen.max_float_market_cap)
    mask &= df["总市值"].between(screen.min_total_market_cap, screen.max_total_market_cap)
    mask &= df["涨跌幅"].between(screen.min_pct_change, screen.max_pct_change)
    mask &= df["最新价"].notna()
    mask &= df["成交额"].notna()
    # V2 过滤买不进的一字涨停板（开盘=最高=最低且涨幅 >= 9.5%）。
    if {"今开", "最高", "最低", "涨跌幅"}.issubset(df.columns):
        one_line_lu = (
            (df["涨跌幅"] >= 9.5)
            & (df["今开"] > 0)
            & (df["今开"] == df["最低"])
            & (df["最高"] == df["最低"])
        )
        mask &= ~one_line_lu
    # V2 过滤盘中严重冲高回落出货长上影线（收盘较日内最高回落超过 -3.0%）。
    if {"最新价", "最高"}.issubset(df.columns):
        high_px = pd.to_numeric(df["最高"], errors="coerce")
        close_px = pd.to_numeric(df["最新价"], errors="coerce")
        pullback_pct = (close_px / high_px.where(high_px > 0) - 1.0) * 100.0
        mask &= pullback_pct.isna() | (pullback_pct >= -3.0)
    filtered = df[mask].copy()
    if not exclude_boards:
        return filtered, 0
    board_mask = ~filtered["交易板块代码"].astype(str).isin(exclude_boards)
    board_excluded_count = int((~board_mask).sum())
    return filtered[board_mask].copy(), board_excluded_count


def compute_close_strength(df: pd.DataFrame) -> pd.Series:
    """计算收盘贴顶与实体阳线承接强度（0~1），奖励强承接收盘、惩罚冲高回落假阳线。"""
    if not {"最新价", "最高", "最低", "今开"}.issubset(df.columns):
        return pd.Series(0.5, index=df.index)
    close_px = pd.to_numeric(df["最新价"], errors="coerce")
    high_px = pd.to_numeric(df["最高"], errors="coerce")
    low_px = pd.to_numeric(df["最低"], errors="coerce")
    open_px = pd.to_numeric(df["今开"], errors="coerce")
    span = (high_px - low_px).where((high_px - low_px) > 1e-6)
    bar_pos = ((close_px - low_px) / span).clip(lower=0.0, upper=1.0).fillna(0.5)
    bullish_bonus = (close_px >= open_px).astype(float) * 0.25
    return (bar_pos * 0.75 + bullish_bonus).clip(lower=0.0, upper=1.0)


def score_candidates(df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    """结合流动性、放量、贴顶承接强度与涨幅对入围候选股做第一阶段横截面排序。"""
    weights = config.screen.score_weights
    out = df.copy()
    out["score_amount"] = rank_pct(out["成交额"])
    out["score_volume_ratio"] = rank_pct(out["量比"])
    out["score_turnover"] = rank_pct(out["换手率"])
    out["score_pct_change"] = rank_pct(out["涨跌幅"])
    out["score_close_strength"] = compute_close_strength(out)
    out["score_market_cap_fit"] = market_cap_fit(
        out["流通市值"],
        config.screen.min_float_market_cap,
        config.screen.max_float_market_cap,
    )
    out["score_sixty_day_strength"] = rank_pct(out["60日涨跌幅"])
    out["score"] = (
        out["score_amount"] * weights.get("amount", 0)
        + out["score_volume_ratio"] * weights.get("volume_ratio", 0)
        + out["score_turnover"] * weights.get("turnover", 0)
        + out["score_pct_change"] * weights.get("pct_change", 0)
        + out["score_close_strength"] * weights.get("close_strength", 0)
        + out["score_market_cap_fit"] * weights.get("market_cap_fit", 0)
        + out["score_sixty_day_strength"] * weights.get("sixty_day_strength", 0)
    )
    out["score"] = (out["score"] * 100).round(2)
    out["机会标签"] = out.apply(opportunity_tag, axis=1)
    return out.sort_values("score", ascending=False)


def evaluate_v2_hunter_features(
    row: pd.Series,
    history: pd.DataFrame,
    trade_date: str,
    *,
    etf_returns: dict[str, dict[str, float]] | None = None,
) -> tuple[float, list[str]]:
    """基于零未来函数的近 60 日 K 线计算 V2 短线高股性洗盘点火加分与 MA60/避险过热风险扣分。"""
    if history.empty or "日期" not in history.columns or "收盘" not in history.columns:
        return 0.0, []

    target_iso = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}" if len(trade_date) == 8 else str(trade_date)
    hist = history.copy()
    hist["日期"] = hist["日期"].astype(str)
    prior = hist[hist["日期"] < target_iso].sort_values("日期").reset_index(drop=True)
    if len(prior) < 25:
        return 0.0, []

    closes = pd.to_numeric(prior["收盘"], errors="coerce").dropna().tolist()
    highs = pd.to_numeric(prior["最高"], errors="coerce").dropna().tolist() if "最高" in prior.columns else closes
    dates = prior["日期"].astype(str).tolist()
    if len(closes) < 25:
        return 0.0, []

    cur_close = float(row.get("最新价") or 0.0)
    cur_open = float(row.get("今开") or cur_close)
    cur_high = float(row.get("最高") or cur_close)
    cur_pct = float(row.get("涨跌幅") or 0.0)
    vol_ratio = float(row.get("量比") or 1.0)
    if cur_close <= 0:
        return 0.0, []

    # 统计近 60 个交易日（不含当日）历史股性：涨停次数与大阳次数。
    window_closes = closes[-61:]
    hist_rets: list[float] = []
    stock_ret_map: dict[str, float] = {}
    start_offset = len(closes) - len(window_closes)
    for i in range(1, len(window_closes)):
        prev_c = window_closes[i - 1]
        if prev_c > 0:
            pct = (window_closes[i] / prev_c - 1.0) * 100.0
            hist_rets.append(pct)
            date_idx = start_offset + i
            if date_idx < len(dates):
                stock_ret_map[dates[date_idx]] = pct

    lu_60 = sum(1 for r in hist_rets if r >= 9.5)
    big_up_60 = sum(1 for r in hist_rets if r >= 5.0)
    prev_close = closes[-1]
    hi_20_prev = max(highs[-20:]) if len(highs) >= 20 else max(highs)
    dd_20h = ((prev_close / hi_20_prev - 1.0) * 100.0) if hi_20_prev > 0 else 0.0
    ret_5_prev = ((prev_close / closes[-6] - 1.0) * 100.0) if len(closes) >= 6 and closes[-6] > 0 else 0.0
    ma5 = (sum(closes[-4:]) + cur_close) / 5.0
    ma60_slice = closes[-59:]
    ma60 = (sum(ma60_slice) + cur_close) / (len(ma60_slice) + 1)

    body_pct = ((cur_close / cur_open - 1.0) * 100.0) if cur_open > 0 else 0.0
    pb_high = ((cur_close / cur_high - 1.0) * 100.0) if cur_high > 0 else 0.0

    delta = 0.0
    tags: list[str] = []

    has_elastic_dna = (lu_60 >= 2) or (big_up_60 >= 5)
    washed_pullback = (-28.0 <= dd_20h <= -7.0) and (-20.0 <= ret_5_prev <= 8.0) and (cur_close >= ma5) and (cur_close >= ma60 * 0.85)
    strong_ignition = (cur_pct >= 7.0) and (body_pct >= 3.5) and (pb_high >= -1.5) and (vol_ratio >= 1.25)

    if has_elastic_dna and washed_pullback and strong_ignition:
        # 核心 V2-M1/M2 信号：强股性充分洗盘后放量强攻/换手首板。
        delta += 24.0 + min(lu_60, 6) * 1.5 + min(abs(dd_20h), 20.0) * 0.2
        tags.append(f"V2洗盘点火(60日{lu_60}板/洗{dd_20h:.0f}%)")
    elif has_elastic_dna:
        delta += 6.0 + min(lu_60, 4) * 1.0
        tags.append(f"高股性({lu_60}板)")
    elif lu_60 == 0 and big_up_60 <= 2:
        # 缺乏短线弹性的慢熊/僵尸股降权，避免挤占高弹性标的排名。
        delta -= 12.0

    # 上方 MA60 死压防线（吸取舍得酒业教训：上行空间不足 3% 时大幅降权）。
    if cur_close < ma60 and (ma60 / cur_close - 1.0) * 100.0 < 3.0:
        delta -= 15.0
        tags.append("上方MA60压制")

    # 大盘弱势日防御避险板块暴涨防抽血（吸取 12-07 白酒暴涨次日抢跑教训）。
    if etf_returns and stock_ret_map:
        from app.services.resonance_graph import MARKET_BENCHMARK_ETF_CODE, detect_true_sector

        mkt_series = etf_returns.get(MARKET_BENCHMARK_ETF_CODE) or {}
        mkt_today = mkt_series.get(target_iso)
        sec_code, _sec_name, sec_corr = detect_true_sector(
            stock_ret_map,
            etf_returns,
            window=10,
            market_returns=mkt_series or None,
        )
        sec_today = (etf_returns.get(sec_code) or {}).get(target_iso)
        if (
            sec_code in DEFENSIVE_SECTOR_ETFS
            and sec_corr >= 0.45
            and mkt_today is not None
            and mkt_today <= 0.0
            and sec_today is not None
            and sec_today >= 2.5
        ):
            delta -= 25.0
            tags.append("避险过热防抽血")

    return round(delta, 2), tags


def rerank_with_v2_short_term_hunter(
    ranked: pd.DataFrame,
    provider: MarketDataProvider,
    config: AppConfig,
    trade_date: str,
    *,
    max_eval: int = 60,
    refresh: bool = False,
) -> pd.DataFrame:
    """对初筛前排候选叠加近 60 日 V2 短线高弹性洗盘点火复筛与风险惩罚，重新排序输出。"""
    if ranked.empty:
        return ranked

    out = ranked.copy()
    end = normalize_trade_date(trade_date)
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=120)).strftime("%Y%m%d")
    is_live_provider = isinstance(provider, AkShareProvider)
    etf_returns: dict[str, dict[str, float]] | None = None
    if is_live_provider:
        from app.services.resonance_graph import fetch_tencent_qfq_klines, load_sector_etf_returns

        try:
            etf_returns = load_sector_etf_returns(config, end)
        except Exception:
            etf_returns = None

    eval_indices = list(out.index[:max_eval])
    for row_idx in eval_indices:
        row = out.loc[row_idx]
        code = str(row["代码"]).strip().zfill(6)
        history = pd.DataFrame()
        try:
            history = provider.history(code, start, end, refresh=refresh)
        except Exception:
            history = pd.DataFrame()
        if (history.empty or len(history) < 25) and is_live_provider:
            try:
                klines = fetch_tencent_qfq_klines(code, count=75, timeout=4.0)
                if klines:
                    history = pd.DataFrame(
                        [
                            {
                                "日期": str(item[0]),
                                "开盘": float(item[1]),
                                "收盘": float(item[2]),
                                "最高": float(item[3]),
                                "最低": float(item[4]),
                            }
                            for item in klines
                            if len(item) >= 5
                        ]
                    )
            except Exception:
                history = pd.DataFrame()

        delta, extra_tags = evaluate_v2_hunter_features(row, history, end, etf_returns=etf_returns)
        if delta != 0.0:
            next_score = max(0.0, min(100.0, round(float(row["score"]) + delta, 2)))
            out.at[row_idx, "score"] = next_score
        if extra_tags:
            existing_tag = str(row.get("机会标签") or "").strip()
            merged = " / ".join(extra_tags + ([existing_tag] if existing_tag and existing_tag != "流动性达标" else []))
            out.at[row_idx, "机会标签"] = merged

    return out.sort_values("score", ascending=False)


def rank_pct(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").rank(pct=True).fillna(0)


def market_cap_fit(series: pd.Series, low: float, high: float) -> pd.Series:
    midpoint = math.sqrt(low * high)
    log_mid = math.log(midpoint)
    half_width = max(math.log(high) - log_mid, 1e-9)
    values = pd.to_numeric(series, errors="coerce").clip(lower=1)
    distance = (values.map(math.log) - log_mid).abs() / half_width
    return (1 - distance).clip(lower=0, upper=1).fillna(0)


def opportunity_tag(row: pd.Series) -> str:
    tags: list[str] = []
    if row.get("成交额", 0) >= 1_000_000_000:
        tags.append("高成交额")
    if row.get("量比", 0) >= 2:
        tags.append("明显放量")
    if 4 <= row.get("换手率", 0) <= 10:
        tags.append("换手充分")
    if row.get("涨跌幅", 0) >= 3:
        tags.append("趋势增强")
    if row.get("60日涨跌幅", 0) >= 20:
        tags.append("中期强势")
    return " / ".join(tags) if tags else "流动性达标"


def enrich_candidates(
    df: pd.DataFrame,
    provider: MarketDataProvider,
    progress: ProgressCallback | None = None,
) -> pd.DataFrame:
    out = df.copy()
    industries: list[Any] = []
    listed_dates: list[Any] = []
    total = len(out)
    for index, code in enumerate(out["代码"].astype(str), start=1):
        info = provider.individual_info(code)
        industries.append(info.get("行业", ""))
        listed_dates.append(info.get("上市时间", ""))
        if progress and (index == total or index % 5 == 0):
            progress(62 + round(index / max(total, 1) * 8), f"补行业信息 {index}/{total}：{code}")
    out["行业"] = industries
    out["上市时间"] = listed_dates
    return out


def attach_trend_points(
    df: pd.DataFrame,
    provider: MarketDataProvider,
    trade_date: str,
    refresh: bool,
    days: int = 20,
    progress: ProgressCallback | None = None,
) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        out["走势点位"] = []
        return out

    end = normalize_trade_date(trade_date)
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=120)).strftime("%Y%m%d")
    trends: list[list[dict[str, Any]]] = []
    total = len(out)
    for index, code in enumerate(out["代码"].astype(str), start=1):
        try:
            history = provider.history(code, start, end, refresh=refresh)
        except Exception:
            trends.append([])
            if progress:
                progress(70 + round(index / total * 20), f"拉取候选走势图 {index}/{total}：{code} 失败，继续下一只。")
            continue
        trends.append(history_to_trend_points(history, days=days))
        if progress:
            progress(70 + round(index / total * 20), f"拉取候选走势图 {index}/{total}：{code}")
    out["走势点位"] = trends
    return out


def history_to_trend_points(history: pd.DataFrame, days: int = 20) -> list[dict[str, Any]]:
    if history.empty or "日期" not in history.columns:
        return []
    columns = ["日期", "开盘", "收盘", "最高", "最低", "成交量", "成交额"]
    available = [column for column in columns if column in history.columns]
    clean = history[available].copy()
    clean["日期"] = clean["日期"].astype(str)
    for column in ["开盘", "收盘", "最高", "最低", "成交量", "成交额"]:
        if column in clean.columns:
            clean[column] = pd.to_numeric(clean[column], errors="coerce")
    clean = clean.dropna(subset=["收盘"]).sort_values("日期").tail(days)
    return json_records(clean)


def prepare_monitor_pool(
    ranked: pd.DataFrame,
    config: AppConfig,
    learning_records: list[dict[str, Any]] | None = None,
    progress: ProgressCallback | None = None,
    as_of_date: str | None = None,
) -> pd.DataFrame:
    targets = ranked.copy()
    targets.insert(0, "排名", range(1, len(targets) + 1))
    if progress:
        progress(58, f"生成监控池价格计划：{len(targets)} 只。")
    targets = attach_buy_plan(targets, config.strategy)
    if progress:
        progress(60, f"为监控池匹配学习样本：{len(targets)} 只。")
    targets = annotate_candidates_with_learning(config, targets, records=learning_records, as_of_date=as_of_date)
    if progress:
        progress(62, "监控池学习提示已生成。")
    if "行业" not in targets.columns:
        targets["行业"] = ""
    if "上市时间" not in targets.columns:
        targets["上市时间"] = ""
    targets["走势点位"] = ""
    for column in OUTPUT_COLUMNS:
        if column not in targets.columns:
            targets[column] = None
    return targets[OUTPUT_COLUMNS]


def persist_screen(config: AppConfig, trade_date: str, candidates: pd.DataFrame, target_pool: pd.DataFrame) -> dict[str, str]:
    csv_path = config.reports_dir / f"screen_{trade_date}.csv"
    json_path = config.reports_dir / f"screen_{trade_date}.json"
    md_path = config.reports_dir / f"screen_{trade_date}.md"
    targets_csv_path = config.reports_dir / f"screen_targets_{trade_date}.csv"
    targets_json_path = config.reports_dir / f"screen_targets_{trade_date}.json"
    csv_candidates = serialize_report_frame(candidates)
    csv_targets = serialize_report_frame(target_pool)
    csv_candidates.to_csv(csv_path, index=False, encoding="utf-8-sig")
    json_path.write_text(json.dumps(json_records(candidates), ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_screen_markdown(trade_date, candidates), encoding="utf-8")
    csv_targets.to_csv(targets_csv_path, index=False, encoding="utf-8-sig")
    targets_json_path.write_text(json.dumps(json_records(target_pool), ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "csv": str(csv_path),
        "json": str(json_path),
        "markdown": str(md_path),
        "targets_csv": str(targets_csv_path),
        "targets_json": str(targets_json_path),
    }


def load_screen_report(config: AppConfig, trade_date: str) -> pd.DataFrame:
    normalized = normalize_trade_date(trade_date)
    try:
        from app.services.screen_report_store import load_screen_report_snapshot

        snapshot = load_screen_report_snapshot(config, normalized)
    except Exception:
        snapshot = None
    if snapshot is not None:
        candidates = snapshot.get("candidates")
        return parse_report_frame(pd.DataFrame(candidates if isinstance(candidates, list) else []))
    path = config.reports_dir / f"screen_{normalized}.csv"
    if not path.exists():
        raise FileNotFoundError(f"Missing screen report for {normalized}. Run a scan for that date first.")
    return parse_report_frame(pd.read_csv(path, dtype={"代码": str}))


def load_screen_targets(config: AppConfig, trade_date: str) -> pd.DataFrame:
    normalized = normalize_trade_date(trade_date)
    try:
        from app.services.screen_report_store import load_screen_report_snapshot

        snapshot = load_screen_report_snapshot(config, normalized)
    except Exception:
        snapshot = None
    if snapshot is not None:
        targets = snapshot.get("targets")
        if isinstance(targets, list):
            return parse_report_frame(pd.DataFrame(targets))
    path = config.reports_dir / f"screen_targets_{normalized}.csv"
    if path.exists():
        return parse_report_frame(pd.read_csv(path, dtype={"代码": str}))
    if snapshot is not None:
        # Snapshots created before target-pool persistence only contain final
        # candidates.  Keep old dates readable, while callers can detect the
        # narrower degraded scope from the explicit DataFrame attribute.
        candidates = snapshot.get("candidates")
        if isinstance(candidates, list):
            frame = parse_report_frame(pd.DataFrame(candidates))
            frame.attrs["scope_degraded"] = "candidates_fallback"
            return frame
        raise FileNotFoundError(f"Screen target pool for {normalized} was not persisted.")
    return load_screen_report(config, normalized)


def serialize_report_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "走势点位" in out.columns:
        out["走势点位"] = out["走势点位"].map(serialize_trend_points)
    return out


def parse_report_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "走势点位" in out.columns:
        out["走势点位"] = out["走势点位"].map(parse_trend_points)
    return out


def serialize_trend_points(value: Any) -> str:
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def parse_trend_points(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    try:
        if pd.isna(value):
            return []
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if not text:
        return []
    for loader in (json.loads, ast.literal_eval):
        try:
            parsed = loader(text)
        except (json.JSONDecodeError, SyntaxError, ValueError):
            continue
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def latest_screen_date(config: AppConfig, before: str | None = None) -> str | None:
    limit = normalize_trade_date(before) if before else None
    dates: list[str] = []
    try:
        from app.services.screen_report_store import list_screen_report_snapshot_dates

        dates.extend(
            date_value
            for date_value in list_screen_report_snapshot_dates(config)
            if limit is None or date_value < limit
        )
    except Exception:
        pass
    for path in config.reports_dir.glob("screen_*.csv"):
        name = path.stem.replace("screen_", "")
        if len(name) == 8 and name.isdigit() and (limit is None or name < limit):
            dates.append(name)
    return max(dates) if dates else None


def render_screen_markdown(trade_date: str, candidates: pd.DataFrame) -> str:
    lines = [
        f"# A股盘后选股报告 {trade_date}",
        "",
        "本报告为规则化筛选结果，不构成投资建议。",
        "",
    ]
    if candidates.empty:
        lines.append("无符合条件的候选股。")
    else:
        cols = ["排名", "代码", "名称", "交易板块", "最新价", "涨跌幅", "成交额", "换手率", "量比", "score", "计划低吸价", "计划买入上限", "高开放弃价", "止损参考价"]
        lines.extend(markdown_table(candidates[cols]))
    return "\n".join(lines) + "\n"


def markdown_table(df: pd.DataFrame) -> list[str]:
    headers = [str(col) for col in df.columns]
    rows = [[format_cell(value) for value in row] for row in df.itertuples(index=False, name=None)]
    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
        *["| " + " | ".join(row) + " |" for row in rows],
    ]


def format_cell(value: object) -> str:
    if pd.isna(value):
        return ""
    if isinstance(value, float):
        if abs(value) >= 100_000_000:
            return f"{value / 100_000_000:.2f}亿"
        return f"{value:.2f}"
    return str(value).replace("|", "/")
