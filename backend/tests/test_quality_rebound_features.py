import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def quality(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('quality_features', scripts / 'quality_rebound_features.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def annual():
    return {'report_period': '20251231', 'available_after': '20260420', 'PARENT_NETPROFIT': 100,
            'WEIGHTAVG_ROE': 12, 'MGJYXJJE': 1, 'YSTZ': 10, 'SJLTZ': 15}


def test_new_financial_deterioration_applies_only_after_disclosure(quality):
    rows = [annual(), dict(annual(), report_period='20260630', available_after='20260818', SJLTZ=-50)]
    assert quality.quality_as_of(rows, '20260818')['financial_quality'] is True
    assert quality.quality_as_of(rows, '20260819')['financial_quality'] is False
    rows.append(dict(annual(), report_period='20260930', available_after='20261025', SJLTZ=100))
    assert quality.quality_as_of(rows, '20260819')['financial_quality'] is False
    assert quality.quality_as_of(rows, '20261026')['financial_quality'] is True
    assert quality.quality_as_of(rows, '20260420') is None


def test_financial_cash_and_profit_quality_are_both_required(quality):
    assert not quality.quality_as_of([dict(annual(), MGJYXJJE=-1)], '20260604')['financial_quality']
    assert not quality.quality_as_of([dict(annual(), PARENT_NETPROFIT=-1)], '20260604')['financial_quality']
    assert not quality.quality_as_of([dict(annual(), WEIGHTAVG_ROE=3)], '20260604')['financial_quality']


def test_an_announced_newer_report_with_unavailable_old_version_disables_quality(quality):
    newer = dict(annual(), report_period='20260331', announced_on='20260430',
                 available_after='20260901', SJLTZ=100)
    assert quality.quality_as_of([annual(), newer], '20260430')['financial_quality']
    assert quality.quality_as_of([annual(), newer], '20260604') is None
    assert quality.quality_as_of([annual(), newer], '20260902')['financial_quality']


def test_financial_parser_keeps_late_updates_and_rejects_unknown_publication_dates(quality, tmp_path):
    rows = [{'SECURITY_CODE': '600001', 'REPORTDATE': '2025-12-31', 'NOTICE_DATE': '2026-04-20',
             'UPDATE_DATE': '2026-09-01', 'EITIME': '2026-04-20 17:00:00'},
            {'SECURITY_CODE': '600002', 'REPORTDATE': '2025-12-31', 'NOTICE_DATE': None,
             'UPDATE_DATE': '2026-04-20', 'EITIME': '2026-04-20 17:00:00'}]
    pd.DataFrame(rows).to_csv(tmp_path / '20251231_vintage_members.csv', index=False)
    result = quality.financial_records(tmp_path)
    assert result['600001'][0]['available_after'] == '20260901'
    assert '600002' not in result


def test_sector_decline_uses_all_members_and_rejects_missing_coverage(quality):
    indicators = {str(i): {'20260604': {'r5': -10 if i < 7 else 1, '成交量': 100}} for i in range(10)}
    groups = {'材料': set(indicators)}
    sector = quality.sector_snapshot('20260604', indicators, groups)['材料']
    assert sector['sector_r5'] == -10
    assert sector['sector_declining_share'] == .7
    del indicators['0'], indicators['1']
    assert quality.sector_snapshot('20260604', indicators, groups) == {}


def test_rebound_needs_quality_sector_pressure_and_stock_stabilization(quality):
    row = {'r5': -8, 'r1': 2, '收盘': 9, 'ma20': 10, 'green': True, 'close_location': .8}
    sector = {'sector_r5': -6, 'sector_declining_share': .8}
    assert quality.quality_rebound_event(row, {'financial_quality': True}, sector)
    assert not quality.quality_rebound_event(row, {'financial_quality': False}, sector)
    assert not quality.quality_rebound_event(dict(row, r5=-13), {'financial_quality': True}, sector)
    assert not quality.quality_rebound_event(dict(row, green=False), {'financial_quality': True}, sector)
    assert not quality.quality_rebound_event(row, {'financial_quality': True}, dict(sector, sector_r5=2))


def test_quality_candidates_reuse_the_historical_universe_and_record_disclosure_dates(quality):
    codes = [f'6000{i:02}' for i in range(10)]
    universe = pd.DataFrame({'代码': codes, '名称': [f'测试{i}' for i in range(10)]})
    row = {'r5': -8, 'r1': 2, '收盘': 9, '最高': 9.1, 'ma20': 10, 'green': True,
           'close_location': .8, '成交量': 1000, 'above_ma20': False, 'above_ma60': True}
    indicators = {code: {'20260604': dict(row)} for code in codes}
    records = {code: [dict(annual(), PUBLISHNAME='材料')] for code in codes}
    dataset = ([{'report_date': '20260604', 'features': {'index_r1': 1}}], {}, indicators, [], {})
    candidates = quality.build_quality_samples(dataset, records, universe)
    assert {s['symbol'] for s in candidates} == set(codes)
    assert all(s['features']['financial_available_after'] < s['report_date'] for s in candidates)
    assert all(s['raw']['requires_filing_and_industry_vintage_audit'] for s in candidates)
    records[codes[0]][0]['available_after'] = '20260610'
    assert codes[0] not in {s['symbol'] for s in quality.build_quality_samples(dataset, records, universe)}
    for rows in records.values():
        rows[0]['PUBLISHNAME'] = '银行Ⅱ'
    assert quality.build_quality_samples(dataset, records, universe) == []
