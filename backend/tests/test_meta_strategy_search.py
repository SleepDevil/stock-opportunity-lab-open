import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def meta(monkeypatch):
    scripts=Path(__file__).resolve().parents[2]/'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec=importlib.util.spec_from_file_location('meta_research',scripts/'search_meta_strategy.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def data():
    calendar=pd.bdate_range('2026-06-01',periods=55).strftime('%Y%m%d').tolist()
    samples=[]
    outcomes=[]
    x=[]
    for day_index,day in enumerate(calendar[:45]):
        for stock in range(4):
            samples.append({'symbol':str(stock),'report_date':day})
            outcomes.append({'status':'closed','net_return_pct':1 if (day_index+stock)%3 else -1,
                             'exit_execution':{'date':calendar[day_index+2]}})
            x.append([stock,day_index%5])
    return calendar,samples,outcomes,np.asarray(x,dtype=float)


def test_forward_folds_purge_overlap_and_known_exit_dates(meta):
    calendar,samples,outcomes,x=data()
    folds=list(meta.forward_folds(samples,outcomes,calendar,min_train=10))
    assert len(folds)==3
    for train,test in folds:
        first=min(samples[i]['report_date'] for i in test)
        assert max(outcomes[i]['exit_execution']['date'] for i in train)<first
        assert all(calendar.index(samples[i]['report_date'])+8<calendar.index(first) for i in train)
        assert not set(train)&set(test)


def test_future_labels_cannot_change_earlier_forward_predictions(meta):
    calendar,samples,outcomes,x=data()
    before,audit=meta.forward_predictions('logistic',x,samples,outcomes,calendar,min_train=10)
    first=audit[0]
    changed=[dict(row,net_return_pct=-row['net_return_pct']) if sample['report_date']>=first['predict_first'] else row
             for sample,row in zip(samples,outcomes)]
    after,_=meta.forward_predictions('logistic',x,samples,changed,calendar,min_train=10)
    indices=[i for i,s in enumerate(samples) if first['predict_first']<=s['report_date']<=first['predict_last']]
    np.testing.assert_allclose(before[indices],after[indices])


def test_model_features_exclude_identifiers_and_future_outcomes(meta):
    assert not {'symbol','report_date','entry_date','net_return_pct','name','financial_period','financial_available_after'}&set(meta.FEATURES)
    sample={'symbol':'600000','name':'东方测试','report_date':'20260604','board':'main',
            'features':{'close':10,'ma20':8,'events':{'name_leader':3},'theme_streak':2,
                        'previous_limit_breadth':.7,'financial_quality':True,'annual_roe':12}}
    x=meta.feature_matrix([sample])
    assert x[0,meta.FEATURES.index('dist_ma20')]==25
    assert x[0,meta.FEATURES.index('event_name_leader')]==1
    assert x[0,meta.FEATURES.index('previous_limit_breadth')]==.7
    assert x[0,meta.FEATURES.index('financial_quality')]==1
    assert x[0,meta.FEATURES.index('annual_roe')]==12


def test_score_selection_does_not_replace_unfilled_top_choices(meta):
    samples=[{'symbol':str(i),'report_date':'20260604','features':{'has_name_theme':True}}
             for i in range(3)]
    result=meta.score_selection(samples,np.asarray([.95,.9,.8]),.5,'all',1,'name_themes')
    assert result==[0]


def test_quality_scope_uses_only_available_quality_annotations(meta):
    samples=[{'symbol':str(i),'report_date':'20260604','features':f}
             for i,f in enumerate([{'financial_quality':True},{'financial_quality':False},{}])]
    assert meta.score_selection(samples,np.asarray([.8,.95,.9]),.5,'all',3,'quality_stocks')==[0]
    with pytest.raises(ValueError):
        meta.score_selection(samples,np.asarray([.8,.95,.9]),.5,'all',3,'unknown')
