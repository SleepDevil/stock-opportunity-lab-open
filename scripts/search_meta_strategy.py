"""Learn conditions for price-event trades using purged forward predictions."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import itertools
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import search_strategy_goal as research
import search_market_events as events
import search_market_sentiment as sentiment
import search_rebound_phases as phases
from app.services import recommendation_trade_execution as execution
from app.services.recommendation_trade_execution import ExecutionStrategy

MODEL_SPECS=('logistic','tree_depth2','tree_depth3')
LABELS=(('discount_1pct',.035,.03,2),('discount_1pct',.02,.05,5),
        ('wait_reversal',.02,.05,5),('gap_3pct',.02,.05,3))
THRESHOLDS=(.5,.6,.7,.8,.9)
SCOPES=('all_events','name_themes','quality_stocks')
FEATURES=('r1','r3','r5','r20','r60','close_location','volume_ratio5','rsi2','atr14_pct',
          'above_ma20','above_ma60','green','index_r1','index_r3','index_r5','index_r20','index_above_ma20',
          'has_name_theme','theme_strength','theme_streak','theme_active_last5','theme_new_episode',
          'theme_breadth','theme_r5','theme_member_count','theme_rank_pct','theme_leader_gap','theme_is_zodiac',
          'dist_ma5','dist_ma20','dist_ma60','dist_high20','log_price','log_liquidity',
          'board_main','board_startup','board_star','board_bse',*[f'event_{e}' for e in (*events.EVENTS,*phases.SIGNALS)],
          'market_breadth','market_breadth_prev','market_breadth_ma5','limit_up_count','limit_down_count',
          'failed_limit_share','previous_limit_count','previous_limit_coverage','previous_limit_median',
          'previous_limit_breadth','previous_profit_median','financial_quality','annual_roe',
          'annual_cash_per_share','latest_revenue_growth','latest_profit_growth','sector_r5','sector_r1',
          'sector_declining_share','sector_advancing_share')


def feature_matrix(samples):
    rows=[]
    for sample in samples:
        f=dict(sample['features'])
        for key in ('ma5','ma20','ma60'):
            value=research.finite(f.get(key))
            f[f'dist_{key}']=(f['close']/value-1)*100 if value>0 else np.nan
        high=research.finite(f.get('prior_high20'))
        f['dist_high20']=(f['close']/high-1)*100 if high>0 else np.nan
        f['log_price']=np.log(f['close']) if research.finite(f.get('close'),0)>0 else np.nan
        proxy=research.finite(f.get('liquidity_proxy'),0)
        f['log_liquidity']=np.log(proxy) if proxy>0 else np.nan
        f.update({f'board_{key}':sample.get('board')==key for key in ('main','startup','star','bse')})
        f.update({f'event_{key}':key in f.get('events',{}) for key in (*events.EVENTS,*phases.SIGNALS)})
        rows.append([research.finite(f.get(key)) for key in FEATURES])
    return np.asarray(rows,dtype=float).reshape(len(samples),len(FEATURES))


def new_model(spec):
    if spec=='logistic':
        estimator=LogisticRegression(C=.1,max_iter=1000,random_state=27)
    elif spec in ('tree_depth2','tree_depth3'):
        estimator=HistGradientBoostingClassifier(max_iter=100,max_depth=int(spec[-1]),max_leaf_nodes=2**int(spec[-1]),
                                                min_samples_leaf=40,l2_regularization=10,early_stopping=False,random_state=27)
    else:
        raise ValueError(spec)
    return make_pipeline(SimpleImputer(strategy='median',add_indicator=True,keep_empty_features=True),StandardScaler(),estimator)


def fit_model(spec,x,samples,outcomes,indices):
    model=new_model(spec)
    counts=Counter(samples[i]['report_date'] for i in indices)
    weights=np.asarray([1/counts[samples[i]['report_date']] for i in indices])
    weights*=len(weights)/weights.sum()
    y=np.asarray([outcomes[i]['net_return_pct']>0 for i in indices],dtype=int)
    model.fit(x[indices],y,**{f'{model.steps[-1][0]}__sample_weight':weights})
    return model


def closed_indices(outcomes):
    return [i for i,row in enumerate(outcomes) if row['status']=='closed' and np.isfinite(row['net_return_pct'])]


def forward_folds(samples,outcomes,calendar,*,min_train=150):
    dates=sorted({s['report_date'] for s in samples})
    session={day:i for i,day in enumerate(calendar)}
    for fold in np.array_split(dates[12:],3):
        if not len(fold): continue
        start=str(fold[0])
        train=[i for i in closed_indices(outcomes)
               if session[samples[i]['report_date']]+research.MATURITY < session[start]
               and outcomes[i]['exit_execution']['date']<start]
        test=[i for i,s in enumerate(samples) if str(fold[0])<=s['report_date']<=str(fold[-1])]
        if len(train)<min_train or len({outcomes[i]['net_return_pct']>0 for i in train})<2:
            continue
        yield train,test


def forward_predictions(spec,x,samples,outcomes,calendar,*,min_train=150):
    scores=np.full(len(samples),np.nan)
    audit=[]
    for train,test in forward_folds(samples,outcomes,calendar,min_train=min_train):
        model=fit_model(spec,x,samples,outcomes,train)
        scores[test]=model.predict_proba(x[test])[:,1]
        audit.append({'fit_count':len(train),'fit_first_signal':min(samples[i]['report_date'] for i in train),
                      'fit_last_signal':max(samples[i]['report_date'] for i in train),
                      'fit_last_exit':max(outcomes[i]['exit_execution']['date'] for i in train),
                      'predict_first':min(samples[i]['report_date'] for i in test),
                      'predict_last':max(samples[i]['report_date'] for i in test),'predict_count':len(test)})
    return scores,audit


def score_diagnostics(scores,outcomes):
    valid=[i for i in closed_indices(outcomes) if np.isfinite(scores[i])]
    y=np.asarray([outcomes[i]['net_return_pct']>0 for i in valid],dtype=int)
    p=scores[valid]
    bins=[]
    for low,high in zip((0,.5,.6,.7,.8,.9),(.5,.6,.7,.8,.9,1.01)):
        mask=(p>=low)&(p<high)
        bins.append({'score_from':low,'score_to':high,'count':int(mask.sum()),
                     'observed_win_pct':float(y[mask].mean()*100) if mask.any() else None})
    return {'scored_closed_count':len(valid),'auc':float(roc_auc_score(y,p)) if len(set(y))==2 else None,
            'brier':float(brier_score_loss(y,p)) if len(valid) else None,'score_bins':bins}


def score_selection(samples,scores,threshold,regime,daily_cap,scope):
    if scope not in SCOPES:
        raise ValueError(scope)
    selected=[i for i,s in enumerate(samples) if np.isfinite(scores[i]) and scores[i]>=threshold
              and research.regime_matches(s['features'],regime)
              and (scope=='all_events' or (scope=='name_themes' and s['features'].get('has_name_theme',False))
                   or (scope=='quality_stocks' and s['features'].get('financial_quality',False)))]
    selected.sort(key=lambda i:(samples[i]['report_date'],-scores[i],samples[i]['symbol']))
    counts,result={},[]
    for i in selected:
        day=samples[i]['report_date']
        counts[day]=counts.get(day,0)+1
        if counts[day]<=daily_cap: result.append(i)
    return result


def freeze_and_evaluate(record,model,dataset,output_dir):
    # These files are durable before any final holdout return is computed.
    joblib.dump(model,output_dir/'selected_model.joblib')
    (output_dir/'frozen_candidate.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
    samples,histories,indicators,calendar,_=dataset
    results={}
    for window in ('holdout','recent_observed'):
        rows=research.subset_for_window(samples,calendar,window)
        scores=model.predict_proba(feature_matrix(rows))[:,1]
        indices=score_selection(rows,scores,record['threshold'],record['regime'],record['daily_cap'],record['scope'])
        outcomes=research.replay_samples([rows[i] for i in indices],record['entry'],ExecutionStrategy(**record['exit']),
                                        research.WINDOWS[window][2],calendar,histories,indicators)
        actual,_=research.non_overlapping(outcomes)
        results[window]={'metrics':research.metrics_for(outcomes),'trades':actual,
                         'signal_dates':sorted({rows[i]['report_date'] for i in indices})}
    return results


def search_meta(dataset,output_dir):
    samples,histories,indicators,calendar,quality=dataset
    subsets={name:research.subset_for_window(samples,calendar,name) for name in ('train','validation')}
    matrices={name:feature_matrix(rows) for name,rows in subsets.items()}
    top,qualifying,models,diagnostics=[],[],{},[]
    count=0
    with (output_dir/'experiments.jsonl').open('w') as log:
        for label_index,(entry,stop,take,days) in enumerate(LABELS):
            strategy=ExecutionStrategy(stop_loss_pct=stop,take_profit_pct=take,max_holding_days=days)
            outcomes={name:research.replay_samples(rows,entry,strategy,research.WINDOWS[name][2],calendar,histories,indicators)
                      for name,rows in subsets.items()}
            train_closed=closed_indices(outcomes['train'])
            for spec in MODEL_SPECS:
                oof,audit=forward_predictions(spec,matrices['train'],subsets['train'],outcomes['train'],calendar)
                model=fit_model(spec,matrices['train'],subsets['train'],outcomes['train'],train_closed)
                scores={'train':oof,'validation':model.predict_proba(matrices['validation'])[:,1]}
                detail={'label_index':label_index,'model':spec,'folds':audit,
                        **{name:score_diagnostics(scores[name],outcomes[name]) for name in subsets}}
                diagnostics.append(detail)
                for threshold,regime,cap,scope in itertools.product(THRESHOLDS,('all','uptrend','non_crash'),(10,20),SCOPES):
                    selected={name:score_selection(rows,scores[name],threshold,regime,cap,scope) for name,rows in subsets.items()}
                    metrics={name:research.metrics_for([outcomes[name][i] for i in selected[name]]) for name in subsets}
                    record={'label_index':label_index,'model':spec,'entry':entry,'exit':asdict(strategy),'threshold':threshold,
                            'regime':regime,'daily_cap':cap,'scope':scope,**metrics}
                    record['selection_passed']=research.gate(metrics['train'],60,5) and research.gate(metrics['validation'],20,3)
                    log.write(json.dumps(record,ensure_ascii=False,allow_nan=False)+'\n')
                    count+=1
                    top=sorted([*top,record],key=research.candidate_score,reverse=True)[:20]
                    if record['selection_passed']:
                        qualifying.append(record)
                        models[(label_index,spec)]=model
                print(json.dumps({'label':label_index,'model':spec,'experiments':count,'qualified':len(qualifying),
                                  'train_auc':detail['train']['auc'],'validation_auc':detail['validation']['auc'],
                                  'best_train_win':top[0]['train']['realized_win_rate_pct'],
                                  'best_validation_win':top[0]['validation']['realized_win_rate_pct']},ensure_ascii=False),flush=True)
    selected=max(qualifying,key=research.candidate_score,default=None)
    report={'status':'selected' if selected else 'continue_research','experiment_count':count,
            'selection_passed_count':len(qualifying),'selected':selected,'best_diagnostics':top,
            'model_diagnostics':diagnostics,'quality':quality,'holdout_opened':False,'production_activated':False}
    (output_dir/'selection.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    if selected:
        evaluated=freeze_and_evaluate(selected,models[(selected['label_index'],selected['model'])],dataset,output_dir)
        report.update(**evaluated,holdout_opened=True,target_passed=research.gate(evaluated['holdout']['metrics'],30,5))
    (output_dir/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--universe',type=Path,required=True)
    parser.add_argument('--history-dir',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--dataset-cache',type=Path,help='Trusted local round-5 joblib dataset')
    parser.add_argument('--market-sentiment',action='store_true')
    args=parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required; do not overwrite an experiment')
    args.output_dir.mkdir(parents=True)
    source_paths=(Path(__file__),Path(research.__file__),Path(events.__file__),Path(phases.__file__),
                  Path(sentiment.__file__),Path(execution.__file__))
    sources={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
    protocol={'windows':research.WINDOWS,'models':MODEL_SPECS,'labels':LABELS,'thresholds':THRESHOLDS,'features':FEATURES,'scopes':SCOPES,
              'source_hashes':sources,'purge_sessions':research.MATURITY,'day_balanced_fit_weights':True,
              'market_sentiment':args.market_sentiment,
              'dataset_sha256':hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest() if args.dataset_cache else None,
              'universe_sha256':hashlib.sha256(args.universe.read_bytes()).hexdigest(),
              'train_metrics':'purged expanding-window out-of-fold only','validation':'previously used selection window',
              'scores':'model ranking scores; empirical win rate must be measured separately',
              'selection_gate':'train >80% n>=60 days>=5; validation >80% n>=20 days>=3; both payoff>=1.5, positive expectation, no open trades'}
    (args.output_dir/'protocol.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+'\n')
    for path in source_paths:
        (args.output_dir/path.name).write_text(path.read_text())
    if args.dataset_cache:
        cached=joblib.load(args.dataset_cache)
        for path,expected in cached['sources'].items():
            if hashlib.sha256(Path(path).read_bytes()).hexdigest()!=expected:
                raise ValueError(f'Dataset builder changed after cache creation: {path}')
        dataset=cached['dataset']
    else:
        dataset=events.build_market_dataset(args.universe,args.history_dir)
    if args.market_sentiment:
        universe=pd.read_csv(args.universe,dtype={'代码':str})
        daily=sentiment.daily_speculation(dataset[2],dict(zip(universe['代码'],universe['名称'])))
        sentiment.attach_sentiment(dataset[0],daily)
    print(json.dumps(dataset[-1],ensure_ascii=False),flush=True)
    result=search_meta(dataset,args.output_dir)
    print(json.dumps({key:result[key] for key in ('status','experiment_count','selection_passed_count','holdout_opened')}),flush=True)


if __name__=='__main__': main()
