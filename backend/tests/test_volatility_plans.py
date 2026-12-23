import importlib
from pathlib import Path


def test_price_plan_uses_signal_volatility_and_is_bounded(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('search_volatility_plans')
    sample = {'features': {'atr14_pct': 6}}
    strategy = module.volatility_strategy(sample, .5, 5)
    assert strategy.stop_loss_pct == .03
    assert strategy.take_profit_pct == .06
    sample['features']['future_net_return_pct'] = -20
    assert module.volatility_strategy(sample, .5, 5) == strategy
    assert module.volatility_strategy({'features': {'atr14_pct': 100}}, 1, 5).stop_loss_pct == .08
    assert module.volatility_strategy({'features': {}}, 1, 5) is None
