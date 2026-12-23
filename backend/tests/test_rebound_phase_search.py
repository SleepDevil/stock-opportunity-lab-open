import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def phases(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('rebound_phases', scripts / 'search_rebound_phases.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row():
    return {'r1': 2, 'r3': -4, 'r5': -8, 'r20': -10, 'rsi2': 8, 'atr14_pct': 3,
            'volume_ratio5': .8, 'above_ma60': True, '收盘': 9, 'ma20': 10,
            'green': True, 'close_location': .8}


def test_sector_recovery_requires_whole_sector_to_turn_positive(phases):
    sector = {'sector_r5': -6, 'sector_declining_share': .8, 'sector_r1': 1, 'sector_advancing_share': .7}
    good = {'financial_quality': True}
    signals = phases.rebound_signals(row(), good, sector)
    assert 'sector_recovery' in signals and 'low_vol_sector_rebound' in signals
    assert 'sector_recovery' not in phases.rebound_signals(row(), good, dict(sector, sector_advancing_share=.4))
    assert not phases.rebound_signals(row(), {'financial_quality': False}, sector)


def test_dip_and_dry_reversal_require_their_own_volatility_and_selling_conditions(phases):
    good = {'financial_quality': True}
    signals = phases.rebound_signals(row(), good, None)
    assert {'quality_rsi_dip', 'quality_dry_reversal', 'quality_low_vol_dip'} <= signals.keys()
    assert 'quality_rsi_dip' not in phases.rebound_signals(dict(row(), atr14_pct=6), good, None)
    assert 'quality_dry_reversal' not in phases.rebound_signals(dict(row(), volume_ratio5=2), good, None)
    assert 'quality_low_vol_dip' not in phases.rebound_signals(dict(row(), above_ma60=False), good, None)


def test_phase_dataset_excludes_a_future_financial_report(phases):
    codes = [f'6000{i:02}' for i in range(10)]
    universe = pd.DataFrame({'代码': codes, '名称': codes})
    bar = dict(row(), 成交量=1000, 最高=9.2, above_ma20=False)
    indicators = {code: {'20260604': bar} for code in codes}
    financial = {'report_period': '20251231', 'available_after': '20260420', 'PARENT_NETPROFIT': 100,
                 'WEIGHTAVG_ROE': 12, 'MGJYXJJE': 1, 'YSTZ': 10, 'SJLTZ': 10, 'PUBLISHNAME': '材料'}
    records = {code: [dict(financial)] for code in codes}
    dataset = ([{'report_date': '20260604', 'features': {'index_r1': 1}}], {}, indicators, [], {})
    before = phases.build_phase_samples(dataset, records, universe)
    assert len(before) == 10
    for reports in records.values():
        reports.append(dict(financial, report_period='20260630', available_after='20260820', SJLTZ=-100))
    assert phases.build_phase_samples(dataset, records, universe) == before
    records[codes[0]][0]['available_after'] = '20260605'
    assert codes[0] not in {s['symbol'] for s in phases.build_phase_samples(dataset, records, universe)}


def test_phase_sector_membership_is_selected_by_archive_publication_time(phases):
    codes = [f'6000{i:02}' for i in range(10)]
    universe = pd.DataFrame({'代码': codes, '名称': codes})
    indicators = {code: {'20260604': dict(row(), 成交量=1000, 最高=9.2, above_ma20=False)} for code in codes}
    financial = {'report_period': '20251231', 'available_after': '20260420', 'PARENT_NETPROFIT': 100,
                 'WEIGHTAVG_ROE': 12, 'MGJYXJJE': 1, 'YSTZ': 10, 'SJLTZ': 10, 'PUBLISHNAME': '现行行业'}
    records = {code: [financial] for code in codes}
    early = {code: {'行业代码': 'C38', '名称': code} for code in codes}
    future = {code: {'行业代码': 'J66', '名称': code} for code in codes}
    dataset = ([{'report_date': '20260604', 'features': {'index_r1': 1}}], {}, indicators, [], {})
    before = phases.build_phase_samples(dataset, records, universe, {'20260403': early})
    after = phases.build_phase_samples(dataset, records, universe, {'20260403': early, '20260930': future})
    assert before == after and len(after) == 10
    assert all(s['raw']['industry'] == 'C38' for s in after)
    assert phases.build_phase_samples(dataset, records, universe, {'20260930': future}) == []
