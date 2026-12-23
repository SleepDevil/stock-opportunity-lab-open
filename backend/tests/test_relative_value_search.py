import importlib.util
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def relative(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('relative_value', scripts / 'search_relative_value.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prices():
    x = np.linspace(2, 2.4, 60)
    residual = .03 * np.sin(np.arange(60) * np.pi / 8)
    return np.exp(.5 + .9 * x + residual), np.exp(x)


def test_current_quote_changes_discount_but_not_prior_relation_fit(relative):
    stock, peers = prices()
    before = relative.relative_statistics(stock, peers, stock[-1], peers[-1])
    after = relative.relative_statistics(stock, peers, stock[-1] * .97, peers[-1] * 1.01)
    for key in ('relative_beta', 'relative_sigma_pct', 'relative_half_life'):
        assert before[key] == after[key]
    assert after['relative_z'] < before['relative_z']


def test_invalid_or_missing_past_prices_do_not_become_stable_relationships(relative):
    stock, peers = prices()
    assert relative.relative_statistics(stock[:59], peers[:59], 10, 10) is None
    assert relative.relative_statistics(stock, np.ones(60), 10, 10) is None
    stock[0] = np.nan
    assert relative.relative_statistics(stock, peers, 10, 10) is None
    stock[0] = -1
    assert relative.relative_statistics(stock, peers, 10, 10) is None


def test_discount_entry_needs_stability_mean_reversion_and_observable_rebound(relative):
    row = {'r5': -8, 'r1': 2, 'green': True, 'close_location': .8, 'volume_ratio5': 1}
    stats = {'relative_beta': 1, 'relative_sigma_pct': 2, 'relative_half_life': 5, 'relative_z': -3}
    assert relative.relative_event(row, stats)
    assert not relative.relative_event(dict(row, green=False), stats)
    assert not relative.relative_event(row, dict(stats, relative_half_life=100))
    assert not relative.relative_event(row, dict(stats, relative_z=-1))
    assert not relative.relative_event(row, dict(stats, relative_sigma_pct=.1))


def test_sigma_risk_replay_keeps_t_plus_one_and_stock_price_returns(relative):
    sample = {'id': '20260720:600000', 'report_date': '20260720', 'symbol': '600000', 'name': '示例',
              'board': 'main', 'features': {'close': 10, 'relative_sigma_pct': 2}, 'raw': {}}
    calendar = ['20260720', '20260721', '20260722']
    histories = {'600000': [{'date': '20260721', 'open': 10, 'close': 10.2, 'high': 10.9, 'low': 9.9, 'previous_close': 10, 'volume': 1000},
                           {'date': '20260722', 'open': 10.1, 'close': 10.3, 'high': 10.8, 'low': 10.1, 'previous_close': 10.2, 'volume': 1000}]}
    result = relative.replay([sample], 'sigma', '20260722', ([], histories, {}, calendar, {}))[0]
    assert result['exit_execution']['date'] == '20260722'
    assert result['signal_risk']['stop_loss_pct'] == .02
    assert result['signal_risk']['take_profit_pct'] == .04
    assert result['net_return_pct'] < 4
    assert result['net_return_pct'] > 3
