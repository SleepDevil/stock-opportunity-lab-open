from __future__ import annotations

import copy
from fractions import Fraction
import pandas as pd
import pytest

from app.services.regulatory_rules import classify_disclosure, evaluate_stock, rule_policy, trigger_price


def inputs(code="002242"):
    dates = pd.bdate_range("2026-09-01", periods=40).strftime("%Y%m%d").tolist()
    prices = {day: 100.0 for day in dates}
    stock = {"code": code, "name": "测试股票", "prices": prices, "source": "tencent:qfq",
             "quote": {"price": 100.0, "previous_close": 100.0, "updated_at": f"{dates[-1][:4]}-{dates[-1][4:6]}-{dates[-1][6:]}T15:00:00+08:00"}}
    return stock, {"prices": prices.copy()}, dates


def signals(stock, benchmark, dates, disclosures=()):
    return evaluate_stock(stock, benchmark, dates, list(disclosures), dates[-1])


def test_interval_deviation_compounds_and_subtracts_matching_index():
    stock, index, dates = inputs()
    for i, day in enumerate(dates[-10:], 1):
        stock["prices"][day] = 100 * 1.08 ** i
        index["prices"][day] = 100 * 1.01 ** i
    stock["quote"].update(price=stock["prices"][dates[-1]], previous_close=stock["prices"][dates[-2]])
    result = signals(stock, index, dates)
    metric = next(row for row in result["signals"] if row["rule"] == "severe_10" and row["direction"] == "up")
    assert metric["deviation"] == pytest.approx((1.08 ** 10 - 1.01 ** 10) * 100)
    assert metric["status"] == "triggered"


@pytest.mark.parametrize("code,index,ordinary,repeats,up10,down10,up30,down30", [
    ("600327", "sh000002", 20, 4, 100, -50, 200, -70),
    ("002242", "sz399107", 20, 4, 100, -50, 200, -70),
    ("300131", "sz399102", 30, 3, 100, -50, 200, -70),
    ("688432", "sh000688", 30, 3, 100, -50, 200, -70),
    ("920002", "bj899050", 40, 3, 150, -60, 300, -75),
])
def test_current_exchange_policies(code, index, ordinary, repeats, up10, down10, up30, down30):
    p = rule_policy(code, "*ST测试", "20261113")
    assert (p["index"], p["ordinary"], p["repeats"], p["up10"], p["down10"], p["up30"], p["down30"]) == (index, ordinary, repeats, up10, down10, up30, down30)


def test_missing_calendar_day_never_produces_complete_price_prediction():
    stock, index, dates = inputs()
    del stock["prices"][dates[-8]]
    result = signals(stock, index, dates)
    assert result["data_status"] == "insufficient"
    assert not result["signals"]


def test_severe_reset_discards_earlier_run_up():
    stock, index, dates = inputs()
    for day in dates[-10:]: stock["prices"][day] = 220.0
    stock["quote"].update(price=220.0, previous_close=220.0)
    result = signals(stock, index, dates, [{"code": stock["code"], "trade_date": dates[-3], "published_trade_date": dates[-3], "kind": "severe", "direction": "up"}])
    assert not any(row["rule"].startswith("severe_") and row["status"] == "triggered" for row in result["signals"])
    assert result["severe_reset_date"] == dates[-3]


def test_same_day_disclosures_are_one_event_and_ambiguous_direction_is_not_guessed():
    stock, index, dates = inputs("300131")
    events = [{"code": stock["code"], "trade_date": day, "kind": "ordinary", "direction": "up"} for day in dates[-8::3]]
    events += copy.deepcopy(events)
    events.append({"code": stock["code"], "trade_date": dates[-2], "kind": "ordinary", "direction": None})
    result = signals(stock, index, dates, events)
    metric = next(row for row in result["signals"] if row["rule"] == "repeated" and row["direction"] == "up")
    assert metric["count"] == 3
    assert metric["status"] == "triggered"


def test_threshold_prices_round_toward_trigger_and_respect_limit():
    assert trigger_price(100.001, 0, 100, "up") == 200.01
    assert trigger_price(100.001, 0, -50, "down") == 50.0
    assert trigger_price(3, Fraction(200, 3), 20, "up") == 5.6
    stock, index, dates = inputs()
    stock["prices"][dates[-1]] = 199
    stock["prices"][dates[-2]] = 185
    stock["quote"].update(price=199, previous_close=185)
    metric = next(row for row in signals(stock, index, dates)["signals"] if row["rule"] == "severe_10" and row["direction"] == "up")
    assert metric["trigger_price"] == 200.0
    assert metric["status"] == "warning"
    assert metric["required_today_pct"] == pytest.approx((200 / 185 - 1) * 100)


def test_zero_volume_history_is_not_treated_as_verified_continuous_trading():
    stock, index, dates = inputs()
    stock["volumes"] = {day: 100 for day in dates}
    stock["volumes"][dates[-8]] = 0
    result = signals(stock, index, dates)
    assert result["data_status"] == "insufficient"
    assert not result["signals"]


def test_turnover_rule_requires_all_eight_real_turnover_values():
    stock, index, dates = inputs()
    stock["turnover"] = dict(zip(dates[-8:], [0.1] * 5 + [8] * 3))
    assert any(row["rule"] == "turnover" for row in signals(stock, index, dates)["signals"])
    stock["turnover"][dates[-4]] = None
    assert not any(row["rule"] == "turnover" for row in signals(stock, index, dates)["signals"])


@pytest.mark.parametrize("problem", ["nan", "index", "unlimited", "old_rules", "resume_unknown"])
def test_unverifiable_inputs_do_not_generate_price_alerts(problem):
    stock, index, dates = inputs()
    if problem == "nan": stock["prices"][dates[-1]] = float("inf")
    if problem == "index": index["prices"] = {}
    if problem == "unlimited": stock["name"] = "C新股"
    if problem == "resume_unknown": stock["resume_unverified"] = True
    result = evaluate_stock(stock, index, dates, [], "20260630" if problem == "old_rules" else dates[-1])
    assert not result["signals"]
    assert result["data_status"] in {"excluded", "insufficient", "unsupported"}


def test_convertible_disclosure_keeps_actual_reason_without_a_stock_policy():
    result = classify_disclosure({"SECURITY_CODE": "111012", "SECURITY_NAME_ABBR": "福新转债", "TRADE_DATE": "2026-11-11 00:00:00", "EXPLANATION": "连续30个交易日内收盘价格涨幅偏离值累计达到200%的可转债"})
    assert result["asset_type"] == "convertible_bond"
    assert result["kind"] == "severe"
    assert result["direction"] == "up"
    assert result["trade_date"] == "20261111"
    assert rule_policy("111012", "福新转债", "20261113") is None


def test_reachable_window_is_selected_before_larger_but_unreachable_deviation():
    stock, index, d = inputs()
    stock["prices"].update({d[-4]: 85.0, d[-3]: 90.0, d[-2]: 91.03, d[-1]: 100.0})
    index["prices"].update({d[-4]: 100 / (1 + ((100 / 85 - 1) * 100 - 19.849) / 100),
        d[-3]: 100 / (1 + ((100 / 90 - 1) * 100 - 19.85) / 100), d[-2]: 108.0, d[-1]: 100.0})
    stock["quote"].update(price=100, previous_close=91.03)
    metric = next(s for s in signals(stock, index, d)["signals"] if s["rule"] == "ordinary" and s["direction"] == "up")
    assert metric["window"] == 3
    assert metric["trigger_price"] == 100.13
    assert metric["status"] == "warning"


@pytest.mark.parametrize("reason,direction", [
    ("连续三个交易日内收盘价格涨跌幅偏离值累计达到+20%", "up"),
    ("连续三个交易日内收盘价格涨跌幅偏离值累计达到-20%", "down"),
    ("连续三个交易日内收盘价格涨跌幅偏离值累计达到±20%", None),
    ("连续三个交易日内收盘价格涨幅偏离值累计达到-20%", None),
    ("连续三个交易日内收盘价格涨幅偏离值累计达到+20%（-20%）", None),
    ("连续三个交易日内收盘价格涨幅偏离值累计达到±20%", None),
])
def test_direction_does_not_misread_ambiguous_or_conflicting_reason(reason, direction):
    row = classify_disclosure({"SECURITY_CODE": "002242", "TRADE_DATE": "2026-11-13", "EXPLANATION": reason})
    assert row["direction"] == direction


def test_unknown_severe_publication_does_not_invent_a_reset_date():
    stock, index, dates = inputs()
    result = signals(stock, index, dates, [{"code": stock["code"], "trade_date": dates[-8], "kind": "severe", "direction": "up"}])
    assert result["data_status"] == "insufficient"
    assert result["severe_reset_date"] is None
    assert "公布" in result["message"]
    assert not result["signals"]


def test_turnover_event_resets_both_ordinary_price_and_turnover_windows():
    stock, index, dates = inputs()
    stock["turnover"] = dict(zip(dates[-8:], [0.1] * 5 + [8] * 3))
    result = signals(stock, index, dates, [{"code": stock["code"], "trade_date": dates[-3], "published_trade_date": dates[-2], "kind": "turnover", "direction": None}])
    assert result["ordinary_reset_date"] == dates[-2]
    assert not any(s["rule"] == "turnover" for s in result["signals"])


def test_ordinary_reachable_price_does_not_make_a_severe_warning():
    stock, index, dates = inputs("002384")
    stock["prices"] = {day: 82.0 for day in dates}
    stock["prices"][dates[-2]] = 93.69
    stock["prices"][dates[-1]] = 84.37
    stock["quote"].update(price=84.37, previous_close=93.69)
    result = signals(stock, index, dates)
    assert any(s["rule"] == "ordinary" and s["status"] == "warning" for s in result["signals"])
    assert not any(s["rule"].startswith("severe_") and s["status"] == "warning" for s in result["signals"])


@pytest.mark.parametrize("price,previous_close,direction,expected", [
    (185, 181.82, "up", True), (185, 181.81, "up", False),
    (55, 55.55, "down", True), (55, 55.57, "down", False),
])
def test_severe_warning_uses_daily_price_limit_including_boundary(price, previous_close, direction, expected):
    stock, index, dates = inputs()
    stock["prices"][dates[-2]] = previous_close
    stock["prices"][dates[-1]] = price
    stock["quote"].update(price=price, previous_close=stock["prices"][dates[-2]])
    result = signals(stock, index, dates)
    assert any(s["rule"] == "severe_10" and s["direction"] == direction and s["status"] == "warning" for s in result["signals"]) == expected
