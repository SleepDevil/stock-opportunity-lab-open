import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def backfill(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('historic_scan_backfill',scripts/'backfill_historical_scans.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prices():
    return pd.DataFrame({'date':pd.bdate_range('2026-06-01',periods=7).strftime('%Y-%m-%d'),
                         'open':10.,'close':10.,'high':10.1,'low':9.9,'volume':100000.,
                         'amount':1000000.,'outstanding_share':10000000.})


def reference():
    return {'代码':'600000','名称':'六月原名','最新价':10,'总市值':200000000.}


def test_sina_share_amount_field_is_converted_and_future_share_change_is_not_used(backfill):
    shares=backfill.circulating_share_frame([
        {'date':'2026-06-01','amount':1000}, {'date':'2026-06-09','amount':2000}])
    quote=pd.DataFrame({'date':pd.to_datetime(['2026-06-08'])})
    joined=pd.merge_asof(quote,shares,on='date',direction='backward')
    assert joined.iloc[0]['outstanding_share']==10000000
    with pytest.raises(ValueError,match='date and amount'):
        backfill.circulating_share_frame([{'date':'2026-06-01','outstanding_share':1000}])
    with pytest.raises(ValueError,match='nonnegative'):
        backfill.circulating_share_frame([{'date':'2026-06-01','amount':-1}])


def test_historical_amount_turnover_and_circulating_cap_keep_actual_units(backfill):
    rows=backfill.historical_rows('600000',reference(),prices(),{'20260608'},[],{})
    day,row=rows[0]
    assert day=='20260608'
    assert row['成交量']==1000
    assert row['成交额']==1000000
    assert row['换手率']==1
    assert row['流通市值']==100000000
    assert row['总市值']==200000000


def test_future_names_quotes_and_share_versions_cannot_change_an_old_scan(backfill):
    f=prices()
    archives={'20260930':{'600000':{'名称':'*ST未来名','分类公告日期':'20260930'}}}
    before=backfill.historical_rows('600000',reference(),f,{'20260608'},[],{})[0][1]
    f.loc[6,['close','amount','outstanding_share']]=[1000,999999999,1]
    after=backfill.historical_rows('600000',reference(),f,{'20260608'},[],archives)[0][1]
    for key in ['名称','最新价','成交额','换手率','量比','流通市值']:
        assert after[key]==before[key]


def test_known_share_distribution_corrects_cap_and_volume_without_false_crash(backfill):
    f=prices()
    f.loc[5:,['open','close','high','low']] /= 2
    f.loc[5:,['volume','outstanding_share']] *= 2
    action={'symbol':'600000','declared_on':'20260601','record_date':'20260605','ex_date':'20260608',
            'report_period':'20251231','cash_per_original_share':0,'bonus_per_original_share':0,
            'capitalization_per_original_share':1,'total_new_shares_per_original_share':1,'timeline_verified':True}
    row=backfill.historical_rows('600000',reference(),f,{'20260608'},[action],{})[0][1]
    assert row['涨跌幅']==pytest.approx(0)
    assert row['量比']==pytest.approx(1)
    assert row['总市值']==200000000
    assert row['流通市值']==100000000
