from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
from contextvars import ContextVar, copy_context
from datetime import datetime, timedelta, time as clock_time
import json
import logging
import threading
import time
from typing import Any, Iterable
import urllib.parse
import urllib.request

from app.config import AppConfig
from app.services.data_provider import tencent_symbol
from app.services.learning_store import connect, execute, row_value, timestamp
from app.services.regulatory_rules import classify_disclosure, evaluate_stock, positive, rule_policy
from app.services.stock_quotes import SHANGHAI_TZ, fetch_tencent_quotes, optional_number, tencent_quote_row, verified_ssl_context
from app.services.trading_calendar import load_trading_calendar
from app.utils import normalize_trade_date

LOGGER = logging.getLogger("stock_lab.regulatory_alerts")
_HISTORY_CACHE_SESSION: ContextVar[tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], threading.Lock] | None] = ContextVar(
    "_HISTORY_CACHE_SESSION",
    default=None,
)


def current_shanghai_time() -> datetime:
    """Return the current wall-clock time in Asia/Shanghai."""
    return datetime.now(SHANGHAI_TZ)


def ensure_cache(config: AppConfig) -> None:
    with connect(config) as conn:
        execute(conn, "CREATE TABLE IF NOT EXISTS regulatory_data_cache (cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL, fetched_at TEXT NOT NULL)")


def read_cache(config: AppConfig, key: str) -> dict[str, Any] | None:
    with connect(config) as conn:
        row = execute(conn, "SELECT payload_json, fetched_at FROM regulatory_data_cache WHERE cache_key = ?", (key,)).fetchone()
    if row is None:
        return None
    return {**json.loads(row_value(row, "payload_json")), "cached_at": row_value(row, "fetched_at")}


def read_history_cache_for_date(config: AppConfig, trade_date: str) -> dict[str, dict[str, Any]]:
    """Preload all cached history entries for a trade date in a single database query."""
    pattern = f"history:%:{trade_date}:%"
    with connect(config) as conn:
        rows = execute(
            conn,
            "SELECT cache_key, payload_json, fetched_at FROM regulatory_data_cache WHERE cache_key LIKE ?",
            (pattern,),
        ).fetchall()
    return {
        str(row_value(row, "cache_key")): {
            **json.loads(row_value(row, "payload_json")),
            "cached_at": row_value(row, "fetched_at"),
        }
        for row in rows
    }


def write_cache(config: AppConfig, key: str, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    with connect(config) as conn:
        execute(conn, "INSERT INTO regulatory_data_cache(cache_key,payload_json,fetched_at) VALUES (?,?,?) ON CONFLICT(cache_key) DO UPDATE SET payload_json=excluded.payload_json,fetched_at=excluded.fetched_at", (key, encoded, timestamp()))


def write_cache_batch(config: AppConfig, entries: dict[str, dict[str, Any]]) -> None:
    """Persist multiple regulatory cache entries in a single database transaction."""
    if not entries:
        return
    now_iso = timestamp()
    with connect(config) as conn:
        for key, payload in entries.items():
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            execute(
                conn,
                "INSERT INTO regulatory_data_cache(cache_key,payload_json,fetched_at) VALUES (?,?,?) "
                "ON CONFLICT(cache_key) DO UPDATE SET payload_json=excluded.payload_json,fetched_at=excluded.fetched_at",
                (key, encoded, now_iso),
            )


def fetch_json(url: str, params: dict[str, Any], deadline: float) -> dict[str, Any]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("异动数据读取超时")
    request = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"})
    with urllib.request.urlopen(request, timeout=min(3.5, remaining), context=verified_ssl_context()) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise ValueError("行情返回格式无效")
    return payload


def fetch_disclosures(trade_date: str, deadline: float) -> list[dict[str, Any]]:
    end = datetime.strptime(trade_date, "%Y%m%d")
    start = end - timedelta(days=80)
    params = {"reportName": "RPT_DAILYBILLBOARD_DETAILSNEW", "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLANATION",
              "filter": f"(TRADE_DATE>='{start:%Y-%m-%d}')(TRADE_DATE<='{end:%Y-%m-%d}')",
              "sortColumns": "TRADE_DATE,SECURITY_CODE", "sortTypes": "-1,1", "pageSize": 500, "pageNumber": 1,
              "source": "WEB", "client": "WEB"}
    rows: list[dict[str, Any]] = []
    page, pages, total = 1, 1, None
    while page <= pages:
        params["pageNumber"] = page
        response = fetch_json("https://datacenter-web.eastmoney.com/api/data/v1/get", params, deadline)
        result = response.get("result") or {}
        if response.get("success") is not True or not isinstance(result.get("data"), list):
            raise ValueError("交易公开信息尚未返回完整数据")
        declared_pages, declared_count = int(result["pages"]), int(result["count"])
        if page == 1:
            pages, total = declared_pages, declared_count
        if pages != declared_pages or total != declared_count or not 1 <= pages <= 100:
            raise ValueError("交易公开信息分页不完整或读取期间发生变化")
        rows.extend(result["data"])
        page += 1
    if len(rows) != total:
        raise ValueError("交易公开信息不完整，拒绝作为完整名单展示")
    unique = {}
    for raw in rows:
        row = classify_disclosure(raw)
        if not start.strftime("%Y%m%d") <= row["trade_date"] <= trade_date or len(row["code"]) != 6 or not row["code"].isdigit():
            raise ValueError("交易公开信息的股票身份或日期无效")
        if row["kind"] != "daily":
            unique[(row["code"], row["trade_date"], row["reason"])] = row
    return list(unique.values())


def fetch_history(symbol: str, trade_date: str, adjusted: bool, deadline: float) -> dict[str, Any]:
    """Fetch daily K-line history from Tencent and verify today's ex-dividend alignment."""
    day = (datetime.strptime(trade_date, "%Y%m%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    current = trade_date == current_shanghai_time().strftime("%Y%m%d")
    if adjusted and not current:
        raise ValueError("历史目标日复权因素待核验，暂不测算历史价格")
    adjustment = "qfq" if adjusted else ""
    response = fetch_json("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get", {"param": f"{symbol},day,,{day},80,{adjustment}"}, deadline)
    payload = (response.get("data") or {}).get(symbol) or {}
    rows = payload.get(adjustment + "day")
    if response.get("code") != 0 or not isinstance(rows, list) or not rows:
        raise ValueError(("前复权" if current else "后复权") + "日线不可用" if adjusted else "对应基准日线不可用")
    prices, volumes = {}, {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 3:
            raise ValueError("日线格式无效")
        date_key = datetime.strptime(str(row[0]), "%Y-%m-%d").strftime("%Y%m%d")
        close = optional_number(row[2])
        if not positive(close) or date_key in prices:
            raise ValueError("日线价格或重复日期无效")
        if date_key <= trade_date:
            prices[date_key] = close
            volumes[date_key] = optional_number(row[5]) if len(row) >= 6 else None
    fields = (payload.get("qt") or {}).get(symbol) or []
    quote = tencent_quote_row(symbol, [str(value) for value in fields])
    if adjusted and current:
        prior = max((date_key for date_key in prices if date_key < trade_date), default="")
        today_close = prices.get(trade_date)
        # Tencent's qfqday omits today's bar intraday and immediately after 15:00 close
        # until evening settlement, while qt already exposes today's ex-dividend previous_close.
        # Matching prices[prior] against quote["previous_close"] proves qfq alignment even
        # before today's bar appears; when today's bar is present, verify it matches quote["price"].
        if (not quote or str(quote["updated_at"])[:10].replace("-", "") != trade_date
            or not positive(prices.get(prior))
            or not positive(quote.get("previous_close"))
            or (today_close is not None and (not positive(today_close) or abs(today_close - quote["price"]) > 0.011))
            or abs(prices[prior] - quote["previous_close"]) > 0.011):
            raise ValueError("前复权曲线尚未与当日除权参考对齐")
    if current:
        prices.pop(trade_date, None)
        volumes.pop(trade_date, None)
    return {"prices": prices, "volumes": volumes, "quote": quote, "adjustment_verified": adjusted and current,
            "source": "tencent:" + adjustment if adjusted else "tencent:index_daily"}


def cached_history(config: AppConfig, symbol: str, trade_date: str, adjusted: bool, deadline: float) -> dict[str, Any]:
    """Read or fetch daily history, reusing the active batch cache session when present."""
    key = f"history:{symbol}:{trade_date}:{'qfq' if adjusted else 'raw'}"
    session = _HISTORY_CACHE_SESSION.get()
    if session is not None:
        prefetched, pending, lock = session
        with lock:
            cached = pending.get(key) or prefetched.get(key)
    else:
        cached = read_cache(config, key)
    if cached and len(cached.get("prices") or {}) >= 35 and (not adjusted or (cached.get("adjustment_verified") and "volumes" in cached)):
        return cached
    payload = fetch_history(symbol, trade_date, adjusted, deadline)
    if len(payload["prices"]) >= 35:
        if session is not None:
            _, pending, lock = session
            with lock:
                pending[key] = payload
        else:
            write_cache(config, key, payload)
    return payload


def validate_quote(quote: dict[str, Any], trade_date: str, now: datetime) -> None:
    updated = datetime.fromisoformat(str(quote.get("updated_at") or ""))
    if updated.tzinfo is None:
        raise ValueError("报价时区未核验")
    updated = updated.astimezone(SHANGHAI_TZ)
    if updated.strftime("%Y%m%d") != trade_date or not positive(quote.get("price")) or (updated - now).total_seconds() > 120:
        raise ValueError("报价日期、价格或原始时间未核验")
    if now.time() >= clock_time(15):
        if updated.time() < clock_time(15):
            raise ValueError("报价尚未到收盘阶段")
    elif (now - updated).total_seconds() > 1200:
        raise ValueError("盘中报价已过期")


def load_regulatory_alerts(config: AppConfig, trade_date: str, stocks: Iterable[dict[str, str]] = (), *, time_budget: float = 45, refresh: bool = False) -> dict[str, Any]:
    """Load disclosures, validate live quotes, and evaluate regulatory movement alerts."""
    trade_date = normalize_trade_date(trade_date)
    now = current_shanghai_time()
    current = trade_date == now.strftime("%Y%m%d")
    deadline = time.monotonic() + time_budget
    ensure_cache(config)
    notices = ["触发价假设基准指数维持当前点位；测算不代表交易所认定、重点监控或停牌。",
               "价格测算覆盖近期公开异动股票与自选；换手异常参考已披露记录。"]
    disclosure_key = f"disclosures:{trade_date}"
    cached = read_cache(config, disclosure_key)
    disclosures, complete = [], False
    if cached and not refresh and (now - datetime.fromisoformat(cached["cached_at"]).astimezone(SHANGHAI_TZ)).total_seconds() < 300:
        disclosures, complete = cached["rows"], True
    else:
        try:
            disclosures = fetch_disclosures(trade_date, deadline)
            observations = read_cache(config, "disclosure_observations") or {"dates": {}}
            for row in disclosures:
                event_key = f"{row['code']}:{row['trade_date']}:{row['reason']}"
                row["first_seen_date"] = observations["dates"].setdefault(event_key, now.strftime("%Y%m%d"))
            write_cache(config, "disclosure_observations", {"dates": observations["dates"]})
            write_cache(config, disclosure_key, {"rows": disclosures})
            complete = True
        except Exception:
            if cached:
                disclosures = cached["rows"]
            notices.append("公开披露数据未完整更新，不能据此判断今日无异动。")
    selected = {str(row["code"]).zfill(6): str(row.get("name") or row["code"]) for row in stocks}
    candidates = dict(selected)
    for row in disclosures:
        if row["asset_type"] == "stock" and row["trade_date"] >= (datetime.strptime(trade_date, "%Y%m%d") - timedelta(days=45)).strftime("%Y%m%d"):
            candidates.setdefault(row["code"], row["name"])
    items, quotes, benchmarks = [], {}, {}
    try:
        if time.monotonic() >= deadline:
            raise TimeoutError()
        calendar = [d.replace("-", "") for d in load_trading_calendar(config, timeout=min(3, deadline - time.monotonic()))["dates"] if d.replace("-", "") <= trade_date]
    except Exception:
        calendar = []
        notices.append("交易日历未确认，价格异动暂不测算。")
    if current:
        try:
            symbols = list(candidates)
            for start in range(0, len(symbols), 100):
                if time.monotonic() >= deadline:
                    break
                for row in fetch_tencent_quotes([tencent_symbol(c) for c in symbols[start:start + 100]], timeout=min(3.5, deadline - time.monotonic())):
                    try:
                        validate_quote(row, trade_date, now)
                        quotes[row["code"]] = row
                    except ValueError:
                        pass
        except Exception:
            notices.append("部分当日报价不可用，未使用旧行情补齐。")
        if now.hour >= 15:
            notices.append("当日交易所和公司披露可能仍在更新，收盘测算与公开记录分别展示。")
    policies = {code: rule_policy(code, name, trade_date) for code, name in candidates.items()}
    index_symbols = sorted({p["index"] for p in policies.values() if p}) if current and complete else []
    if not current:
        notices.append("历史日期仅展示当前已收录的公开记录；目标日价格调整因素待核验，暂不提供历史触发价。")
    index_quotes = {}
    if current and index_symbols and time.monotonic() < deadline:
        index_issue = False
        try:
            for row in fetch_tencent_quotes(index_symbols, timeout=min(3.5, deadline - time.monotonic())):
                try:
                    validate_quote(row, trade_date, now)
                    index_quotes[row["code"]] = row
                except ValueError:
                    index_issue = True
        except Exception:
            index_issue = True
        if index_issue:
            notices.append("部分基准指数未确认同一行情阶段，相关测算暂停。")
    prefetched_history = read_history_cache_for_date(config, trade_date) if current and complete else {}
    pending_history: dict[str, dict[str, Any]] = {}
    cache_token = _HISTORY_CACHE_SESSION.set((prefetched_history, pending_history, threading.Lock()))
    try:
        for symbol in index_symbols:
            try:
                benchmarks[symbol] = cached_history(config, symbol, trade_date, False, deadline).copy()
                if current:
                    index_quote = index_quotes[symbol[2:]]
                    benchmarks[symbol]["prices"] = {**benchmarks[symbol]["prices"], trade_date: index_quote["price"]}
                    benchmarks[symbol]["updated_at"] = index_quote["updated_at"]
            except Exception:
                benchmarks[symbol] = {"prices": {}}
        def evaluate(candidate: tuple[str, str]) -> dict[str, Any]:
            code, name = candidate
            policy = policies[code]
            if not current:
                return {"code": code, "name": name, "signals": [], "policy": policy, "data_status": "unsupported", "message": "历史价格调整因素待核验，本次仅展示公开记录", "is_watchlist": code in selected}
            if not complete:
                return {"code": code, "name": name, "signals": [], "policy": policy, "data_status": "insufficient", "message": "披露数据尚未核验，无法确认指标重置依据", "is_watchlist": code in selected}
            if policy is None:
                return {"code": code, "name": name, "signals": [], "policy": None, "data_status": "unsupported", "message": "该资产或日期不适用当前规则", "is_watchlist": code in selected}
            history = cached_history(config, tencent_symbol(code), trade_date, True, deadline)
            prices = history["prices"].copy()
            quote = quotes.get(code) if current else None
            if current:
                reference = history.get("quote") or {}
                prior = calendar[-2] if len(calendar) >= 2 else ""
                if (not quote or not positive(quote.get("previous_close")) or not positive(prices.get(prior))
                    or str(reference.get("updated_at") or "")[:10].replace("-", "") != trade_date
                    or not positive(reference.get("previous_close"))
                    or abs(reference["previous_close"] - quote["previous_close"]) > 0.011):
                    raise ValueError("当日报价与复权前收盘引用不一致")
                if not history.get("adjustment_verified") or abs(prices[prior] - quote["previous_close"]) > 0.011:
                    raise ValueError("复权曲线未确认包含当日价格调整")
                prices[trade_date] = quote["price"]
            volumes = {**history.get("volumes", {}), trade_date: quote.get("volume")}
            result = evaluate_stock({"code": code, "name": quote.get("name") or name, "prices": prices, "volumes": volumes, "quote": quote, "source": history["source"]}, benchmarks[policy["index"]], calendar, disclosures, trade_date)
            result["benchmark_updated_at"] = benchmarks[policy["index"]].get("updated_at")
            result["is_watchlist"] = code in selected
            return result
        executor = ThreadPoolExecutor(max_workers=8)
        futures = {executor.submit(copy_context().run, evaluate, pair): pair for pair in candidates.items() if time.monotonic() < deadline}
        try:
            for future in as_completed(futures, timeout=max(0.01, deadline - time.monotonic())):
                code, name = futures[future]
                try:
                    item = future.result()
                except Exception as exc:
                    item = {"code": code, "name": name, "policy": policies[code], "signals": [], "data_status": "insufficient", "message": str(exc) if isinstance(exc, ValueError) else "行情来源暂不可用，历史或基准未核验", "is_watchlist": code in selected}
                items.append(item)
        except FuturesTimeout:
            notices.append("本次测算达到时间预算，未完成的标的保留数据不足状态。")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    finally:
        _HISTORY_CACHE_SESSION.reset(cache_token)
        if pending_history:
            try:
                write_cache_batch(config, pending_history)
            except Exception as exc:
                LOGGER.warning("Failed to persist regulatory history cache batch (%d entries): %s", len(pending_history), exc)
    evaluated = {row["code"] for row in items}
    for code, name in candidates.items():
        if code not in evaluated:
            items.append({"code": code, "name": name, "policy": policies[code], "signals": [], "data_status": "insufficient", "message": "本次数据更新尚未完成", "is_watchlist": code in selected})
    ready = sum(row["data_status"] in {"complete", "partial"} for row in items)
    for row in items:
        if quote := quotes.get(row["code"]):
            row.setdefault("price", quote["price"])
            row.setdefault("pct_change", quote.get("pct_change"))
            if not row.get("updated_at"):
                row["updated_at"] = quote["updated_at"]
    items.sort(key=lambda row: (not row.get("is_watchlist", False), not any(s["status"] == "triggered" for s in row["signals"]), not bool(row["signals"]), row["code"]))
    return {"trade_date": trade_date, "generated_at": now.isoformat(timespec="seconds"), "phase": "closing" if current and now.time() >= clock_time(15) else "intraday" if current else "historical", "data_status": "complete" if complete and ready == len(candidates) and not any(row["data_status"] == "partial" for row in items) else "partial" if ready or disclosures else "unavailable",
            "disclosures_complete": complete, "disclosure_source": "东财转引交易公开信息", "quote_source": "腾讯实时行情与前复权日线" if current else "历史价格测算待核验",
            "candidate_count": len(candidates), "evaluated_count": ready, "failed_count": len(candidates) - ready,
            "items": items, "disclosures": disclosures, "notices": notices}
