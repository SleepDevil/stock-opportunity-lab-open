#!/usr/bin/env python3
"""从标准版 QMT 策略输出日志（XtClient_FormulaOutput_*.log）或 JSON 文件同步实时持仓至 live_portfolio 账本。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import AppConfig
from app.services.live_portfolio import (
    DEFAULT_PORTFOLIO_OWNER,
    MAX_DAILY_PORTFOLIO_SNAPSHOTS,
    PORTFOLIO_WEBHOOK_TOKEN_ENV,
    _compute_day_trade_stats,
    _extract_iso_date_prefix,
    _normalize_qmt_clock,
    apply_portfolio_snapshot,
    load_daily_portfolio_snapshots,
    portfolio_daily_snapshots_path,
)

_LOG_DATE_RE = re.compile(r"XtClient_FormulaOutput_(\d{8})\.log$")
_ISO_DATE_ANY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

QMT_ROOT = Path.home() / "Library/Application Support/CrossOver/Bottles/QMT/drive_c/gjzq_qmt"
DEFAULT_LOG_DIR = QMT_ROOT / "userdata/log"
DEFAULT_QMT_JSON = QMT_ROOT / "qmt_live_portfolio.json"
SYNC_PREFIX = "QMT_SYNC_JSON:"
QUOTE_PREFIX = "QMT_QUOTE_JSON:"
QMT_LIVE_QUOTES_FILENAME = "qmt_live_quotes.json"


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


def _push_snapshot_to_api(api_url: str, snapshot: dict[str, Any], owner_email: str) -> dict[str, Any]:
    token = os.getenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "").strip()
    if not token:
        raise RuntimeError(f"推送到远端 API 需先设置环境变量 {PORTFOLIO_WEBHOOK_TOKEN_ENV}")
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/api/portfolio/snapshot"):
        endpoint += "/api/portfolio/snapshot"
    payload = {**snapshot, "owner_email": owner_email}
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Portfolio-Token": token,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _latest_formula_log(log_dir: Path) -> Path | None:
    if not log_dir.exists():
        return None
    logs = sorted(log_dir.glob("XtClient_FormulaOutput_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    return logs[0] if logs else None


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def extract_latest_prefixed_json(text: str, prefix: str) -> dict[str, Any] | None:
    """倒序扫描 QMT 策略输出日志文本，提取最新一条带指定前缀的 JSON 字典。"""
    for line in reversed(text.splitlines()):
        idx = line.find(prefix)
        if idx != -1:
            payload_raw = line[idx + len(prefix):].strip()
            try:
                data = json.loads(payload_raw)
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return None


def extract_latest_prefixed_json_from_file(
    log_path: Path,
    prefix: str,
    tail_bytes: int = 2_000_000,
) -> dict[str, Any] | None:
    """先快速扫描日志文件尾部 tail_bytes 提取最新指定前缀 JSON，未命中时再回退全量读取扫描。"""
    if not log_path.exists():
        return None
    size = log_path.stat().st_size
    if size <= 0:
        return None
    if size > tail_bytes:
        with log_path.open("rb") as fh:
            fh.seek(size - tail_bytes)
            tail_raw = fh.read()
        found = extract_latest_prefixed_json(_decode_text(tail_raw), prefix)
        if found is not None:
            return found
    return extract_latest_prefixed_json(_decode_text(log_path.read_bytes()), prefix)


def _normalize_log_positions(raw_positions: Any, updated_at: str) -> list[dict[str, Any]]:
    """清洗历史日志中的持仓条目，过滤零股记录并统一数值精度。"""
    cleaned: list[dict[str, Any]] = []
    if not isinstance(raw_positions, list):
        return cleaned
    for raw in raw_positions:
        if not isinstance(raw, dict):
            continue
        try:
            shares = int(raw.get("shares") or 0)
        except (TypeError, ValueError):
            shares = 0
        if shares <= 0:
            continue
        code = str(raw.get("code") or "").strip().zfill(6)
        cost_raw = _safe_float_opt(raw.get("cost_price"))
        last_raw = _safe_float_opt(raw.get("last_price"))
        mv_raw = _safe_float_opt(raw.get("market_value"))
        if mv_raw is None:
            ref_price = last_raw if (last_raw is not None and last_raw > 0) else cost_raw
            if ref_price is not None and ref_price > 0:
                mv_raw = round(shares * ref_price, 2)
        cleaned.append({
            "code": code,
            "name": str(raw.get("name") or code).strip(),
            "shares": shares,
            "available_shares": max(0, int(raw.get("available_shares") or 0)),
            "cost_price": round(cost_raw, 3) if cost_raw is not None else None,
            "last_price": round(last_raw, 3) if last_raw is not None else None,
            "market_value": round(mv_raw, 2) if mv_raw is not None else None,
            "updated_at": updated_at,
        })
    return cleaned


def _normalize_log_trades_for_day(raw_trades: Any, day: str) -> list[dict[str, Any]]:
    """为日志中无日期的 5~6 位纯数字时钟成交绑定日志所属交易日，供当日统计使用。"""
    if not isinstance(raw_trades, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_trades:
        if not isinstance(item, dict):
            continue
        trade_copy = dict(item)
        if not _extract_iso_date_prefix(trade_copy.get("trade_date")):
            raw_time = str(trade_copy.get("trade_time") or "").strip()
            if not _ISO_DATE_ANY_RE.search(raw_time):
                clock = _normalize_qmt_clock(raw_time)
                if clock is not None:
                    trade_copy["trade_date"] = day
                    trade_copy["trade_time"] = f"{day} {clock}"
        out.append(trade_copy)
    return out


def backfill_daily_snapshots_from_logs(
    log_dir: Path,
    config: AppConfig,
    owner_email: str,
) -> list[dict[str, Any]]:
    """遍历历史 QMT 策略输出日志，回填并合并每日持仓快照到本地归档 JSON（原子写盘）。"""
    existing = load_daily_portfolio_snapshots(config, owner_email)
    by_date: dict[str, dict[str, Any]] = {
        str(item["date"]): dict(item) for item in existing if _extract_iso_date_prefix(item.get("date"))
    }
    if log_dir.exists():
        for fp in sorted(log_dir.glob("XtClient_FormulaOutput_*.log")):
            try:
                if fp.stat().st_size <= 0:
                    continue
            except OSError:
                continue
            data = extract_latest_prefixed_json_from_file(fp, SYNC_PREFIX)
            if not isinstance(data, dict):
                continue
            broker = str(data.get("broker") or "国金证券QMT")
            if "?" in broker:
                broker = "国金证券QMT"
            m_date = _LOG_DATE_RE.search(fp.name)
            if m_date:
                ymd = m_date.group(1)
                day = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
            else:
                day = _extract_iso_date_prefix(data.get("updated_at"))
            if not day:
                continue
            updated_at = str(data.get("updated_at") or f"{day}T15:00:00+08:00")
            positions = _normalize_log_positions(data.get("positions"), updated_at)
            mv_total = _safe_float_opt(data.get("market_value"))
            if mv_total is None:
                mv_vals = [float(p["market_value"]) for p in positions if p.get("market_value") is not None]
                mv_total = round(sum(mv_vals), 2) if mv_vals else 0.0
            cash = _safe_float_opt(data.get("available_cash"))
            total_assets = _safe_float_opt(data.get("total_assets"))
            if total_assets is None and cash is not None:
                total_assets = round(cash + mv_total, 2)
            ratio_pct = _safe_float_opt(data.get("position_ratio_pct"))
            if ratio_pct is None and total_assets is not None and total_assets > 0:
                ratio_pct = round((mv_total / total_assets) * 100.0, 2)

            norm_trades = _normalize_log_trades_for_day(data.get("recent_trades"), day)
            buy_count, sell_count, trade_amount = _compute_day_trade_stats(norm_trades, day)
            prev_snap = by_date.get(day)
            # 若日志提取的成交为 0 且旧快照已有非零统计，保留旧统计。
            if buy_count == 0 and sell_count == 0 and isinstance(prev_snap, dict):
                prev_buy = int(prev_snap.get("day_buy_count") or 0)
                prev_sell = int(prev_snap.get("day_sell_count") or 0)
                if prev_buy > 0 or prev_sell > 0:
                    buy_count = prev_buy
                    sell_count = prev_sell
                    trade_amount = round(float(prev_snap.get("day_trade_amount") or 0.0), 2)

            by_date[day] = {
                "date": day,
                "updated_at": updated_at,
                "broker": broker,
                "source": str(data.get("source") or data.get("last_sync_source") or "qmt_builtin_python"),
                "total_assets": round(total_assets, 2) if total_assets is not None else None,
                "available_cash": round(cash, 2) if cash is not None else None,
                "market_value": round(mv_total, 2) if mv_total is not None else None,
                "position_ratio_pct": round(ratio_pct, 2) if ratio_pct is not None else None,
                "positions": positions,
                "day_buy_count": buy_count,
                "day_sell_count": sell_count,
                "day_trade_amount": trade_amount,
            }

    ordered = [by_date[k] for k in sorted(by_date.keys())][-MAX_DAILY_PORTFOLIO_SNAPSHOTS:]
    target_path = portfolio_daily_snapshots_path(config, owner_email)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, target_path)
    return ordered


def _parse_snapshot_epoch(raw_ts: Any) -> float | None:
    """将快照 updated_at（ISO 字符串或 epoch 秒）解析为 Unix 时间戳秒数。"""
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts)
    text = str(raw_ts).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _safe_float_opt(val: Any) -> float | None:
    """安全将数值转为 float，失败或空值时返回 None。"""
    if val is None or val == "":
        return None
    try:
        return float(val)
    except Exception:
        return None


def _normalize_float_list(vals: Any, limit: int = 5) -> list[float]:
    """将五档价格或挂单量列表规范化为最多 limit 档的 float 列表。"""
    if not isinstance(vals, (list, tuple)):
        return []
    out: list[float] = []
    for item in vals[:limit]:
        num = _safe_float_opt(item)
        out.append(num if num is not None else 0.0)
    return out


def _normalize_qmt_quote_item(code: str, raw: dict[str, Any], default_updated_at: Any) -> dict[str, Any]:
    """将单只股票的 QMT Level-1 原始快照规范化为统一行情字典（含五档买一封单额与卖一压单额）。"""
    norm_code = str(raw.get("code") or code).strip()[:6].zfill(6)
    price = _safe_float_opt(raw.get("price"))
    if price is None:
        price = _safe_float_opt(raw.get("lastPrice")) or 0.0
    prev_close = _safe_float_opt(raw.get("previous_close"))
    if prev_close is None:
        prev_close = _safe_float_opt(raw.get("lastClose")) or 0.0
    open_px = _safe_float_opt(raw.get("open")) or price
    high_px = _safe_float_opt(raw.get("high")) or price
    low_px = _safe_float_opt(raw.get("low")) or price
    amount = _safe_float_opt(raw.get("amount")) or 0.0

    # QMT get_full_tick 中 volume 单位通常为“手”；若显式标注股或数值明显与 amount/price 差约 100 倍则自动折算为手
    raw_vol = _safe_float_opt(raw.get("volume")) or 0.0
    vol_lots = raw_vol
    if str(raw.get("volume_unit") or "").lower() in ("share", "shares", "股"):
        vol_lots = raw_vol / 100.0
    elif price > 0 and amount > 0 and raw_vol > 0:
        est_lots = amount / (price * 100.0)
        if est_lots > 0 and raw_vol / est_lots > 40.0:
            vol_lots = raw_vol / 100.0

    pct_change = _safe_float_opt(raw.get("pct_change"))
    if pct_change is None and prev_close > 0 and price > 0:
        pct_change = round((price / prev_close - 1.0) * 100.0, 2)

    bid_prices = _normalize_float_list(raw.get("bid_prices") if raw.get("bid_prices") is not None else raw.get("bidPrice"))
    bid_vols = _normalize_float_list(raw.get("bid_vols") if raw.get("bid_vols") is not None else raw.get("bidVol"))
    ask_prices = _normalize_float_list(raw.get("ask_prices") if raw.get("ask_prices") is not None else raw.get("askPrice"))
    ask_vols = _normalize_float_list(raw.get("ask_vols") if raw.get("ask_vols") is not None else raw.get("askVol"))

    bid1_price = _safe_float_opt(raw.get("bid1_price"))
    if bid1_price is None:
        bid1_price = bid_prices[0] if bid_prices else 0.0
    bid1_vol = _safe_float_opt(raw.get("bid1_vol"))
    if bid1_vol is None:
        bid1_vol = bid_vols[0] if bid_vols else 0.0
    ask1_price = _safe_float_opt(raw.get("ask1_price"))
    if ask1_price is None:
        ask1_price = ask_prices[0] if ask_prices else 0.0
    ask1_vol = _safe_float_opt(raw.get("ask1_vol"))
    if ask1_vol is None:
        ask1_vol = ask_vols[0] if ask_vols else 0.0

    # 盘口挂单量单位为“手”（100 股/手），折算为亿元；若原始快照已提供则直接沿用
    bid1_seal_yi = _safe_float_opt(raw.get("bid1_seal_yi"))
    if bid1_seal_yi is None:
        bid1_seal_yi = round((bid1_price * bid1_vol * 100.0) / 1e8, 4) if (bid1_price > 0 and bid1_vol > 0) else 0.0
    ask1_pressure_yi = _safe_float_opt(raw.get("ask1_pressure_yi"))
    if ask1_pressure_yi is None:
        ask1_pressure_yi = round((ask1_price * ask1_vol * 100.0) / 1e8, 4) if (ask1_price > 0 and ask1_vol > 0) else 0.0

    return {
        "code": norm_code,
        "price": round(price, 3),
        "open": round(open_px, 3),
        "high": round(high_px, 3),
        "low": round(low_px, 3),
        "previous_close": round(prev_close, 3),
        "pct_change": round(pct_change, 2) if pct_change is not None else None,
        "volume": round(vol_lots, 2),
        "amount": round(amount, 2),
        "bid1_price": round(bid1_price, 3),
        "bid1_vol": round(bid1_vol, 2),
        "ask1_price": round(ask1_price, 3),
        "ask1_vol": round(ask1_vol, 2),
        "bid1_seal_yi": round(bid1_seal_yi, 4),
        "ask1_pressure_yi": round(ask1_pressure_yi, 4),
        "bid_prices": [round(x, 3) for x in bid_prices],
        "bid_vols": [round(x, 2) for x in bid_vols],
        "ask_prices": [round(x, 3) for x in ask_prices],
        "ask_vols": [round(x, 2) for x in ask_vols],
        "quote_source": "qmt_l1",
        "updated_at": raw.get("updated_at") or default_updated_at,
    }


def load_latest_snapshot(log_dir: Path = DEFAULT_LOG_DIR, json_file: Path = DEFAULT_QMT_JSON) -> tuple[dict[str, Any], Path]:
    """从 qmt_live_portfolio.json 或最新 QMT 策略日志中提取最新持仓快照。"""
    if json_file.exists():
        return json.loads(json_file.read_text(encoding="utf-8")), json_file

    log_path = _latest_formula_log(log_dir)
    if log_path is None:
        raise FileNotFoundError(
            f"未找到 QMT 策略输出日志：{log_dir}/XtClient_FormulaOutput_*.log\n"
            "请确认已在国金证券 QMT 客户端中运行『持仓实时同步』策略。"
        )

    text = _decode_text(log_path.read_bytes())
    data = extract_latest_prefixed_json(text, SYNC_PREFIX)
    if data is not None:
        if "?" in str(data.get("broker") or ""):
            data["broker"] = "国金证券QMT"
        return data, log_path

    raise RuntimeError(
        f"已在 {log_path.name} 中找到日志，但尚未出现 {SYNC_PREFIX} 快照行；请确认策略已替换并点击「运行」。"
    )


def load_latest_quote_snapshot(log_dir: Path = DEFAULT_LOG_DIR) -> tuple[dict[str, Any] | None, Path | None]:
    """从最新 QMT 策略日志中提取最新一条 QMT_QUOTE_JSON: 只读五档盘口快照。"""
    log_path = _latest_formula_log(log_dir)
    if log_path is None:
        return None, None
    text = _decode_text(log_path.read_bytes())
    data = extract_latest_prefixed_json(text, QUOTE_PREFIX)
    return data, log_path


def save_qmt_live_quotes(config: AppConfig, quote_snapshot: dict[str, Any]) -> Path:
    """将最新 QMT 只读五档盘口快照以原子方式落盘到 data/portfolio/qmt_live_quotes.json。"""
    target_dir = config.data_dir / "portfolio"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / QMT_LIVE_QUOTES_FILENAME
    tmp_path = target_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(quote_snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(target_path)
    return target_path


def load_fresh_qmt_quotes(
    max_age_seconds: float = 45.0,
    config: AppConfig | None = None,
) -> dict[str, dict[str, Any]]:
    """读取新鲜的 QMT Level-1 五档盘口快照；文件缺失或超出 max_age_seconds 时返回空字典以自动降级。"""
    cfg = config or AppConfig()
    path = cfg.data_dir / "portfolio" / QMT_LIVE_QUOTES_FILENAME
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}

    updated_at = payload.get("updated_at")
    ts_epoch = _parse_snapshot_epoch(updated_at)
    if ts_epoch is None or (time.time() - ts_epoch) > max_age_seconds:
        return {}

    raw_quotes = payload.get("quotes")
    if not isinstance(raw_quotes, dict):
        return {}

    normalized: dict[str, dict[str, Any]] = {}
    for code_key, item in raw_quotes.items():
        if not isinstance(item, dict):
            continue
        norm = _normalize_qmt_quote_item(str(code_key), item, updated_at)
        if norm["price"] > 0:
            normalized[norm["code"]] = norm
    return normalized


def sync_once(log_dir: Path, json_file: Path, owner_email: str, api_url: str | None = None) -> dict[str, Any]:
    """执行一次持仓快照同步，若日志中同时包含五档盘口快照则一并原子落盘。"""
    snapshot, _ = load_latest_snapshot(log_dir=log_dir, json_file=json_file)
    config = AppConfig()
    state = apply_portfolio_snapshot(config, snapshot, owner_email=owner_email)
    quote_snap, _ = load_latest_quote_snapshot(log_dir=log_dir)
    if quote_snap is not None:
        save_qmt_live_quotes(config, quote_snap)
    if api_url:
        _push_snapshot_to_api(api_url, snapshot, owner_email)
    return state


def main() -> int:
    _load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(description="从国金证券 QMT 内置策略日志同步实时持仓")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR, help="QMT userdata/log 目录")
    parser.add_argument("--file", type=Path, default=DEFAULT_QMT_JSON, help="可选：qmt_live_portfolio.json 路径")
    parser.add_argument("--owner", default=DEFAULT_PORTFOLIO_OWNER, help="持仓归属账号标识")
    parser.add_argument("--api-url", "--push-url", dest="api_url", default="", help="可选：推送到远端或本地后端服务根地址")
    parser.add_argument("--watch", action="store_true", help="持续监听日志变化并自动同步")
    parser.add_argument("--interval", type=float, default=2.0, help="watch 模式轮询间隔（秒）")
    parser.add_argument("--backfill-history", action="store_true", help="从历史 QMT 日志回填每日持仓快照")
    args = parser.parse_args()

    if args.backfill_history:
        snapshots = backfill_daily_snapshots_from_logs(args.log_dir, AppConfig(), args.owner)
        print(json.dumps({
            "ok": True,
            "snapshot_count": len(snapshots),
            "snapshots": [
                {
                    "date": s.get("date"),
                    "updated_at": s.get("updated_at"),
                    "total_assets": s.get("total_assets"),
                    "available_cash": s.get("available_cash"),
                    "market_value": s.get("market_value"),
                    "position_ratio_pct": s.get("position_ratio_pct"),
                    "position_count": len(s.get("positions") or []),
                    "day_buy_count": s.get("day_buy_count"),
                    "day_sell_count": s.get("day_sell_count"),
                    "day_trade_amount": s.get("day_trade_amount"),
                }
                for s in snapshots
            ],
        }, ensure_ascii=False, indent=2))
        return 0

    if not args.watch:
        state = sync_once(args.log_dir, args.file, args.owner, args.api_url or None)
        print(json.dumps({
            "ok": True,
            "owner_id": state.get("owner_id"),
            "broker": state.get("broker"),
            "updated_at": state.get("updated_at"),
            "total_assets": state.get("total_assets"),
            "available_cash": state.get("available_cash"),
            "market_value": state.get("market_value"),
            "position_count": len(state.get("positions") or []),
            "positions": state.get("positions"),
        }, ensure_ascii=False, indent=2))
        return 0

    last_sig = None
    last_quote_sig = None
    last_wait_log_epoch = 0.0
    print(f"[sync_portfolio_qmt] watching {args.log_dir} (interval={args.interval}s)...")
    while True:
        try:
            config = AppConfig()
            quote_snap, quote_src = load_latest_quote_snapshot(log_dir=args.log_dir)
            if quote_snap is not None:
                q_sig = (quote_snap.get("updated_at"), len(quote_snap.get("quotes") or {}))
                if q_sig != last_quote_sig:
                    last_quote_sig = q_sig
                    save_qmt_live_quotes(config, quote_snap)
                    print(
                        f"[{quote_snap.get('updated_at')}] synced quotes from "
                        f"{quote_src.name if quote_src else 'log'}: count={len(quote_snap.get('quotes') or {})}",
                        flush=True,
                    )

            snapshot, source_path = load_latest_snapshot(log_dir=args.log_dir, json_file=args.file)
            sig = (snapshot.get("updated_at"), len(snapshot.get("positions") or []), snapshot.get("available_cash"))
            if sig != last_sig:
                last_sig = sig
                state = apply_portfolio_snapshot(config, snapshot, owner_email=args.owner)
                if args.api_url:
                    _push_snapshot_to_api(args.api_url, snapshot, args.owner)
                print(
                    f"[{state.get('updated_at')}] synced from {source_path.name}: "
                    f"total={state.get('total_assets')} cash={state.get('available_cash')} "
                    f"positions={len(state.get('positions') or [])}",
                    flush=True,
                )
        except Exception as exc:
            now_epoch = time.time()
            # 节流 waiting 日志（每 60 秒最多打印一次），避免空日志时段刷爆 /tmp/sync_portfolio_qmt.err.log
            if (now_epoch - last_wait_log_epoch) >= 60.0:
                last_wait_log_epoch = now_epoch
                print(f"[sync_portfolio_qmt] waiting: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
