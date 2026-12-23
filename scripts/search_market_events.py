"""Reconstruct price events from an ex-ante universe, before the original screener."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
import hashlib
import itertools
import json
from pathlib import Path
import re

import pandas as pd
from pypinyin import lazy_pinyin

import search_strategy_goal as research
from app.services.recommendation_performance import execution_history_rows
from app.services.recommendation_trade_execution import ExecutionStrategy, daily_limit_price, price_limit_rule

EVENTS=('first_limit_up','limit_pullback','oversold_trend','panic_reversal','quiet_pullback',
        'strong_breakout','name_leader','name_follower','name_fresh_leader','name_cool_leader','zodiac_leader',
        'dividend_pullback','dividend_rebound')


def price_events(row, previous, is_limit_up, previous_limit_up):
    r=research.finite
    score=r(row['close_location'],0)*20 + min(r(row['volume_ratio5'],0),4)*10
    events={}
    if is_limit_up and not previous_limit_up:
        events['first_limit_up']=score-r(row['r20'],0)*.1
    if previous_limit_up and row['green'] and -5 <= row['r1'] <= 2 and row['close_location'] >= .6:
        events['limit_pullback']=score-row['r1']
    if row['above_ma60'] and row['rsi2'] < 10 and row['r3'] < -4 and row['volume_ratio5'] <= 1.2:
        events['oversold_trend']=100-row['rsi2']-row['r3']
    if row['r5'] < -10 and row['green'] and row['r1'] > 0 and row['close_location'] >= .75:
        events['panic_reversal']=score-row['r5']
    if row['above_ma60'] and row['above_ma20'] and -5 <= row['r3'] < 0 and row['volume_ratio5'] < .75:
        events['quiet_pullback']=50-row['volume_ratio5']*20-row['r3']
    if row['收盘'] > row['prior_high20'] and row['volume_ratio5'] >= 1.5 and row['close_location'] >= .8 and row['r20'] < 30:
        events['strong_breakout']=score
    if research.finite(row.get('observed_cash_yield_pct'),0)>=2 and row['atr14_pct']<=4:
        if row['above_ma60'] and -8<=row['r5']<=-3 and row['volume_ratio5']<=1.2:
            events['dividend_pullback']=100-row['rsi2']-row['r5']
        if -15<=row['r5']<=-5 and row['green'] and 0<row['r1']<=5 and row['close_location']>=.7 and row['volume_ratio5']<=1.2:
            events['dividend_rebound']=score-row['r5']
    return events


def add_name_events(samples, groups, *, state=None, day_index=0):
    state = {} if state is None else state
    by_code={s['symbol']:s for s in samples}
    median=pd.Series([s['features']['r1'] for s in samples]).median()
    for sample in samples:
        sample['features'].update(has_name_theme=False, theme_strength=0)
    for token,codes in groups.items():
        members=[by_code[code] for code in codes if code in by_code]
        if len(members)/len(codes) < .9:
            continue
        changes=[s['features']['r1'] for s in members]
        group_median=pd.Series(changes).median()
        if sum(x>0 for x in changes)/len(codes) < .7 or group_median < 2 or group_median-median < 1.5:
            continue
        leaders=sorted([s for s in members if s['features']['r1']>=3],key=lambda s:s['features']['r1'],reverse=True)
        if len(leaders)<3:
            continue
        active=state.setdefault(token,[])
        previous=active[-1] if active else None
        if previous != day_index:
            active.append(day_index)
        streak=1
        for i in range(len(active)-2,-1,-1):
            if active[i]+1 != active[i+1]: break
            streak+=1
        strength=float(group_median-median)
        hot_values=[research.finite(s['features'].get('r5')) for s in members]
        hot_values=[value for value in hot_values if pd.notna(value)]
        hotness=pd.Series(hot_values,dtype=float).median() if hot_values else float('nan')
        ranked=sorted(members,key=lambda s:(-s['features']['r1'],s['symbol']))
        for rank,sample in enumerate(ranked,1):
            f=sample['features']
            if not f['has_name_theme'] or strength>f['theme_strength']:
                f.update(has_name_theme=True, theme_strength=strength, theme_streak=streak,
                         theme_active_last5=sum(i>day_index-5 for i in active),
                         theme_new_episode=previous is None or day_index-previous>5,
                         theme_breadth=sum(x>0 for x in changes)/len(codes),
                         theme_r5=hotness, theme_member_count=len(codes),
                         theme_rank_pct=rank/len(members), theme_leader_gap=f['r1']-group_median,
                         theme_is_zodiac=token.startswith('生肖·'))
        for sample in leaders[:3]:
            score=sample['features']['r1'] + min(research.finite(sample['features']['volume_ratio5'],0),4)*5
            sample['features']['events']['name_leader']=max(sample['features']['events'].get('name_leader',0),score)
            phase_events=[]
            if previous is None or day_index-previous>5:
                phase_events.append('name_fresh_leader')
            if streak<=2 and hotness<=15 and research.finite(sample['features'].get('r5'))<=20:
                phase_events.append('name_cool_leader')
            if token.startswith('生肖·'):
                phase_events.append('zodiac_leader')
            for event in phase_events:
                sample['features']['events'][event]=max(sample['features']['events'].get(event,0),score)
            sample['raw'].setdefault('name_groups',[]).append(token)
        for sample in members:
            f=sample['features']
            if 0 < f['r1'] < group_median and f['volume_ratio5'] >= 1.5:
                f['events']['name_follower']=max(f['events'].get('name_follower',0),group_median-f['r1']+f['volume_ratio5'])
                sample['raw'].setdefault('name_groups',[]).append(token)


def event_indices(samples, signal, regime, daily_cap):
    eligible=[i for i,s in enumerate(samples) if signal in s['features']['events']
              and s['features'].get('liquid',True) and research.regime_matches(s['features'],regime)]
    eligible.sort(key=lambda i:(samples[i]['report_date'],-samples[i]['features']['events'][signal],samples[i]['symbol']))
    counts,result={},[]
    for i in eligible:
        day=samples[i]['report_date']
        counts[day]=counts.get(day,0)+1
        if not daily_cap or counts[day]<=daily_cap: result.append(i)
    return result


def build_market_dataset(universe_path, history_dir, *, indicator_loader=None):
    universe=pd.read_csv(universe_path,dtype={'代码':str}).drop_duplicates('代码')
    vintage=re.search(r'(\d{8})',universe_path.stem)[1]
    index_paths=sorted(history_dir.glob('index_sh000001_*.csv'))
    index=research.indicator_frame(pd.concat([pd.read_csv(p) for p in index_paths],ignore_index=True))
    calendar=sorted(set(index['date_key']))
    session_index={day:i for i,day in enumerate(calendar)}
    warmup_start=calendar[max(0,session_index[vintage]-20)]
    market={r['date_key']:r for r in index.to_dict('records')}
    history,indicators,daily={},{},defaultdict(list)
    groups=defaultdict(set)
    missing=[]
    for raw in universe.to_dict('records'):
        code,name=raw['代码'],raw['名称']
        for token in {name[i:i+2] for i in range(len(name)-1) if re.fullmatch(r'[\u4e00-\u9fff]{2}',name[i:i+2])}:
            groups[token].add(code)
        syllables=set(lazy_pinyin(name))
        for year in (int(vintage[:4]),int(vintage[:4])+1):
            animal='鼠牛虎兔龙蛇马羊猴鸡狗猪'[(year-4)%12]
            syllable=lazy_pinyin(animal)[0]
            if syllable in syllables:
                groups[f'生肖·{year}·{animal}年·{syllable}'].add(code)
        paths=sorted(history_dir.glob(f'{code}_*_none.csv'))
        if not paths:
            missing.append(code)
            continue
        source=pd.concat([pd.read_csv(p) for p in paths],ignore_index=True)
        frame=research.indicator_frame(source) if indicator_loader is None else indicator_loader(code,source)
        history[code]=execution_history_rows(frame[frame['date_key']>vintage])
        records=frame.to_dict('records')
        indicators[code]={r['date_key']:r for r in records if r['date_key']>vintage}
        previous=None
        previous_limit=False
        for row in records:
            day=row['date_key']
            rule=price_limit_rule(code,name,day)
            limit=bool(rule.rule_known and research.finite(row['昨收'],0)>0 and
                       row['收盘'] >= daily_limit_price(row['昨收'],rule.limit_pct,direction='up')-.001)
            if day<warmup_start or day>'20261021' or day not in market:
                previous,previous_limit=row,limit
                continue
            if row['成交量']<=0 or not 3<=row['收盘']<=300:
                previous,previous_limit=row,limit
                continue
            idx=market[day]
            features={key:research.finite(row.get(key)) for key in ('r1','r3','r5','r20','r60','ma5','ma20','ma60',
                       'prior_high20','close_location','volume_ratio5','rsi2','atr14_pct')}
            features.update(close=research.finite(row['收盘']),high=research.finite(row['最高']),
                            green=bool(row['green']),above_ma20=bool(row['above_ma20']),above_ma60=bool(row['above_ma60']),
                            index_r1=research.finite(idx['r1']),index_r3=research.finite(idx['r3']),
                            index_r5=research.finite(idx['r5']),index_r20=research.finite(idx['r20']),
                            index_above_ma20=bool(idx['above_ma20']),liquidity_proxy=row['收盘']*row['成交量'],
                            events=price_events(row,previous,limit,previous_limit))
            for key in ('adjustment_known','total_return_close','observed_cash_yield_pct'):
                if key in row:
                    features[key]=row[key]
            daily[day].append({'id':f'{day}:{code}','report_date':day,'symbol':code,'name':name,'board':rule.board,
                               'features':features,'raw':{'universe_vintage':vintage}})
            previous,previous_limit=row,limit
    # Ignore generic suffixes represented by hundreds of stocks; retain specific name groups.
    groups={key:value for key,value in groups.items() if 3<=len(value)<=100}
    samples=[]
    state={}
    breadth_history=[]
    for day,rows in sorted(daily.items()):
        breadth=sum(s['features']['r1']>0 for s in rows)/len(rows)
        previous_breadth=breadth_history[-1] if breadth_history else float('nan')
        breadth_history.append(breadth)
        for sample in rows:
            sample['features'].update(market_breadth=breadth, market_breadth_prev=previous_breadth,
                                     market_breadth_ma5=sum(breadth_history[-5:])/len(breadth_history[-5:]))
        add_name_events(rows,groups,state=state,day_index=session_index[day])
        if day<=vintage:
            continue
        liquidity_median=pd.Series([s['features']['liquidity_proxy'] for s in rows]).median()
        for sample in rows:
            sample['features']['liquid']=(sample['features']['liquidity_proxy']>=liquidity_median
                                          and bool(sample['features'].get('adjustment_known',True)))
        keep=set()
        for signal in EVENTS:
            keep.update(event_indices(rows,signal,'all',20))
        samples.extend(rows[i] for i in sorted(keep))
    quality={'universe_vintage':vintage,'universe_count':len(universe),'missing_history_symbols':missing,
             'samples':len(samples),'event_days':sum(day>vintage for day in daily),'theme_warmup_start':warmup_start,
             'pool_type':'price-event reconstruction, not historical recommendations',
             'liquidity_filter':'Top half of the daily close-times-volume ranking; not a currency amount estimate',
             'name_signal':'frozen historical names and price/relative volume only; no contemporaneous news or absolute amount claim'}
    return samples,history,indicators,calendar,quality


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--universe',type=Path,required=True)
    parser.add_argument('--history-dir',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required; do not overwrite an experiment')
    args.output_dir.mkdir(parents=True)
    protocol={'events':EVENTS,'vintage':'20260603','windows':research.WINDOWS,
              'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'limitations':['No historical name-change adjustment','Price and relative-volume name themes, without historical news attribution',
                             'Missing/delisted histories remain explicitly listed; audit before promotion',
                             'Closing orders use previous-day limits; closing-auction capacity still requires separate verification']}
    (args.output_dir/'event_protocol.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+'\n')
    (args.output_dir/'event_source.py').write_text(Path(__file__).read_text())
    dataset=build_market_dataset(args.universe,args.history_dir)
    print(json.dumps(dataset[-1],ensure_ascii=False),flush=True)
    research.SIGNALS=EVENTS
    research.DAILY_CAPS=(10,20)
    research.ENTRIES=('discount_1pct','close_limit_1pct','close_limit_3pct')
    research.REGIMES=('all','uptrend','breadth_uptrend','breadth_rebound')
    research.EXITS=tuple(ExecutionStrategy(stop_loss_pct=stop,take_profit_pct=take,max_holding_days=days)
                        for stop,take,days in itertools.product((.02,.035),(.03,.05,.08),(2,3,5)))
    research.selected_indices=event_indices
    result=research.search(dataset,args.output_dir)
    print(json.dumps({key:result[key] for key in ('status','experiment_count','selection_passed_count','holdout_opened')}),flush=True)


if __name__=='__main__': main()
