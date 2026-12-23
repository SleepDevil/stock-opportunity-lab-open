import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def confirmed(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('confirmed_events', scripts / 'search_confirmed_events.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inputs():
    days = ['20260604', '20260605', '20260608', '20260609', '20260610', '20260611']
    sample = {'symbol': '600000', 'report_date': days[0], 'features': {'close': 10, 'high': 10.3},
              'raw': {'name_groups': ['东方']}}
    row = {'r1': 2, 'green': True, 'close_location': .8, '最低': 9.9, '收盘': 10.2, 'volume_ratio5': 1.5}
    indicators = {'600000': {days[0]: dict(row, 最低=9.8), days[1]: row}}
    markets = {days[1]: {'r1': .5, 'breadth': .65, 'median': .5}}
    return sample, days, indicators, markets


def test_confirmation_waits_for_next_session_and_anchors_limits_to_observed_close(confirmed):
    sample, days, indicators, markets = inputs()
    order = confirmed.confirmed_order(sample, 'retest_market', days, indicators, markets, {})
    assert order == {'entry_date': days[2], 'decision_date': days[1],
                     'entry_limit_price': 10.1, 'entry_max_open_price': 10.3}
    indicators['600000'][days[2]] = dict(indicators['600000'][days[1]], 收盘=999, 最低=0)
    assert confirmed.confirmed_order(sample, 'retest_market', days, indicators, markets, {}) == order


def test_peer_confirmation_includes_laggards_and_missing_members(confirmed):
    sample, days, indicators, markets = inputs()
    for code, change in [('b', 3), ('c', 4), ('d', -5)]:
        indicators[code] = {days[1]: {'r1': change}}
    groups = {'东方': {'600000', 'b', 'c', 'd'}}
    assert confirmed.confirmed_order(sample, 'retest_peers', days, indicators, markets, groups)
    groups['东方'].add('missing')
    assert confirmed.confirmed_order(sample, 'retest_peers', days, indicators, markets, groups) is None
    groups['东方'].remove('missing')
    indicators['b'][days[1]]['r1'] = -4
    assert confirmed.confirmed_order(sample, 'retest_peers', days, indicators, markets, groups) is None


@pytest.mark.parametrize('market', [None, {'r1': -1, 'breadth': .8, 'median': .5},
                                  {'r1': 1, 'breadth': .4, 'median': .5}])
def test_no_confirmation_without_same_day_market_support(confirmed, market):
    sample, days, indicators, markets = inputs()
    markets = {} if market is None else {days[1]: market}
    assert confirmed.confirmed_order(sample, 'reversal_market', days, indicators, markets, {}) is None


def test_confirmation_expires_and_cannot_wait_for_a_later_winner(confirmed):
    sample, days, indicators, markets = inputs()
    indicators['600000'][days[4]] = indicators['600000'].pop(days[1])
    markets[days[4]] = markets.pop(days[1])
    assert confirmed.confirmed_order(sample, 'reversal_market', days, indicators, markets, {}) is None


def test_breakout_and_higher_low_need_their_own_evidence(confirmed):
    sample, days, indicators, markets = inputs()
    row = indicators['600000'][days[1]]
    previous = indicators['600000'][days[0]]
    assert confirmed.confirmation_pattern(sample, row, previous, 'higher_low')
    assert not confirmed.confirmation_pattern(sample, row, previous, 'breakout')
    assert not confirmed.confirmation_pattern(sample, row, None, 'higher_low')
    assert not confirmed.confirmation_pattern(sample, dict(row, r1=10), previous, 'reversal')
