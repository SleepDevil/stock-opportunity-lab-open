import importlib
import importlib.util
import json


def report():
    return {
        "trade_date": "20261113", "phase": "closing", "data_status": "partial", "disclosures_complete": True,
        "candidate_count": 367, "evaluated_count": 322, "failed_count": 45,
        "items": [
            {"code": "002242", "name": "九阳股份", "price": 26.75, "pct_change": 0.3752345, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "partial",
             "signals": [{"rule": "severe_30", "direction": "up", "status": "warning", "deviation": 199.9441666, "threshold": 200, "trigger_price": 26.76, "required_today_pct": 0.412758, "space_today_pct": 0.03752345, "limit_price": 29.32}]},
            {"code": "002384", "name": "东山精密", "price": 84.37, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
             "signals": [{"rule": "ordinary", "direction": "up", "status": "warning", "deviation": 3.39695, "threshold": 20, "trigger_price": 98.27}]},
            {"code": "605169", "name": "洪通燃气", "price": 14.32, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
             "signals": [{"rule": "ordinary", "direction": "up", "status": "triggered", "deviation": 20.3317, "threshold": 20, "trigger_price": 14.29}]},
            {"code": "001309", "name": "德明利", "price": 200, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
             "signals": [{"rule": "severe_10", "direction": "up", "status": "triggered", "deviation": 101, "threshold": 100, "trigger_price": 199}]},
        ],
        "disclosures": [
            {"code": "605169", "name": "洪通燃气", "trade_date": "20261113", "kind": "ordinary", "asset_type": "stock", "reason": "3日涨幅偏离达到20%", "source_url": "https://data.eastmoney.com/stock/lhb/605169.html"},
            {"code": "002164", "name": "宁波东力", "trade_date": "20261113", "kind": "ordinary", "asset_type": "stock", "reason": "3日涨幅偏离达到20%", "source_url": "https://data.eastmoney.com/stock/lhb/002164.html"},
            {"code": "001309", "name": "德明利", "trade_date": "20261113", "kind": "severe", "asset_type": "stock", "reason": "10日涨幅偏离达到100%", "source_url": "https://data.eastmoney.com/stock/lhb/001309.html"},
            {"code": "111012", "name": "福新转债", "trade_date": "20261111", "kind": "severe", "asset_type": "convertible_bond", "reason": "30日涨幅偏离达到200%", "source_url": "https://data.eastmoney.com/stock/lhb/111012.html"},
        ],
    }


def build(value):
    assert importlib.util.find_spec("app.services.regulatory_card") is not None, "Missing independent regulatory card"
    module = importlib.import_module("app.services.regulatory_card")
    return module.build_regulatory_card(value, "https://stock.example.com")


def test_independent_card_includes_market_alerts_and_exact_price_gap_without_operational_noise():
    card = build(report())
    text = json.dumps(card, ensure_ascii=False)
    assert card["schema"] == "2.0"
    assert "异动预警" in card["header"]["title"]["content"]
    assert card["header"]["template"] == "red"
    assert "今日已触发" in text and "未触发 · 当日可触发" in text
    assert text.index("今日已触发") < text.index("未触发 · 当日可触发")
    assert "red-50" in text and "<font color='red'>" in text
    assert "九阳股份" in text and "德明利" in text
    assert "26.75" in text and "26.76" in text and "0.01" in text and "0.04%" in text
    assert "199.9442%" in text and "200%" in text
    assert text.count("**[德明利]") == 1
    for hidden in ["洪通燃气", "宁波东力", "普通价格异动", "东山精密", "福新转债", "未核验", "全池", "价格测算 322/367", "自选", "情景预警", "个百分点"]:
        assert hidden not in text


def test_warning_only_card_uses_orange_header_template():
    """Verify cards with only same-day reachable warnings keep the orange header."""
    value = report()
    value["items"] = [row for row in value["items"] if row["code"] != "001309"]
    value["disclosures"] = [row for row in value["disclosures"] if row["code"] != "001309"]
    card = build(value)
    assert card["header"]["template"] == "orange"
    assert "今日已触发" not in json.dumps(card, ensure_ascii=False)


def test_intraday_1430_card_uses_intraday_labels():
    """Verify 14:30 intraday broadcast cards label live status instead of closing."""
    value = {**report(), "phase": "intraday", "generated_at": "2026-11-13T14:30:05+08:00"}
    value["disclosures"] = []
    card = build(value)
    text = json.dumps(card, ensure_ascii=False)
    assert "14:30 盘中" in card["header"]["subtitle"]["content"]
    assert "盘中测算达线" in text and "现价" in text and "收盘测算达线" not in text


def test_daily_limit_reachable_severe_stocks_remain_even_far_from_current_price():
    value = report()
    for code, name, price, previous_close, target, limit, deviation in [
        ("600327", "大东方", 6.46, 7.18, 7.74, 7.90, 66.81336),
        ("002578", "闽发铝业", 5.44, 6.04, 6.29, 6.64, 72.684),
    ]:
        value["items"].append({"code": code, "name": name, "price": price,
            "pct_change": (price / previous_close - 1) * 100,
            "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
            "signals": [{"rule": "severe_10", "direction": "up", "status": "warning",
                "deviation": deviation, "threshold": 100, "trigger_price": target,
                "required_today_pct": (target / previous_close - 1) * 100,
                "space_today_pct": (target - price) / previous_close * 100, "limit_price": limit}]})
    text = json.dumps(build(value), ensure_ascii=False)
    assert "当日可触发严重 3 只" in text
    assert all(name in text for name in ["九阳股份", "大东方", "闽发铝业"])
    assert "1.28 元" in text and "0.85 元" in text
    assert "17.83%" in text and "14.07%" in text and "当日涨幅空间" in text
    assert "东山精密" not in text and "不超过1%" not in text
    value["items"][-1]["signals"][0]["trigger_price"] = 6.65
    assert "闽发铝业" not in json.dumps(build(value), ensure_ascii=False)


def test_near_ordinary_and_turnover_are_excluded_but_repeated_severe_event_is_kept():
    value = report()
    value["items"] += [
        {"code": "002187", "name": "广百股份", "price": 10, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
         "signals": [{"rule": "ordinary", "direction": "up", "status": "warning", "trigger_price": 10.01, "deviation": 19.9, "threshold": 20}]},
        {"code": "600000", "name": "换手测试", "price": 10, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
         "signals": [{"rule": "turnover", "status": "triggered", "ratio": 31, "threshold": 30}]},
        {"code": "300131", "name": "英唐智控", "price": 10, "updated_at": "2026-11-13T15:00:00+08:00", "data_status": "complete",
         "signals": [{"rule": "repeated", "status": "triggered", "count": 3, "threshold": 3, "direction": "up"}]},
    ]
    text = json.dumps(build(value), ensure_ascii=False)
    assert "广百股份" not in text and "换手测试" not in text
    assert "英唐智控" in text and "3次" in text


def test_stale_warning_and_incomplete_empty_report_do_not_create_current_alert_claims():
    value = report()
    value["items"][0]["updated_at"] = "2026-11-12T15:00:00+08:00"
    assert "九阳股份" not in json.dumps(build(value), ensure_ascii=False)
    unverified = {**report(), "candidate_count": 407, "evaluated_count": 0, "failed_count": 407, "items": [], "disclosures": []}
    unverified_text = json.dumps(build(unverified), ensure_ascii=False)
    assert "正在更新" in unverified_text and "暂无" not in unverified_text
    value.update(data_status="unavailable", disclosures_complete=False, items=[], disclosures=[])
    text = json.dumps(build(value), ensure_ascii=False)
    assert "暂无异动" not in text and "0 只" not in text
