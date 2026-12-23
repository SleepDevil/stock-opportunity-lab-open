from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from statistics import median
import subprocess
import threading
from typing import Any, Callable
import urllib.request

from app.services.data_provider import normalize_stock_code
from app.services.stock_quotes import (
    SHANGHAI_TZ,
    fetch_eastmoney_selected_quotes,
    fetch_tencent_selected_quotes,
    optional_number,
    read_json_response,
    tencent_quote_symbol,
)

# 按交易日缓存东财最新定期财报核心指标，避免盘中高频重复请求静态财报接口。
_FINANCIAL_SNAPSHOT_LOCK = threading.Lock()
_FINANCIAL_SNAPSHOT_CACHE: dict[str, dict[str, dict[str, Any]]] = {}

PRICE_DIVERGENCE_WARN_PCT = 0.35


def fetch_sina_batch_quotes(codes: list[str], timeout: float = 4.0) -> dict[str, dict[str, Any]]:
    """从新浪 hq.sinajs.cn 批量拉取实时盘口，作为腾讯与东方财富之外的第三路独立交叉核验源。"""
    cleaned = sorted({normalize_stock_code(c) for c in codes if str(c).strip()})
    if not cleaned:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for idx in range(0, len(cleaned), 80):
        batch = cleaned[idx:idx + 80]
        symbols = [tencent_quote_symbol(c) for c in batch]
        url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
        raw_text = ""
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 StockOpportunityLab/0.1",
                    "Referer": "https://finance.sina.com.cn/",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_text = resp.read().decode("gbk", errors="ignore")
        except Exception:
            try:
                proc = subprocess.run(
                    [
                        "curl",
                        "--silent",
                        "--show-error",
                        "--fail",
                        "--max-time",
                        str(max(2, int(timeout))),
                        "-H",
                        "Referer: https://finance.sina.com.cn/",
                        url,
                    ],
                    check=True,
                    capture_output=True,
                    timeout=timeout + 2,
                )
                raw_text = proc.stdout.decode("gbk", errors="ignore")
            except Exception:
                continue

        for line in raw_text.splitlines():
            if '="' not in line:
                continue
            lhs, rhs = line.split('="', 1)
            sym = lhs.split("hq_str_")[-1].strip()
            code = sym[2:].zfill(6) if len(sym) >= 8 else ""
            parts = rhs.rsplit('"', 1)[0].split(",")
            if len(code) != 6 or not code.isdigit() or len(parts) < 10:
                continue
            name = parts[0].strip()
            open_px = optional_number(parts[1])
            prev_close = optional_number(parts[2])
            price = optional_number(parts[3])
            high_px = optional_number(parts[4])
            low_px = optional_number(parts[5])
            vol_shares = optional_number(parts[8])
            amount = optional_number(parts[9])
            if price is None or price <= 0:
                continue
            pct = (
                round((price / prev_close - 1.0) * 100.0, 2)
                if (prev_close is not None and prev_close > 0)
                else None
            )
            updated_at: str | None = None
            if len(parts) >= 32 and parts[30] and parts[31]:
                updated_at = f"{parts[30].strip()}T{parts[31].strip()}+08:00"
            # 新浪股票成交量字段 [8] 为股（转债为张），折算为手以对齐腾讯/东财口径。
            lot_div = 10.0 if code.startswith(("11", "12")) else 100.0
            result[code] = {
                "code": code,
                "name": name,
                "price": price,
                "open": open_px,
                "previous_close": prev_close,
                "high": high_px,
                "low": low_px,
                "pct_change": pct,
                "volume": round(vol_shares / lot_div, 2) if vol_shares is not None else None,
                "amount": amount,
                "updated_at": updated_at,
                "source": "sina",
            }
    return result


def fetch_eastmoney_latest_financial_snapshot(
    codes: list[str],
    *,
    trade_date: str | None = None,
    timeout: float = 5.0,
) -> dict[str, dict[str, Any]]:
    """批量拉取东财数据中心最新定期财报归母净利润与同比增速，防止单一行情接口缺失/静态PE误杀盈利股。"""
    cleaned = sorted({
        normalize_stock_code(c)
        for c in codes
        if str(c).strip() and not normalize_stock_code(c).startswith(("11", "12", "51", "56", "58", "15"))
    })
    if not cleaned:
        return {}

    day_key = trade_date or datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
    with _FINANCIAL_SNAPSHOT_LOCK:
        day_bucket = _FINANCIAL_SNAPSHOT_CACHE.setdefault(day_key, {})
        missing = [c for c in cleaned if c not in day_bucket]

    fetched: dict[str, dict[str, Any]] = {}
    for idx in range(0, len(missing), 40):
        batch = missing[idx:idx + 40]
        quoted_codes = ",".join(f"%22{c}%22" for c in batch)
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPT_LICO_FN_CPD"
            "&columns=SECURITY_CODE,SECURITY_NAME_ABBR,REPORTDATE,BASIC_EPS,TOTAL_OPERATE_INCOME,PARENT_NETPROFIT,YSTZ,SJLTZ,WEIGHTAVG_ROE"
            f"&filter=(SECURITY_CODE%20in%20({quoted_codes}))"
            "&pageNumber=1&pageSize=200&sortTypes=-1&sortColumns=REPORTDATE"
        )
        rows: list[dict[str, Any]] = []
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 StockOpportunityLab/0.1"})
            payload = read_json_response(req, timeout=timeout)
            rows = (payload.get("result") or {}).get("data") or []
        except Exception:
            try:
                proc = subprocess.run(
                    ["curl", "--silent", "--show-error", "--fail", "--max-time", str(max(2, int(timeout))), url],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=timeout + 2,
                )
                payload = json.loads(proc.stdout)
                rows = (payload.get("result") or {}).get("data") or []
            except Exception:
                rows = []

        for row in rows:
            if not isinstance(row, dict):
                continue
            code = str(row.get("SECURITY_CODE") or "").strip().zfill(6)
            if len(code) != 6 or code in fetched:
                continue
            netprofit = optional_number(row.get("PARENT_NETPROFIT"))
            eps = optional_number(row.get("BASIC_EPS"))
            rev_yoy = optional_number(row.get("YSTZ"))
            prof_yoy = optional_number(row.get("SJLTZ"))
            fetched[code] = {
                "code": code,
                "report_date": str(row.get("REPORTDATE") or "")[:10],
                "basic_eps": eps,
                "parent_netprofit": netprofit,
                "parent_netprofit_wan": round(netprofit / 1e4, 2) if netprofit is not None else None,
                "revenue_yoy_pct": round(float(rev_yoy), 2) if rev_yoy is not None else None,
                "profit_yoy_pct": round(float(prof_yoy), 2) if prof_yoy is not None else None,
                "roe": optional_number(row.get("WEIGHTAVG_ROE")),
                "is_profitable": (netprofit > 0) if netprofit is not None else ((eps > 0) if eps is not None else None),
            }

    with _FINANCIAL_SNAPSHOT_LOCK:
        day_bucket = _FINANCIAL_SNAPSHOT_CACHE.setdefault(day_key, {})
        for c, val in fetched.items():
            day_bucket[c] = val
        return {c: day_bucket[c] for c in cleaned if c in day_bucket}


def merge_and_verify_multi_source_quote(
    code: str,
    *,
    tencent_row: dict[str, Any] | None,
    eastmoney_row: dict[str, Any] | None,
    sina_row: dict[str, Any] | None,
    financial_row: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """对单只标的融合腾讯、东方财富、新浪三路实时报价与东财最新财报，执行价格一致性核验与缺失字段互补。"""
    source_rows: list[tuple[str, dict[str, Any]]] = []
    for src_name, row in (("eastmoney", eastmoney_row), ("tencent", tencent_row), ("sina", sina_row)):
        if isinstance(row, dict) and (optional_number(row.get("price")) or 0.0) > 0:
            source_rows.append((src_name, row))
    if not source_rows:
        return None

    sources_used = [name for name, _ in source_rows]
    prices = [float(optional_number(r.get("price")) or 0.0) for _, r in source_rows]
    med_price = float(median(prices))
    max_div_pct = (
        round(((max(prices) - min(prices)) / med_price) * 100.0, 3)
        if (len(prices) >= 2 and med_price > 0)
        else 0.0
    )

    warnings: list[str] = []
    price_pairs = ", ".join(f"{n}={optional_number(r.get('price'))}" for n, r in source_rows)
    # 选择主基准源：无明显分歧时优先东财/腾讯（字段最全）；若出现 >0.35% 价格分歧且有3源，取最贴近三源中位数的源以剔除卡死单源
    if len(source_rows) >= 3 and max_div_pct > PRICE_DIVERGENCE_WARN_PCT:
        primary_src, primary = min(
            source_rows,
            key=lambda pair: abs(float(optional_number(pair[1].get("price")) or 0.0) - med_price),
        )
        warnings.append(f"多源现价偏差 {max_div_pct:.2f}%（{price_pairs}），已按三源中位共识采用 {primary_src}")
    else:
        if max_div_pct > PRICE_DIVERGENCE_WARN_PCT:
            warnings.append(f"双源现价偏差 {max_div_pct:.2f}%（{price_pairs}）")
        primary_src, primary = source_rows[0]

    merged: dict[str, Any] = dict(primary)
    merged["code"] = normalize_stock_code(code)

    # 字段级互补回填：任何主源缺失的估值、换手、市值、均价、开高低收从其余可用源自动补齐
    backfill_fields = (
        "name",
        "open",
        "previous_close",
        "high",
        "low",
        "pct_change",
        "change",
        "volume",
        "amount",
        "turnover",
        "float_market_cap",
        "total_market_cap",
        "pe_ttm",
        "pe_dynamic",
        "pb",
        "volume_ratio",
        "exchange_vwap",
        "updated_at",
    )
    for field_name in backfill_fields:
        cur_val = merged.get(field_name)
        if cur_val not in (None, ""):
            continue
        for _, candidate in source_rows:
            alt = candidate.get(field_name)
            if alt not in (None, ""):
                merged[field_name] = alt
                break

    pe_ttm = optional_number(merged.get("pe_ttm"))
    pe_dyn = optional_number(merged.get("pe_dynamic"))
    fin_profit = (financial_row or {}).get("is_profitable")
    if isinstance(fin_profit, bool):
        is_profitable: bool | None = fin_profit
        if fin_profit and (pe_ttm is None or pe_ttm <= 0):
            warnings.append("行情单源PE缺失或静态为负，东财最新财报归母净利为正已纠偏放行")
    elif pe_ttm is not None and pe_ttm != 0:
        is_profitable = pe_ttm > 0
    elif pe_dyn is not None and pe_dyn != 0:
        is_profitable = pe_dyn > 0
    else:
        is_profitable = None

    merged["is_profitable"] = is_profitable
    merged["quote_verification"] = {
        "primary_source": primary_src,
        "sources_agreed": sources_used,
        "source_count": len(sources_used),
        "max_price_divergence_pct": max_div_pct,
        "consensus": (
            "VERIFIED_MULTI_SOURCE"
            if len(sources_used) >= 2 and max_div_pct <= PRICE_DIVERGENCE_WARN_PCT
            else ("DIVERGENCE_RESOLVED" if len(sources_used) >= 2 else "SINGLE_SOURCE_FALLBACK")
        ),
        "is_profitable": is_profitable,
        "financial_report_date": (financial_row or {}).get("report_date"),
        "parent_netprofit_wan": (financial_row or {}).get("parent_netprofit_wan"),
        "revenue_yoy_pct": (financial_row or {}).get("revenue_yoy_pct"),
        "profit_yoy_pct": (financial_row or {}).get("profit_yoy_pct"),
        "warnings": warnings,
    }
    return merged


def fetch_cross_verified_quotes(
    codes: list[str],
    *,
    include_financials: bool = True,
    trade_date: str | None = None,
    timeout: float = 5.0,
    tencent_fetcher: Callable[[list[str]], list[dict[str, Any]]] | None = None,
    eastmoney_fetcher: Callable[[list[str]], list[dict[str, Any]]] | None = None,
    sina_fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
    financial_fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    """并发拉取腾讯、东方财富、新浪三路实时行情及东财最新财报，返回多源交叉校验后的标准化报价字典。"""
    cleaned = sorted({normalize_stock_code(c) for c in codes if str(c).strip()})
    if not cleaned:
        return {}

    tx_fn = tencent_fetcher or (lambda cs: fetch_tencent_selected_quotes(cs, timeout=timeout))
    em_fn = eastmoney_fetcher or fetch_eastmoney_selected_quotes
    sn_fn = sina_fetcher or (lambda cs: fetch_sina_batch_quotes(cs, timeout=min(timeout, 4.0)))
    fn_fn = financial_fetcher or (
        lambda cs: fetch_eastmoney_latest_financial_snapshot(cs, trade_date=trade_date, timeout=timeout)
    )

    def load_tx() -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(cleaned), 80):
            try:
                for row in tx_fn(cleaned[i:i + 80]):
                    out[normalize_stock_code(row["code"])] = row
            except Exception:
                continue
        return out

    def load_em() -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(cleaned), 60):
            try:
                for row in em_fn(cleaned[i:i + 60]):
                    out[normalize_stock_code(row["code"])] = row
            except Exception:
                continue
        return out

    def load_sn() -> dict[str, dict[str, Any]]:
        try:
            return sn_fn(cleaned)
        except Exception:
            return {}

    def load_fin() -> dict[str, dict[str, Any]]:
        if not include_financials:
            return {}
        try:
            return fn_fn(cleaned)
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="multi-quote") as pool:
        f_tx = pool.submit(load_tx)
        f_em = pool.submit(load_em)
        f_sn = pool.submit(load_sn)
        f_fin = pool.submit(load_fin)
        tx_map = f_tx.result()
        em_map = f_em.result()
        sn_map = f_sn.result()
        fin_map = f_fin.result()

    verified: dict[str, dict[str, Any]] = {}
    for code in cleaned:
        merged = merge_and_verify_multi_source_quote(
            code,
            tencent_row=tx_map.get(code),
            eastmoney_row=em_map.get(code),
            sina_row=sn_map.get(code),
            financial_row=fin_map.get(code),
        )
        if merged is not None:
            verified[code] = merged
    return verified
