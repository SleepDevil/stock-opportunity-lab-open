import time
from datetime import datetime

import pytest

from app.config import AppConfig, ScreenConfig
from app.services import regulatory_alerts


def test_disclosures_follow_actual_page_count_and_keep_bonds(monkeypatch):
    calls = []
    def fetch(url, params, deadline):
        page = params["pageNumber"]
        calls.append(page)
        return {"success": True, "result": {"pages": 2, "count": 2, "data": [{
            "SECURITY_CODE": "111012" if page == 1 else "002242", "SECURITY_NAME_ABBR": "福新转债" if page == 1 else "九阳股份",
            "TRADE_DATE": "2026-11-11 00:00:00", "EXPLANATION": "连续30个交易日内收盘价格涨幅偏离值累计达到200%",
        }]}}
    monkeypatch.setattr(regulatory_alerts, "fetch_json", fetch)
    rows = regulatory_alerts.fetch_disclosures("20261113", time.monotonic() + 10)
    assert calls == [1, 2]
    assert len(rows) == 2
    assert rows[0]["code"] == "111012"


def test_truncated_disclosures_are_rejected(monkeypatch):
    monkeypatch.setattr(regulatory_alerts, "fetch_json", lambda *args: {"success": True, "result": {"pages": 1, "count": 1000, "data": []}})
    with pytest.raises(ValueError, match="完整"):
        regulatory_alerts.fetch_disclosures("20261113", time.monotonic() + 10)


def test_unadjusted_stock_history_is_not_accepted_as_adjusted(monkeypatch):
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-13T15:01:00+08:00"))
    monkeypatch.setattr(regulatory_alerts, "fetch_json", lambda *args: {"code": 0, "data": {"sh600519": {"day": [["2026-11-12", "100", "101", "102", "99", "12"]]}}})
    with pytest.raises(ValueError, match="复权"):
        regulatory_alerts.fetch_history("sh600519", "20261113", True, time.monotonic() + 10)


def test_cache_is_scoped_to_date_and_payload_roundtrips(tmp_path):
    config = AppConfig(project_root=tmp_path, data_dir=tmp_path / "data", screen=ScreenConfig())
    regulatory_alerts.ensure_cache(config)
    regulatory_alerts.write_cache(config, "history:sh600519:20261113", {"prices": {"20261112": 101.0}})
    assert regulatory_alerts.read_cache(config, "history:sh600519:20261113")["prices"]["20261112"] == 101.0
    assert regulatory_alerts.read_cache(config, "history:sh600519:20261112") is None


def test_all_sources_unavailable_are_not_reported_as_zero_movements(tmp_path, monkeypatch):
    config = AppConfig(project_root=tmp_path, data_dir=tmp_path / "data", screen=ScreenConfig())
    monkeypatch.setattr(regulatory_alerts, "fetch_disclosures", lambda *args: (_ for _ in ()).throw(RuntimeError("closed")))
    monkeypatch.setattr(regulatory_alerts, "load_trading_calendar", lambda *args, **kwargs: {"dates": []})
    report = regulatory_alerts.load_regulatory_alerts(config, "20261113", [], time_budget=1)
    assert report["data_status"] == "unavailable"
    assert not report["disclosures_complete"]
    assert report["notices"]


def test_quote_must_be_from_confirmed_closing_stage():
    quote = {"price": 100, "updated_at": "2026-11-13T09:31:00+08:00"}
    now = datetime.fromisoformat("2026-11-13T15:01:00+08:00")
    with pytest.raises(ValueError, match="收盘"):
        regulatory_alerts.validate_quote(quote, "20261113", now)
    quote["updated_at"] = "2026-11-13T14:59:59+08:00"
    with pytest.raises(ValueError, match="收盘"):
        regulatory_alerts.validate_quote(quote, "20261113", now)
    quote["updated_at"] = "2026-11-13T15:00:00+08:00"
    regulatory_alerts.validate_quote(quote, "20261113", now)


def test_disclosed_stock_keeps_verified_close_when_history_cannot_be_evaluated(tmp_path, monkeypatch):
    config = AppConfig(data_dir=tmp_path, database_url=None)
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-13T15:01:00+08:00"))
    monkeypatch.setattr(regulatory_alerts, "fetch_disclosures", lambda *args: [{"code": "002242", "name": "九阳股份", "trade_date": "20261113", "kind": "ordinary", "asset_type": "stock", "reason": "3日异动"}])
    monkeypatch.setattr(regulatory_alerts, "load_trading_calendar", lambda *args, **kw: {"dates": ["2026-11-12", "2026-11-13"]})
    monkeypatch.setattr(regulatory_alerts, "fetch_tencent_quotes", lambda *args, **kw: [{"code": "002242", "name": "九阳股份", "price": 26.75, "pct_change": 0.38, "previous_close": 26.65, "updated_at": "2026-11-13T15:00:00+08:00"}])
    monkeypatch.setattr(regulatory_alerts, "cached_history", lambda *args: (_ for _ in ()).throw(ValueError("Missing history")))
    result = regulatory_alerts.load_regulatory_alerts(config, "20261113", time_budget=1)
    row = result["items"][0]
    assert row["data_status"] == "insufficient" and row["signals"] == []
    assert row["price"] == 26.75 and row["updated_at"] == "2026-11-13T15:00:00+08:00"


def test_history_end_is_exclusive_and_today_is_not_cached_as_final_price(monkeypatch):
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-13T15:01:00+08:00"))
    fields = [""] * 46
    for i, value in {1: "测试股票", 2: "600519", 3: "100", 4: "99", 30: "20261113150000"}.items(): fields[i] = value
    def fetch(url, params, deadline):
        assert ",2026-11-14," in params["param"]
        return {"code": 0, "data": {"sh600519": {"qfqday": [["2026-11-12", "99", "99"], ["2026-11-13", "99", "100"]], "qt": {"sh600519": fields}}}}
    monkeypatch.setattr(regulatory_alerts, "fetch_json", fetch)
    result = regulatory_alerts.fetch_history("sh600519", "20261113", True, time.monotonic() + 10)
    assert result["adjustment_verified"]
    assert result["prices"] == {"20261112": 99.0}
    fields[4] = "98"
    with pytest.raises(ValueError, match="除权"):
        regulatory_alerts.fetch_history("sh600519", "20261113", True, time.monotonic() + 10)


def test_fetch_history_accepts_qfq_without_today_bar_when_prior_matches_previous_close(monkeypatch):
    """Verify 15:01 closing check succeeds before Tencent appends today's bar to qfqday."""
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-24T15:01:00+08:00"))
    fields = [""] * 46
    for i, value in {1: "北纬科技", 2: "002148", 3: "11.41", 4: "11.07", 30: "20261124150003"}.items():
        fields[i] = value
    monkeypatch.setattr(
        regulatory_alerts,
        "fetch_json",
        lambda *args: {
            "code": 0,
            "data": {
                "sz002148": {
                    "qfqday": [["2026-11-20", "8.86", "10.06", "10.23", "8.86", "2343024"], ["2026-11-23", "10.30", "11.07", "11.07", "10.11", "1826537"]],
                    "qt": {"sz002148": fields},
                }
            },
        },
    )
    result = regulatory_alerts.fetch_history("sz002148", "20261124", True, time.monotonic() + 10)
    assert result["adjustment_verified"] is True
    assert result["prices"] == {"20261120": 10.06, "20261123": 11.07}
    fields[4] = "10.50"
    with pytest.raises(ValueError, match="除权"):
        regulatory_alerts.fetch_history("sz002148", "20261124", True, time.monotonic() + 10)


def test_load_regulatory_alerts_broadcasts_beiwei_002148_severe_10_on_20261124_and_isolates_lagging_index(tmp_path, monkeypatch):
    """Reproduce 2026-11-24 15:01 closing broadcast for 002148 北纬科技 without today's qfqday bar and with lagging bj899050."""
    from app.services.regulatory_card import build_regulatory_card

    config = AppConfig(project_root=tmp_path, data_dir=tmp_path / "data", screen=ScreenConfig(), database_url=None)
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-24T15:01:05+08:00"))
    stock_rows = [
        ["2026-09-24", "6.31", "6.27", "6.42", "6.27", "92705"], ["2026-09-28", "6.23", "6.15", "6.31", "6.06", "114100"],
        ["2026-09-29", "6.12", "6.26", "6.30", "6.11", "72572"], ["2026-09-30", "6.29", "6.18", "6.32", "6.13", "71082"],
        ["2026-10-08", "6.21", "6.11", "6.28", "6.08", "79723"], ["2026-10-09", "6.11", "6.29", "6.29", "5.95", "115593"],
        ["2026-10-12", "6.26", "6.23", "6.32", "6.16", "81104"], ["2026-10-13", "6.20", "6.37", "6.39", "6.08", "108247"],
        ["2026-10-14", "6.36", "6.36", "6.46", "6.30", "117098"], ["2026-10-15", "6.22", "6.36", "6.45", "6.21", "142979"],
        ["2026-10-16", "6.40", "6.28", "6.47", "6.24", "169541"], ["2026-10-19", "6.21", "6.21", "6.31", "6.06", "117425"],
        ["2026-10-20", "6.19", "6.24", "6.27", "6.15", "79571"], ["2026-10-21", "6.24", "6.27", "6.36", "6.24", "94224"],
        ["2026-10-22", "6.29", "5.90", "6.29", "5.90", "229178"], ["2026-10-23", "5.79", "5.99", "6.00", "5.52", "203956"],
        ["2026-10-26", "5.91", "6.14", "6.21", "5.90", "153585"], ["2026-10-27", "6.15", "5.93", "6.20", "5.93", "108435"],
        ["2026-10-28", "6.02", "6.08", "6.10", "5.93", "98087"], ["2026-10-29", "6.04", "5.89", "6.08", "5.89", "93076"],
        ["2026-10-30", "5.87", "5.53", "5.88", "5.53", "137403"], ["2026-11-02", "5.56", "5.79", "5.80", "5.39", "158835"],
        ["2026-11-03", "5.74", "5.78", "5.97", "5.70", "118006"], ["2026-11-04", "5.80", "5.88", "5.90", "5.70", "108533"],
        ["2026-11-05", "5.88", "6.02", "6.06", "5.86", "116763"], ["2026-11-06", "5.88", "5.88", "6.06", "5.85", "96633"],
        ["2026-11-09", "5.95", "5.82", "6.00", "5.80", "71348"], ["2026-11-10", "5.88", "5.97", "5.98", "5.85", "94984"],
        ["2026-11-11", "5.97", "6.57", "6.57", "5.92", "279876"], ["2026-11-12", "7.23", "7.23", "7.23", "6.70", "1353441"],
        ["2026-11-13", "7.74", "7.95", "7.95", "7.74", "525159"], ["2026-11-16", "8.75", "8.75", "8.75", "7.95", "1920713"],
        ["2026-11-17", "8.58", "8.11", "8.77", "7.88", "1928807"], ["2026-11-18", "8.60", "8.92", "8.92", "8.57", "1895131"],
        ["2026-11-19", "8.62", "9.30", "9.80", "8.51", "2231745"], ["2026-11-20", "8.86", "10.06", "10.23", "8.86", "2343024"],
        ["2026-11-23", "10.30", "11.07", "11.07", "10.11", "1826537"],
    ]
    index_rows = [
        ["2026-09-24", "2632.64", "2590.89"], ["2026-09-28", "2584.11", "2511.39"], ["2026-09-29", "2506.08", "2521.75"],
        ["2026-09-30", "2532.00", "2515.90"], ["2026-10-08", "2519.53", "2474.95"], ["2026-10-09", "2464.74", "2479.39"],
        ["2026-10-12", "2471.62", "2435.07"], ["2026-10-13", "2396.33", "2436.98"], ["2026-10-14", "2429.66", "2392.75"],
        ["2026-10-15", "2336.76", "2329.53"], ["2026-10-16", "2358.87", "2329.53"], ["2026-10-19", "2316.25", "2331.92"],
        ["2026-10-20", "2323.88", "2339.86"], ["2026-10-21", "2347.26", "2328.31"], ["2026-10-22", "2326.14", "2260.10"],
        ["2026-10-23", "2226.66", "2315.39"], ["2026-10-26", "2294.99", "2289.10"], ["2026-10-27", "2298.05", "2230.61"],
        ["2026-10-28", "2248.79", "2274.73"], ["2026-10-29", "2258.19", "2211.02"], ["2026-10-30", "2165.41", "2152.41"],
        ["2026-11-02", "2163.17", "2194.18"], ["2026-11-03", "2180.34", "2169.01"], ["2026-11-04", "2171.21", "2249.30"],
        ["2026-11-05", "2229.17", "2285.17"], ["2026-11-06", "2205.93", "2233.63"], ["2026-11-09", "2255.25", "2232.61"],
        ["2026-11-10", "2262.63", "2258.91"], ["2026-11-11", "2251.63", "2285.03"], ["2026-11-12", "2282.14", "2248.08"],
        ["2026-11-13", "2253.49", "2200.53"], ["2026-11-16", "2185.84", "2147.26"], ["2026-11-17", "2130.46", "2127.97"],
        ["2026-11-18", "2135.32", "2120.94"], ["2026-11-19", "2109.75", "2089.84"], ["2026-11-20", "2051.86", "2013.80"],
        ["2026-11-23", "1990.07", "2060.86"],
    ]
    calendar_dates = [row[0] for row in stock_rows] + ["2026-11-24"]
    monkeypatch.setattr(
        regulatory_alerts,
        "fetch_disclosures",
        lambda *args: [
            {"code": "002148", "name": "北纬科技", "trade_date": "20261120", "kind": "ordinary", "direction": "up", "asset_type": "stock", "reason": "连续三个交易日内，涨幅偏离值累计达到20%的证券"},
            {"code": "920007", "name": "酉立智能", "trade_date": "20261120", "kind": "ordinary", "direction": "up", "asset_type": "stock", "reason": "连续三个交易日内，涨幅偏离值累计达到40%的证券"},
        ],
    )
    monkeypatch.setattr(regulatory_alerts, "load_trading_calendar", lambda *args, **kw: {"dates": calendar_dates})

    def fake_quotes(symbols, timeout=3.5):
        out = []
        for sym in symbols:
            if sym == "sz002148":
                out.append({"code": "002148", "name": "北纬科技", "price": 11.41, "pct_change": 3.07, "previous_close": 11.07, "volume": 2297972.0, "updated_at": "2026-11-24T15:00:03+08:00"})
            elif sym == "bj899050":
                out.append({"code": "899050", "name": "北证50", "price": 850.0, "previous_close": 840.0, "updated_at": "2026-11-24T14:59:59+08:00"})
            elif sym == "sz399107":
                out.append({"code": "399107", "name": "深证A指", "price": 2056.25, "previous_close": 2060.86, "updated_at": "2026-11-24T15:00:03+08:00"})
        return out

    monkeypatch.setattr(regulatory_alerts, "fetch_tencent_quotes", fake_quotes)
    qt_fields = [""] * 46
    for i, value in {1: "北纬科技", 2: "002148", 3: "11.41", 4: "11.07", 30: "20261124150003"}.items():
        qt_fields[i] = value

    def fake_fetch_json(url, params, deadline):
        param = params["param"]
        if param.startswith("sz002148,"):
            return {"code": 0, "data": {"sz002148": {"qfqday": stock_rows, "qt": {"sz002148": qt_fields}}}}
        if param.startswith("sz399107,"):
            return {"code": 0, "data": {"sz399107": {"day": index_rows}}}
        return {"code": 0, "data": {}}

    monkeypatch.setattr(regulatory_alerts, "fetch_json", fake_fetch_json)
    report = regulatory_alerts.load_regulatory_alerts(config, "20261124", time_budget=10)
    beiwei = next(item for item in report["items"] if item["code"] == "002148")
    assert beiwei["data_status"] in {"complete", "partial"}
    severe = next(signal for signal in beiwei["signals"] if signal["rule"] == "severe_10")
    assert severe["status"] == "triggered"
    assert severe["deviation"] == pytest.approx(100.09386, abs=1e-3)
    card_text = str(build_regulatory_card(report, "https://stock.example.com"))
    assert "北纬科技" in card_text and "今日已触发严重异动" in card_text and "10日严重异动" in card_text


def test_historical_adjustment_does_not_use_forward_prices_with_future_dividends(monkeypatch):
    monkeypatch.setattr(regulatory_alerts, "fetch_json", lambda *args: {"code": 0, "data": {"sh600519": {"qfqday": [["2026-08-10", "100", "101"]]}}})
    with pytest.raises(ValueError, match="目标日复权"):
        regulatory_alerts.fetch_history("sh600519", "20260810", True, time.monotonic() + 10)


def test_missing_disclosures_cannot_become_complete_stock_predictions(tmp_path, monkeypatch):
    config = AppConfig(project_root=tmp_path, data_dir=tmp_path / "data", screen=ScreenConfig())
    monkeypatch.setattr(regulatory_alerts, "current_shanghai_time", lambda: datetime.fromisoformat("2026-11-13T15:01:00+08:00"))
    monkeypatch.setattr(regulatory_alerts, "fetch_disclosures", lambda *args: (_ for _ in ()).throw(ValueError("incomplete")))
    monkeypatch.setattr(regulatory_alerts, "load_trading_calendar", lambda *args, **kwargs: {"dates": ["2026-11-13"]})
    monkeypatch.setattr(regulatory_alerts, "fetch_tencent_quotes", lambda *args, **kwargs: [])
    monkeypatch.setattr(regulatory_alerts, "cached_history", lambda *args: (_ for _ in ()).throw(AssertionError("do not compute without reset evidence")))
    result = regulatory_alerts.load_regulatory_alerts(config, "20261113", [{"code": "002242", "name": "九阳股份"}])
    assert not result["disclosures_complete"]
    assert result["items"][0]["data_status"] == "insufficient"
    assert "披露" in result["items"][0]["message"]
    assert result["items"][0]["signals"] == []
