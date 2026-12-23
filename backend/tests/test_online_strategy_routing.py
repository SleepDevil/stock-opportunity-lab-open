import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def online(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('online_routing', scripts / 'replay_online_routing.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_learning_does_not_open_holdout_or_unassigned_august_signals(online):
    calendar = pd.bdate_range('2026-06-01', '2026-11-06').strftime('%Y%m%d').tolist()
    dates = ['20260610', '20260805', '20260814', '20260824', '20260901', '20260908']
    samples = [{'id': day, 'report_date': day, 'symbol': '600000'} for day in dates]
    kept = online.allowed_learning_samples(samples, calendar)
    assert [s['report_date'] for s in kept] == ['20260610', '20260805', '20260908']


def test_online_decisions_cannot_see_future_pnl_and_keep_purge(online):
    calendar = pd.bdate_range('2026-06-01', periods=70).strftime('%Y%m%d').tolist()
    session = dict(zip(calendar, range(len(calendar))))
    history = [{'symbol': str(i), 'report_date': calendar[i % 10], 'entry_date': calendar[i % 10 + 1],
                'status': 'closed', 'net_return_pct': 3 if i % 5 else -1,
                'exit_execution': {'date': calendar[i % 10 + 2]}, 'market_state': 'recovery'} for i in range(40)]
    future = {'symbol': 'future', 'report_date': calendar[40], 'entry_date': calendar[41],
              'status': 'closed', 'net_return_pct': -10,
              'exit_execution': {'date': calendar[42]}, 'market_state': 'recovery'}
    bank = {'expert': {'family': 'quality_sector_rebound', 'outcomes': [*history, future]}}
    states = {calendar[30]: 'recovery'}
    before = online.online_replay([calendar[30]], states, bank, session)
    assert before['decisions'][0]['expert'] == 'expert'
    assert before['decisions'][0]['fit_last_exit'] < calendar[30]
    future['net_return_pct'] = 1000
    assert online.online_replay([calendar[30]], states, bank, session) == before


def test_recent_window_keeps_unresolved_older_trades_and_abstains(online):
    calendar = pd.bdate_range('2026-06-01', periods=70).strftime('%Y%m%d').tolist()
    session = dict(zip(calendar, range(len(calendar))))
    rows = [{'symbol': str(i), 'report_date': calendar[15 + i % 8], 'entry_date': calendar[16 + i % 8],
             'status': 'closed', 'net_return_pct': 3 if i % 5 else -1,
             'exit_execution': {'date': calendar[17 + i % 8]}, 'market_state': 'recovery'} for i in range(40)]
    bank = {'expert': {'family': 'quality_sector_rebound', 'outcomes': rows}}
    assert online.adaptive.choose_expert(bank, 'recovery', calendar[35], session, recent_sessions=30)['expert']
    rows.append({'symbol': 'pending', 'report_date': calendar[0], 'entry_date': calendar[1], 'status': 'closed',
                 'net_return_pct': -20, 'exit_execution': {'date': calendar[50]}, 'market_state': 'recovery'})
    assert online.adaptive.choose_expert(bank, 'recovery', calendar[35], session, recent_sessions=30)['expert'] is None
    with pytest.raises(ValueError, match='purge'):
        online.adaptive.choose_expert(bank, 'recovery', calendar[35], session, recent_sessions=5)
