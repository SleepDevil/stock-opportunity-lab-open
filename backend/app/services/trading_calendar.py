from __future__ import annotations

from datetime import date, datetime
import json
import urllib.request
from zoneinfo import ZoneInfo

from app.config import AppConfig


def fetch_calendar_dates(timeout: float = 5) -> list[str]:
    import pandas as pd
    import py_mini_racer
    from akshare.stock.cons import hk_js_decode
    from app.services.data_provider import MARKET_DATA_RUNTIME_LOCK
    from app.services.stock_quotes import verified_ssl_context
    with urllib.request.urlopen("https://finance.sina.com.cn/realstock/company/klc_td_sh.txt", timeout=timeout, context=verified_ssl_context()) as response:
        text = response.read().decode("utf-8")
    if not MARKET_DATA_RUNTIME_LOCK.acquire(timeout=timeout):
        raise TimeoutError("行情解析暂忙，交易日历未更新")
    try:
        decoder = py_mini_racer.MiniRacer()
        decoder.eval(hk_js_decode, timeout=1000)
        values = decoder.call("d", text.split("=", 1)[1].split(";", 1)[0].strip().strip('"'), timeout=1000)
    finally:
        MARKET_DATA_RUNTIME_LOCK.release()
    dates = set(pd.to_datetime(values).strftime("%Y-%m-%d"))
    dates.add("1992-05-04")
    return sorted(dates)


def load_trading_calendar(config: AppConfig, *, today: date | None = None, timeout: float | None = None) -> dict[str, object]:
    current = today or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    today_key = current.isoformat()
    config.ensure_dirs()
    path = config.raw_dir / "trading_calendar.json"
    cached = {}
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    dates = cached.get("dates", [])
    if cached.get("fetched_on") != today_key:
        try:
            dates = fetch_calendar_dates() if timeout is None else fetch_calendar_dates(timeout)
            if not dates:
                raise ValueError("交易日历为空")
            path.write_text(json.dumps({"fetched_on": today_key, "dates": dates}), encoding="utf-8")
        except Exception:
            if not dates or max(dates) < today_key:
                raise ValueError("交易日历暂时不可用，请稍后重试。")
    allowed = sorted({value for value in dates if value <= today_key and date.fromisoformat(value).weekday() < 5})
    return {"today": today_key, "dates": allowed, "source": "sina_exchange_calendar"}
