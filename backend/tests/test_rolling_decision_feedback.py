import importlib
from pathlib import Path

import numpy as np
import pandas as pd


def test_future_failures_cannot_change_earlier_rolling_rankings(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('search_rolling_decision_feedback')
    calendar = pd.bdate_range('2025-05-01', periods=70).strftime('%Y%m%d').tolist()
    samples, outcomes, features = [], [], []
    for index, day in enumerate(calendar[:60]):
        for stock in range(20):
            samples.append({'report_date': day, 'symbol': str(stock)})
            outcomes.append({'status': 'closed', 'net_return_pct': 1 if (index + stock) % 3 else -1,
                             'exit_execution': {'date': calendar[index + 2]}})
            features.append([stock, index % 7])
    x = np.asarray(features, dtype=float)
    before, audit = module.rolling_scores(x, samples, outcomes, calendar)
    first = audit[0]
    altered = [dict(row, net_return_pct=-row['net_return_pct']) if sample['report_date'] >= first['predict_first'] else row
               for row, sample in zip(outcomes, samples)]
    after, _ = module.rolling_scores(x, samples, altered, calendar)
    indices = [i for i, sample in enumerate(samples) if first['predict_first'] <= sample['report_date'] <= first['predict_last']]
    np.testing.assert_allclose(before[indices], after[indices])
    assert first['fit_last_exit'] < first['predict_first']
