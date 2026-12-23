from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import math
import re
from typing import Any


RULE_EFFECTIVE_DATE = "20260706"
RULE_SOURCES = {
    "sh": "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml",
    "sz": "https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf",
    "bj": "https://www.bse.cn/jygl_list/200028217.html",
}


def rule_policy(code: str, name: str, trade_date: str) -> dict[str, Any] | None:
    if trade_date < RULE_EFFECTIVE_DATE or not re.fullmatch(r"\d{6}", code):
        return None
    if code.startswith(("4", "8", "920")):
        board, index, ordinary, repeats, limit, exchange = "北交所", "bj899050", 40, 3, 30, "bj"
    elif code.startswith("688"):
        board, index, ordinary, repeats, limit, exchange = "科创板", "sh000688", 30, 3, 20, "sh"
    elif code.startswith(("300", "301")):
        board, index, ordinary, repeats, limit, exchange = "创业板", "sz399102", 30, 3, 20, "sz"
    elif code.startswith("60"):
        board, index, ordinary, repeats, limit, exchange = "沪市主板", "sh000002", 20, 4, 10, "sh"
    elif code.startswith(("000", "001", "002", "003")):
        board, index, ordinary, repeats, limit, exchange = "深市主板", "sz399107", 20, 4, 10, "sz"
    else:
        return None
    return {"board": board, "index": index, "ordinary": ordinary, "repeats": repeats, "limit": limit,
            "up10": 150 if exchange == "bj" else 100, "down10": -60 if exchange == "bj" else -50,
            "up30": 300 if exchange == "bj" else 200, "down30": -75 if exchange == "bj" else -70,
            "source_url": RULE_SOURCES[exchange]}


def positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def is_trigger_reachable(price: Any, target: Any, limit_price: Any, direction: str) -> bool:
    if not all(positive(value) for value in (price, target, limit_price)) or direction not in {"up", "down"}:
        return False
    return price < target <= limit_price if direction == "up" else limit_price <= target < price


def trigger_price(base: float, index_pct: float | Fraction, threshold: float, direction: str) -> float:
    index_value = index_pct if isinstance(index_pct, Fraction) else Fraction(str(index_pct))
    cents = Fraction(str(base)) * (100 + index_value + Fraction(str(threshold)))
    return (math.ceil(cents) if direction == "up" else math.floor(cents)) / 100


def classify_disclosure(row: dict[str, Any]) -> dict[str, Any]:
    code = str(row.get("SECURITY_CODE") or "").zfill(6)
    reason = str(row.get("EXPLANATION") or "")
    kind = "daily"
    if "停牌" in reason:
        kind = "suspension"
    elif "严重" in reason or ("偏离" in reason and re.search(r"(10|十|30|三十)个?交易日", reason)):
        kind = "severe"
    elif "偏离" in reason and re.search(r"(3|三)个?交易日", reason):
        kind = "ordinary"
    elif "换手" in reason and ("异常" in reason or "连续" in reason):
        kind = "turnover"
    sign_matches = set(re.findall(r"(?<![±\d])([+−-])\s*\d+(?:\.\d+)?%", reason))
    signed = "up" if sign_matches == {"+"} else "down" if sign_matches and sign_matches <= {"-", "−"} else None
    wording = reason.replace("涨跌幅", "变动幅")
    verbal = "up" if "涨幅" in wording and "跌幅" not in wording else "down" if "跌幅" in wording and "涨幅" not in wording else None
    mixed = "±" in reason or ("+" in sign_matches and bool(sign_matches & {"-", "−"}))
    direction = None if mixed or (signed and verbal and signed != verbal) else signed or verbal
    return {"code": code, "name": str(row.get("SECURITY_NAME_ABBR") or code),
            "trade_date": str(row.get("TRADE_DATE") or "")[:10].replace("-", ""),
            "kind": kind, "direction": direction, "reason": reason, "event_end_date": str(row.get("TRADE_DATE") or "")[:10].replace("-", ""),
            "asset_type": "stock" if rule_policy(code, "", "20261113") else "convertible_bond" if "转债" in reason or "转债" in str(row.get("SECURITY_NAME_ABBR")) else "other",
            "source": "东财转引交易公开信息", "source_url": f"https://data.eastmoney.com/stock/lhb/{code}.html"}


def evaluate_stock(stock: dict[str, Any], benchmark: dict[str, Any], dates: list[str],
                   disclosures: list[dict[str, Any]], trade_date: str) -> dict[str, Any]:
    code, name = stock["code"], stock["name"]
    policy = rule_policy(code, name, trade_date)
    result = {"code": code, "name": name, "policy": policy, "signals": [], "data_status": "complete",
              "message": None, "source": stock.get("source"), "updated_at": (stock.get("quote") or {}).get("updated_at")}
    if policy is None:
        return {**result, "data_status": "unsupported", "message": "该资产或观察日期不适用当前A股规则"}
    if name.startswith(("N", "C")) or name.endswith("退") or "退市" in name or trade_date in stock.get("unlimited_dates", []):
        return {**result, "data_status": "excluded", "message": "无涨跌幅限制交易日不参与异动计算"}
    if stock.get("resume_unverified"):
        return {**result, "data_status": "insufficient", "message": "复牌重置信息未确认"}
    calendar = [day for day in dates if day <= trade_date]
    prices, indices = stock.get("prices") or {}, benchmark.get("prices") or {}
    if len(calendar) < 36 or calendar[-1] != trade_date or any(
        not positive(prices.get(day)) or not positive(indices.get(day)) for day in calendar[-36:]
    ):
        return {**result, "data_status": "insufficient", "message": "复权价格或对应基准存在缺失交易日，暂不测算"}
    if "volumes" in stock and any(not positive(stock["volumes"].get(day)) for day in calendar[-36:]):
        return {**result, "data_status": "insufficient", "message": "历史成交或停复牌依据不足，暂不测算"}
    price, previous_close = prices[trade_date], prices[calendar[-2]]
    quote = stock.get("quote") or {}
    if quote:
        if not positive(quote.get("price")) or str(quote.get("updated_at") or "")[:10].replace("-", "") != trade_date:
            return {**result, "data_status": "insufficient", "message": "当日报价或原始交易时间未确认"}
        price = quote["price"]
        previous_close = quote.get("previous_close")
        if "volume" in quote and not positive(quote["volume"]):
            return {**result, "data_status": "insufficient", "message": "当日成交证据不足，未把旧价格当作正常成交"}
    if not positive(previous_close) or not positive(price):
        return {**result, "data_status": "insufficient", "message": "前收盘价缺失，无法校验当日触发价"}
    result.update(price=price, pct_change=(price / previous_close - 1) * 100)
    own_events = [event for event in disclosures if event["code"] == code and event["trade_date"] <= trade_date]
    normal_reset = max((e["published_trade_date"] for e in own_events if e["kind"] in {"ordinary", "turnover"} and e.get("published_trade_date") and e["published_trade_date"] < trade_date), default="")
    severe_reset = max((e["published_trade_date"] for e in own_events if e["kind"] == "severe" and e.get("published_trade_date") and e["published_trade_date"] < trade_date), default="")
    resume = stock.get("verified_resume_date")
    if resume and resume <= trade_date:
        prior = max((day for day in calendar if day < resume), default="")
        normal_reset, severe_reset = max(normal_reset, prior), max(severe_reset, prior)
    result.update(ordinary_reset_date=normal_reset or None, severe_reset_date=severe_reset or None)
    unknown_normal = any(e["kind"] in {"ordinary", "turnover"} and not e.get("published_trade_date")
                         and e["trade_date"] < trade_date and e.get("first_seen_date", trade_date) >= calendar[-3] for e in own_events)
    unknown_severe = any(e["kind"] in {"severe", "suspension"} and not e.get("published_trade_date")
                         and (e["trade_date"] < trade_date or e["kind"] == "suspension") and e.get("first_seen_date", trade_date) >= calendar[-30] for e in own_events)
    if unknown_severe:
        return {**result, "data_status": "insufficient", "message": "公布日或复牌参考未确认，严重指标重置日期待核验"}
    if unknown_normal:
        result.update(data_status="partial", message="普通异动公布日待核验，本次未测算受影响的3日指标")
    # Quote and history must already share the same price scale at this boundary.
    prices = {**prices, trade_date: price}
    for rule, window, upper, lower, reset in [
        ("ordinary", 3, policy["ordinary"], -policy["ordinary"], normal_reset),
        ("severe_10", 10, policy["up10"], policy["down10"], severe_reset),
        ("severe_30", 30, policy["up30"], policy["down30"], severe_reset),
    ]:
        if rule == "ordinary" and unknown_normal:
            continue
        for direction, threshold in [("up", upper), ("down", lower)]:
            candidates = []
            for length in range(1, window + 1):
                first, base = calendar[-length], calendar[-length - 1]
                if first <= reset:
                    continue
                index_pct = (Fraction(str(indices[trade_date])) / Fraction(str(indices[base])) - 1) * 100
                deviation = (Fraction(str(prices[trade_date])) / Fraction(str(prices[base])) - 1) * 100 - index_pct
                target = trigger_price(prices[base], index_pct, threshold, direction)
                candidates.append({"rule": rule, "window": length, "max_window": window, "start_date": first,
                                   "direction": direction, "deviation": float(deviation), "_exact_deviation": deviation, "threshold": threshold,
                                   "trigger_price": target, "benchmark_pct": float(index_pct)})
            if not candidates:
                continue
            limit_price = float((Decimal(str(previous_close)) * (1 + Decimal(str(policy["limit"] if direction == "up" else -policy["limit"])) / 100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            hit_candidates = [c for c in candidates if c["_exact_deviation"] >= threshold] if direction == "up" else [c for c in candidates if c["_exact_deviation"] <= threshold]
            reachable = [c for c in candidates if is_trigger_reachable(price, c["trigger_price"], limit_price, direction)]
            if hit_candidates:
                metric = (max if direction == "up" else min)(hit_candidates, key=lambda c: c["_exact_deviation"])
            elif reachable:
                metric = (min if direction == "up" else max)(reachable, key=lambda c: c["trigger_price"])
            else:
                continue
            hit, target = bool(hit_candidates), metric["trigger_price"]
            metric.pop("_exact_deviation")
            metric.update(status="triggered" if hit else "warning" if reachable and positive(target) else "normal",
                          space_pct=(target / price - 1) * 100, required_today_pct=(target / previous_close - 1) * 100,
                          space_today_pct=(target - price) / previous_close * 100,
                          assumption="假设基准指数维持当前点位", limit_price=limit_price)
            if metric["status"] != "normal":
                result["signals"].append(metric)
    for direction in ("up", "down"):
        event_dates = {e["trade_date"] for e in own_events if e["kind"] == "ordinary" and e.get("direction") == direction
                       and e["trade_date"] in calendar[-10:] and e["trade_date"] > severe_reset}
        if len(event_dates) >= policy["repeats"]:
            result["signals"].append({"rule": "repeated", "direction": direction, "status": "triggered",
                                      "count": len(event_dates), "threshold": policy["repeats"], "max_window": 10})
    turnover = stock.get("turnover") or {}
    values = [turnover.get(day) for day in calendar[-8:]]
    result["turnover_calculated"] = False
    if policy["board"].endswith("主板") and not unknown_normal and calendar[-3] > normal_reset and all(isinstance(v, (float, int)) and math.isfinite(v) and v >= 0 for v in values):
        result["turnover_calculated"] = True
        baseline = sum(values[:5]) / 5
        recent = sum(values[5:])
        if baseline > 0 and recent >= 20 and recent / 3 / baseline >= 30:
            result["signals"].append({"rule": "turnover", "status": "triggered", "direction": None, "threshold": 30,
                                      "ratio": recent / 3 / baseline, "total_turnover": recent})
    return result
