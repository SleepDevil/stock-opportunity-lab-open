import importlib
from pathlib import Path

import numpy as np


def test_new_inputs_are_explicit_and_never_forward_returns(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('search_decision_feedback')
    assert not {'D1_CLOSE_ADJCHRATE', 'net_return_pct', 'exit_date', 'symbol'} & set(module.EXTRA_FEATURES)
    samples = [{'symbol': str(i), 'report_date': '20260604', 'board': 'main',
                'features': {'close': 10, 'lhb_recent': i > 0, 'turnover': 5}} for i in range(3)]
    x = module.matrix(samples)
    assert x.shape == (3, len(module.meta.FEATURES) + len(module.EXTRA_FEATURES))
    assert module.select(samples, np.array([.95, .9, .8]), .5, 'all', 1, 'leaderboard') == [1]


def test_target_fills_are_not_all_profitable_exits(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('search_decision_feedback')
    rows = [{'symbol': str(i), 'report_date': '20260604', 'entry_date': '20260605', 'status': 'closed',
             'net_return_pct': 1, 'exit_execution': {'date': '20260608', 'reason_code': reason}}
            for i, reason in enumerate(['take_profit', 'time_exit', 'take_profit_gap'])]
    result = module.metrics(rows)
    assert result['win_count'] == 3
    assert result['target_fill_count'] == 2
