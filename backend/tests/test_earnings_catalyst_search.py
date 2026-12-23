import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def earnings(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('earnings_research', scripts / 'search_earnings_catalysts.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def report():
    return {'report_period': '20251231', 'available_after': '20260420', 'announced_on': '20260420',
            'PARENT_NETPROFIT': 100, 'MGJYXJJE': 1, 'YSTZ': 20, 'SJLTZ': 50}


def calendar():
    return {day: i for i, day in enumerate(pd.bdate_range('2026-04-01', '2026-10-31').strftime('%Y%m%d'))}


def test_announcement_day_and_late_restated_version_cannot_create_a_catalyst(earnings):
    r, sessions = report(), calendar()
    assert earnings.earnings_as_of([r], '20260420', sessions) is None
    assert earnings.earnings_as_of([r], '20260421', sessions)['earnings_age_sessions'] == 1
    assert earnings.earnings_as_of([dict(r, available_after='20260501')], '20260504', sessions) is None
    assert earnings.earnings_as_of([r], '20260610', sessions) is None


def test_newer_announced_report_with_missing_version_prevents_use_of_stale_growth(earnings):
    old = report()
    newer = dict(old, report_period='20260331', announced_on='20260422', available_after='20260901')
    sessions = calendar()
    assert earnings.earnings_as_of([old, newer], '20260422', sessions)
    assert earnings.earnings_as_of([old, newer], '20260423', sessions) is None


def test_earnings_need_revenue_profit_and_cash_and_ignore_future_reports(earnings):
    r, sessions = report(), calendar()
    baseline = earnings.earnings_as_of([r], '20260421', sessions)
    future = dict(r, report_period='20260630', announced_on='20260801', available_after='20260801')
    assert earnings.earnings_as_of([r, future], '20260421', sessions) == baseline
    for change in ({'PARENT_NETPROFIT': -1}, {'MGJYXJJE': -1}, {'YSTZ': 9}, {'SJLTZ': 29}):
        assert earnings.earnings_as_of([dict(r, **change)], '20260421', sessions) is None


def test_earnings_route_distinguishes_sector_drag_and_ignores_unknown_adjustment(earnings):
    row = {'above_ma20': False, 'above_ma60': True, 'r20': 2, 'r5': -6, 'r1': 1,
           'close_location': .8, 'volume_ratio5': .8, 'green': True, 'adjustment_known': True}
    financial = {'earnings_age_sessions': 3, 'latest_profit_growth': 50, 'latest_revenue_growth': 20}
    sector = {'sector_r5': -4, 'sector_declining_share': .8}
    signals = earnings.earnings_events(row, financial, sector)
    assert 'earnings_pullback' in signals and 'earnings_sector_rebound' in signals
    assert 'earnings_drift' not in signals
    assert 'earnings_sector_rebound' not in earnings.earnings_events(row, financial, dict(sector, sector_r5=1))
    assert earnings.earnings_events(dict(row, adjustment_known=False), financial, sector) == {}
    assert earnings.earnings_events(dict(row, above_ma20=True), financial, sector)['earnings_drift'] > 0


def test_candidate_pipeline_keeps_sentiment_and_public_membership_and_seals_holdout(earnings, monkeypatch):
    monkeypatch.setattr(earnings.research, 'WINDOWS', {
        'train': ('20260421', '20260430', '20260520'), 'validation': ('20260501', '20260510', '20260530')})
    codes = [f'6000{i:02}' for i in range(10)]
    day = '20260423'
    row = {'收盘': 10, '最高': 10.2, '成交量': 1000, 'above_ma20': True, 'above_ma60': True,
           'r20': 2, 'r5': -6, 'r1': 1, 'r3': 1, 'r60': 5, 'ma5': 10, 'ma20': 10, 'ma60': 9,
           'prior_high20': 11, 'rsi2': 30, 'atr14_pct': 2, 'observed_cash_yield_pct': 0,
           'close_location': .8, 'volume_ratio5': .8, 'green': True, 'adjustment_known': True}
    features = {'index_r1': 1, 'index_r3': 2, 'index_r5': 2, 'index_r20': 3, 'index_above_ma20': True,
                'market_breadth': .7, 'market_breadth_ma5': .7, 'previous_limit_count': 20,
                'previous_limit_coverage': 1, 'previous_limit_median': 2, 'previous_limit_breadth': .8,
                'failed_limit_share': .1, 'limit_down_count': 0}
    samples = [{'report_date': day, 'features': features}, {'report_date': '20260820', 'features': features}]
    indicators = {code: {day: dict(row), '20260820': dict(row)} for code in codes}
    indicators[codes[0]][day]['adjustment_known'] = False
    members = {code: {'名称': '原名称', '行业代码': 'C38', '分类公告日期': '20250418'} for code in codes}
    members[codes[1]]['名称'] = '*ST风险'
    records = {code: [report()] for code in codes}
    dataset = (samples, {}, indicators, list(calendar()), {})
    result = earnings.build_earnings_samples(dataset, records, {'20250418': members, '20261001': {}})
    assert {s['symbol'] for s in result} == set(codes[2:])
    assert all(s['report_date'] == day and s['name'] == '原名称' for s in result)
    assert all(earnings.adaptive.market_state(s['features']) == 'speculation' for s in result)
