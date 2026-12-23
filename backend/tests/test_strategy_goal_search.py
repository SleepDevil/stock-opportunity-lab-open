import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def research():
    path=Path(__file__).resolve().parents[2]/'scripts/search_strategy_goal.py'
    spec=importlib.util.spec_from_file_location('strategy_goal_search',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_indicators_are_unchanged_by_future_prices(research):
    days=pd.bdate_range('2026-03-02',periods=90)
    frame=pd.DataFrame({'日期':days.strftime('%Y-%m-%d'),'开盘':range(100,190),'收盘':range(101,191),
                        '最高':range(102,192),'最低':range(99,189),'成交量':[1000]*90})
    before=research.indicator_frame(frame).iloc[65]
    frame.loc[66:,['开盘','收盘','最高','最低','成交量']]*=5
    after=research.indicator_frame(frame).iloc[65]
    pd.testing.assert_series_equal(before,after)


def test_waited_entry_uses_confirmation_close_then_next_open(research):
    calendar=['20260805','20260806','20260807','20260810','20260811']
    sample={'symbol':'600000','report_date':'20260805','features':{'close':10,'high':10.5},'raw':{}}
    indicators={'600000':{'20260806':{'green':False,'r1':-1,'close_location':.1},
                          '20260807':{'green':True,'r1':2,'close_location':.9}}}
    order=research.entry_order(sample,'wait_reversal',calendar,indicators)
    assert order=={'entry_date':'20260810','decision_date':'20260807'}
    assert order['decision_date'] < order['entry_date']


def test_overlapping_recommendations_are_not_independent_positions(research):
    rows=[{'symbol':'600000','report_date':'20260805','entry_date':'20260806','status':'closed',
           'net_return_pct':3,'exit_execution':{'date':'20260810'}},
          {'symbol':'600000','report_date':'20260806','entry_date':'20260807','status':'closed',
           'net_return_pct':5,'exit_execution':{'date':'20260811'}},
          {'symbol':'600000','report_date':'20260810','entry_date':'20260811','status':'closed',
           'net_return_pct':-1,'exit_execution':{'date':'20260812'}}]
    kept,skipped=research.non_overlapping(rows)
    assert skipped==1
    assert [x['net_return_pct'] for x in kept]==[3,-1]


def test_training_cannot_use_immature_labels(research):
    calendar=pd.bdate_range('2026-07-01','2026-08-31').strftime('%Y%m%d').tolist()
    samples=[{'report_date':'20260710'},{'report_date':'20260730'},{'report_date':'20260805'}]
    assert research.subset_for_window(samples,calendar,'train')==[samples[0]]


def test_failed_selection_does_not_open_holdout(research,tmp_path,monkeypatch):
    monkeypatch.setattr(research,'SIGNALS',('recommended',))
    monkeypatch.setattr(research,'REGIMES',('all',))
    monkeypatch.setattr(research,'ENTRIES',('next_open',))
    monkeypatch.setattr(research,'EXITS',research.EXITS[:1])
    monkeypatch.setattr(research,'subset_for_window',lambda rows,calendar,name: rows)
    monkeypatch.setattr(research,'selected_indices',lambda rows,*args:list(range(len(rows))))
    monkeypatch.setattr(research,'replay_samples',lambda *args:[{'symbol':'600000','report_date':'20260601',
        'entry_date':'20260602','status':'closed','net_return_pct':-2,'exit_execution':{'date':'20260603'}}])
    def forbidden(*args):
        raise AssertionError('Holdout opened without a qualifying selection')
    monkeypatch.setattr(research,'evaluate_frozen',forbidden)
    result=research.search(([{}],{},{},[],{}),tmp_path)
    assert result['holdout_opened'] is False
    assert result['selected'] is None
    assert (tmp_path/'selection.json').exists()
    with pytest.raises(ValueError,match='Existing frozen'):
        research.search(([{}],{},{},[],{}),tmp_path)


@pytest.fixture
def events(monkeypatch):
    import sys
    scripts=Path(__file__).resolve().parents[2]/'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec=importlib.util.spec_from_file_location('market_events',scripts/'search_market_events.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_name_event_counts_lagging_and_missing_group_members(events):
    def sample(code,change):
        return {'symbol':code,'features':{'r1':change,'volume_ratio5':2,'events':{}},'raw':{}}
    rows=[sample('a',8),sample('b',6),sample('c',5),sample('d',-2)]
    rows += [sample(str(i),0) for i in range(10)]
    events.add_name_events(rows,{'东方':{'a','b','c','d'}})
    assert 'name_leader' in rows[0]['features']['events']
    for row in rows:row['features']['events']={}
    events.add_name_events(rows,{'东方':{'a','b','c','d','missing'}})
    assert not any(row['features']['events'] for row in rows)


def test_event_selection_uses_signal_specific_rank_and_excludes_illiquid(events):
    rows=[{'symbol':str(i),'report_date':'20260604','features':{'events':{'first_limit_up':score},'liquid':liquid}}
          for i,score,liquid in [(0,100,False),(1,60,True),(2,80,True)]]
    assert events.event_indices(rows,'first_limit_up','all',1)==[2]


def test_name_phase_uses_past_activations_and_copies_features_per_day(events):
    def rows():
        return [{'symbol':str(i),'features':{'r1':change,'r5':change*2,'volume_ratio5':2,'events':{}},'raw':{}}
                for i,change in enumerate([8,6,5]+[0]*10)]
    groups={'生肖·2027·羊年·yang':{'0','1','2'}}
    state={}
    first=rows()
    events.add_name_events(first,groups,state=state,day_index=20)
    assert first[0]['features']['theme_new_episode'] is True
    assert first[0]['features']['theme_streak']==1
    assert first[0]['features']['theme_is_zodiac'] is True
    second=rows()
    events.add_name_events(second,groups,state=state,day_index=21)
    assert second[0]['features']['theme_new_episode'] is False
    assert second[0]['features']['theme_streak']==2
    assert second[0]['features']['theme_active_last5']==2
    resumed=rows()
    events.add_name_events(resumed,groups,state=state,day_index=30)
    assert resumed[0]['features']['theme_new_episode'] is True
    assert resumed[0]['features']['theme_streak']==1
    assert first[0]['features']['theme_streak']==1


def test_closing_order_limit_depends_only_on_signal_close(research):
    sample={'symbol':'600000','report_date':'20260805','features':{'close':10},'raw':{}}
    calendar=['20260805','20260806']
    order=research.entry_order(sample,'close_limit_1pct',calendar,{})
    assert order=={'entry_date':'20260806','decision_date':'20260805',
                   'entry_limit_price':9.9,'entry_timing':'closing_auction'}


def test_name_phase_filters_distinguish_fresh_and_extended_events(events):
    def make(change5):
        return [{'symbol':str(i),'features':{'r1':change,'r5':change5,'volume_ratio5':2,'events':{}},'raw':{}}
                for i,change in enumerate([8,6,5]+[0]*10)]
    state={}
    group={'生肖·2027·羊年·yang':{'0','1','2'}}
    first=make(10)
    events.add_name_events(first,group,state=state,day_index=10)
    assert {'name_fresh_leader','name_cool_leader','zodiac_leader'}<=set(first[0]['features']['events'])
    second=make(30)
    events.add_name_events(second,group,state=state,day_index=11)
    assert 'name_fresh_leader' not in second[0]['features']['events']
    assert 'name_cool_leader' not in second[0]['features']['events']
    assert 'zodiac_leader' in second[0]['features']['events']
