import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def adaptive(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('adaptive_search', scripts / 'search_adaptive_strategy.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_market_state_selects_recovery_trend_or_cash_from_current_information(adaptive):
    f = {'index_r1': 1, 'index_r3': -2, 'index_r5': -3, 'index_r20': -5,
         'index_above_ma20': False, 'market_breadth': .7, 'market_breadth_ma5': .6}
    assert adaptive.market_state(f) == 'recovery'
    assert adaptive.market_state(dict(f, index_r1=-2, market_breadth=.1)) == 'panic'
    assert adaptive.market_state(dict(f, index_r5=2, index_above_ma20=True)) == 'trend'
    assert adaptive.market_state(dict(f, index_r1=-1, market_breadth=.3)) == 'risk_off'
    assert adaptive.market_state({}) == 'risk_off'


def trade(symbol, report, entry, exit_, net):
    return {'symbol': symbol, 'report_date': report, 'entry_date': entry, 'status': 'closed',
            'net_return_pct': net, 'exit_execution': {'date': exit_}, 'market_state': 'recovery'}


def history():
    dates = pd.bdate_range('2026-06-01', periods=60).strftime('%Y%m%d').tolist()
    rows = [trade(str(i), dates[i % 10], dates[i % 10 + 1], dates[i % 10 + 2], 3 if i % 5 else -1)
            for i in range(40)]
    return dates, rows


def test_expert_choice_ignores_future_trade_results(adaptive):
    dates, rows = history()
    future = trade('future', dates[40], dates[41], dates[42], -100)
    bank = {'good': {'family': 'quality_sector_rebound', 'outcomes': [*rows, future]}}
    sessions = dict(zip(dates, range(len(dates))))
    before = adaptive.choose_expert(bank, 'recovery', dates[30], sessions)
    assert before['expert'] == 'good'
    assert before['fit_last_exit'] < dates[30]
    future['net_return_pct'] = 1000
    assert adaptive.choose_expert(bank, 'recovery', dates[30], sessions) == before
    assert adaptive.choose_expert(bank, 'panic', dates[30], sessions)['expert'] is None
    assert adaptive.choose_expert(bank, 'recovery', dates[30], sessions, min_win=90, min_payoff=1.5)['expert'] is None
    assert adaptive.choose_expert(bank, 'recovery', dates[30], sessions, min_win=80, min_payoff=1.5)['expert'] == 'good'


def test_old_unresolved_position_is_not_deleted_to_improve_the_expert(adaptive):
    dates, rows = history()
    rows.append(trade('pending', dates[10], dates[11], dates[40], -20))
    bank = {'good': {'family': 'quality_sector_rebound', 'outcomes': rows}}
    sessions = dict(zip(dates, range(len(dates))))
    asof = adaptive.history_as_of(rows, dates[30], sessions)
    assert asof[-1]['status'] == 'open' and asof[-1]['net_return_pct'] is None
    assert adaptive.choose_expert(bank, 'recovery', dates[30], sessions)['expert'] is None


def test_merging_quality_candidates_preserves_other_strategy_signals(adaptive):
    original = {'id': 'day:code', 'report_date': 'day', 'symbol': 'code',
                'features': {'events': {'quiet_pullback': 2}}, 'raw': {'name_groups': ['东方']}}
    addition = {**original, 'features': {'events': {'quality_sector_rebound': 3}, 'financial_quality': True},
                'raw': {'industry': '材料'}}
    merged = adaptive.merge_samples([original], [addition])[0]
    assert merged['features']['events'] == {'quiet_pullback': 2, 'quality_sector_rebound': 3}
    assert merged['raw'] == {'name_groups': ['东方'], 'industry': '材料'}
    assert original['features']['events'] == {'quiet_pullback': 2}


def test_fixed_route_does_not_pick_the_strategy_with_the_best_same_day_outcome(adaptive):
    dates, _ = history()
    policies = {'mode': 'defensive', 'entry': 'discount_1pct', 'risk': 0, 'daily_cap': 10}
    families = ['quality_sector_rebound', 'quiet_pullback', 'name_leader']
    bank = {}
    for i, family in enumerate(families):
        key = adaptive.expert_id(family, 'discount_1pct', 0)
        bank[key] = {'outcomes': [trade(str(i), dates[0], dates[1], dates[2], 100 if i == 2 else -1),
                                  trade(str(i), dates[3], dates[4], dates[5], 100 if i == 2 else 3)]}
    result = adaptive.evaluate_policy(policies, [dates[0], dates[3]],
                                      {dates[0]: 'recovery', dates[3]: 'trend'}, bank, bank, {})
    assert [r['symbol'] for r in result['trades']] == ['0', '1']
    assert [d['state'] for d in result['decisions']] == ['recovery', 'trend']
