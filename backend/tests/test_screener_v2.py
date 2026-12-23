from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from app.config import AppConfig, ScreenConfig, StrategyConfig
from app.services.screener import apply_filters, evaluate_v2_hunter_features, normalize_spot, score_candidates
from app.services.strategy import attach_buy_plan


def make_history_frame(closes: list[float], *, start_day_idx: int = 0) -> pd.DataFrame:
    """根据给定收盘价序列生成标准中文列名的历史 K 线测试 DataFrame。"""
    rows: list[dict[str, Any]] = []
    # 生成足够多的连续交易日期（严格早于 2026-12-08）
    dates = pd.bdate_range(end="2026-12-07", periods=len(closes))
    for dt, px in zip(dates, closes):
        rows.append(
            {
                "日期": dt.strftime("%Y-%m-%d"),
                "开盘": round(px * 0.99, 2),
                "收盘": round(px, 2),
                "最高": round(px * 1.02, 2),
                "最低": round(px * 0.98, 2),
                "成交量": 100_000,
                "成交额": round(px * 10_000_000, 2),
            }
        )
    return pd.DataFrame(rows)


def test_v2_filters_keep_small_and_large_leaders_but_block_one_line_and_upper_shadow(tmp_path: Path) -> None:
    """验证 V2 放宽市值与首板上限（兼容鹿山新材 43 亿与瑞芯微 957 亿），同时剔除一字板与冲高回落假阳。"""
    config = AppConfig(data_dir=tmp_path, screen=ScreenConfig())
    spot = pd.DataFrame(
        [
            # 1) 小盘换手首板（类似鹿山新材 43 亿 +10%）-> 应保留
            {
                "代码": "603051",
                "名称": "鹿山新材",
                "最新价": 26.82,
                "涨跌幅": 10.01,
                "成交额": 3.2e8,
                "换手率": 7.5,
                "量比": 1.6,
                "总市值": 4.38e9,
                "流通市值": 4.34e9,
                "今开": 24.50,
                "最高": 26.82,
                "最低": 24.20,
                "60日涨跌幅": 26.9,
            },
            # 2) 大盘科技中军（类似瑞芯微 957 亿）-> 应保留
            {
                "代码": "603893",
                "名称": "瑞芯微",
                "最新价": 226.00,
                "涨跌幅": 5.20,
                "成交额": 3.5e9,
                "换手率": 4.2,
                "量比": 1.8,
                "总市值": 9.57e10,
                "流通市值": 9.57e10,
                "今开": 216.00,
                "最高": 227.50,
                "最低": 215.00,
                "60日涨跌幅": 18.0,
            },
            # 3) 买不进的一字涨停板 -> 应剔除
            {
                "代码": "603838",
                "名称": "一字板测试",
                "最新价": 14.15,
                "涨跌幅": 10.03,
                "成交额": 2.5e8,
                "换手率": 3.5,
                "量比": 1.5,
                "总市值": 4.5e9,
                "流通市值": 4.5e9,
                "今开": 14.15,
                "最高": 14.15,
                "最低": 14.15,
                "60日涨跌幅": 20.0,
            },
            # 4) 盘中冲高回落超 -3% 的出货长上影线 -> 应剔除
            {
                "代码": "000100",
                "名称": "长上影出货",
                "最新价": 10.30,
                "涨跌幅": 3.00,
                "成交额": 5.0e8,
                "换手率": 8.0,
                "量比": 2.0,
                "总市值": 2.0e10,
                "流通市值": 1.8e10,
                "今开": 10.10,
                "最高": 10.90,  # 较顶回落 -5.5%
                "最低": 10.00,
                "60日涨跌幅": 10.0,
            },
        ]
    )

    normalized = normalize_spot(spot)
    filtered, _ = apply_filters(normalized, config)
    codes = set(filtered["代码"].astype(str))
    assert "603051" in codes
    assert "603893" in codes
    assert "603838" not in codes
    assert "000100" not in codes


def test_v2_hunter_boosts_washed_pullback_ignition_and_penalizes_ma60_and_defensive() -> None:
    """验证 V2 复筛精准奖励强股性洗盘反包点火，同时惩罚上方 MA60 死压与弱市避险过热标的。"""
    # 构造 62 日历史：前段包含 3 次涨停拉到高点 30，随后缩量洗盘回踩至 24.4（回撤 -18.7%）
    closes = [18.0] * 30
    closes.extend([19.8, 21.8, 24.0, 26.4, 29.0, 30.0])  # 多次 >=9.5% 涨停基因
    closes.extend([29.0, 28.2, 27.5, 27.0, 26.8, 26.5, 26.0, 25.8, 25.5, 25.2, 25.0, 24.8, 24.7, 24.6, 24.5, 24.4])
    # 确保共 62 条且近 20 日高点 >= 29
    closes = closes[-50:]
    closes = [18.0] * 12 + closes
    history = make_history_frame(closes)

    # 1) 强股性洗盘点火（今日 +10% 放量强收至 26.84，远高于 MA5 且上方无 MA60 压制）
    ignite_row = pd.Series(
        {
            "代码": "603051",
            "最新价": 26.84,
            "今开": 24.50,
            "最高": 26.84,
            "最低": 24.40,
            "涨跌幅": 10.00,
            "量比": 1.8,
        }
    )
    delta_ignite, tags_ignite = evaluate_v2_hunter_features(ignite_row, history, "20261208")
    assert delta_ignite >= 24.0
    assert any("V2洗盘点火" in tag for tag in tags_ignite)

    # 2) 零涨停慢熊防御股 + 距上方 MA60 不足 3% + 弱市酒ETF 暴涨 >= 2.5%（还原 12-07 舍得酒业）
    sleepy_closes = [32.0] * 45 + [30.5, 30.4, 30.2, 30.0, 29.8, 29.9, 30.0, 30.1, 30.2, 30.1, 30.0, 29.9, 30.0, 30.1, 30.2]
    sleepy_hist = make_history_frame(sleepy_closes)
    # 构造同步的酒ETF与大盘收益率映射（大盘 -1.48%，酒ETF +4.14%）
    hist_dates = sleepy_hist["日期"].tolist()
    liquor_series = {d: (0.4 if idx % 2 == 0 else -0.3) for idx, d in enumerate(hist_dates)}
    # 让个股与酒ETF在近 10 日完全同频
    for idx in range(len(sleepy_closes) - 10, len(sleepy_closes)):
        sleepy_closes[idx] = sleepy_closes[idx - 1] * (1.0 + (0.015 if idx % 2 == 0 else -0.012))
    sleepy_hist = make_history_frame(sleepy_closes)
    for idx, d in enumerate(sleepy_hist["日期"].tolist()[-12:]):
        liquor_series[d] = 1.5 if (len(sleepy_closes) - 12 + idx) % 2 == 0 else -1.2
    liquor_series["2026-12-08"] = 4.14
    mkt_series = {d: 0.1 for d in sleepy_hist["日期"].tolist()}
    mkt_series["2026-12-08"] = -1.48

    ma60_approx = sum(sleepy_closes[-59:]) / 59.0
    shede_row = pd.Series(
        {
            "代码": "600702",
            "最新价": round(ma60_approx * 0.985, 2),  # 距上方 MA60 仅 1.5%
            "今开": round(ma60_approx * 0.94, 2),
            "最高": round(ma60_approx * 0.99, 2),
            "最低": round(ma60_approx * 0.94, 2),
            "涨跌幅": 4.6,
            "量比": 1.5,
        }
    )
    delta_sleepy, tags_sleepy = evaluate_v2_hunter_features(
        shede_row,
        sleepy_hist,
        "20261208",
        etf_returns={"512690": liquor_series, "512100": mkt_series},
    )
    assert delta_sleepy <= -15.0
    assert "上方MA60压制" in tags_sleepy


def test_v2_strategy_text_highlights_no_chase_and_dip_buy() -> None:
    """验证命中 V2洗盘点火 标签的候选股，自动生成不追高+回踩低吸的短线猎手操作文案。"""
    df = pd.DataFrame(
        [
            {
                "代码": "603051",
                "名称": "鹿山新材",
                "最新价": 26.82,
                "涨跌幅": 10.01,
                "机会标签": "V2洗盘点火(60日5板/洗-15%) / 明显放量",
            }
        ]
    )
    planned = attach_buy_plan(df, StrategyConfig())
    text = str(planned.iloc[0]["买入策略"])
    assert "【V2短线猎手】" in text
    assert "严禁追高" in text
    assert "回踩" in text
