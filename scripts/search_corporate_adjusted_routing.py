"""Compare state routing after correcting ex-right prices, units and cash distributions."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import joblib
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
import search_adaptive_strategy as adaptive
import search_market_sentiment as sentiment
import search_rebound_phases as phases
import quality_rebound_features as quality
import parse_industry_archive as industry
import corporate_action_research as corporate
from app.services import recommendation_trade_execution as execution


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--universe', type=Path, required=True)
    parser.add_argument('--history-dir', type=Path, required=True)
    parser.add_argument('--actions', type=Path, required=True)
    parser.add_argument('--fundamentals', type=Path, required=True)
    parser.add_argument('--industry-archives', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required')
    research.WINDOWS = {**research.WINDOWS, 'train':('20250421','20260630','20260720'),
                       'validation':('20260721','20260807','20260819')}
    research.MATURITY = 13
    adaptive.FAMILIES = (*adaptive.FAMILIES, 'dividend_pullback', 'dividend_rebound')
    adaptive.STATE_FAMILIES = {**adaptive.STATE_FAMILIES,
        'recovery':(*adaptive.STATE_FAMILIES['recovery'],'dividend_rebound'),
        'range':(*adaptive.STATE_FAMILIES['range'],'dividend_rebound','dividend_pullback'),
        'trend':(*adaptive.STATE_FAMILIES['trend'],'dividend_pullback')}
    adaptive.FIXED_ROUTES = {**adaptive.FIXED_ROUTES,
        'dividend':{'recovery':'dividend_rebound','range':'dividend_pullback',
                    'trend':'dividend_pullback','speculation':'first_limit_up'}}
    args.output_dir.mkdir(parents=True)
    modules = (research,events,adaptive,sentiment,phases,quality,industry,corporate,execution)
    sources = (Path(__file__), *[Path(m.__file__) for m in modules])
    inputs = (args.universe,args.actions,*sorted(args.fundamentals.glob('*_vintage_members.csv')),
              *sorted(args.industry_archives.glob('classification_*.csv')))
    protocol = {'windows':research.WINDOWS,'purge_sessions':13,'families':adaptive.FAMILIES,
                'state_families':adaptive.STATE_FAMILIES,'expert_levels':adaptive.EXPERT_LEVELS,
                'dividend_exits':[s.parameters() for s in adaptive.DIVIDEND_EXITS],
                'features':'Gross total-return OHLC and share-unit volume from implemented actions through each quote; actual entry/execution prices retained',
                'cash_quality':'Observed trailing cash payout/current price, excluding future ex-dates; not proof of future earnings',
                'accounting':'Cash income with20% tax for short horizons; share units corrected; unaudited share tax or delayed-exit tax prevents promotion',
                'risk_policy':'Existing price barriers remain; final promotion also needs execution audit around corporate dates',
                'source_hashes':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}}
    (args.output_dir/'protocol_pre_evaluation.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+'\n')
    for source in sources:(args.output_dir/source.name).write_text(source.read_text())
    actions = corporate.action_records(pd.read_csv(args.actions,dtype={'SECURITY_CODE':str}))
    loader = lambda code,frame: corporate.total_return_indicators(code,frame,actions.get(code,[]))
    print('Building corporate-action-adjusted signals, retaining unadjusted execution prices',flush=True)
    dataset = list(events.build_market_dataset(args.universe,args.history_dir,indicator_loader=loader))
    print(json.dumps(dataset[-1],ensure_ascii=False),flush=True)
    u = pd.read_csv(args.universe,dtype={'代码':str})
    archives = industry.load_classification_archives(args.industry_archives)
    extra = phases.build_phase_samples(dataset,quality.financial_records(args.fundamentals),u,archives)
    dataset[0] = adaptive.merge_samples(dataset[0],extra)
    sentiment.attach_sentiment(dataset[0],sentiment.daily_speculation(dataset[2],dict(zip(u['代码'],u['名称']))))
    for sample in dataset[0]:
        row = industry.classification_as_of(archives,sample['report_date']).get(sample['symbol'])
        if not row or 'ST' in row['名称'] or '退' in row['名称']:
            sample['features']['liquid'] = False
        else:
            sample['name'] = row['名称']
    cache_sources = {str(Path(m.__file__)):hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in modules}
    joblib.dump({'dataset':tuple(dataset),'sources':cache_sources},args.output_dir/'dataset_adjusted.joblib',compress=3)
    print('Adjusted dataset saved; replaying strategy-specific exits and cash income',flush=True)
    adjuster = lambda outcome,strategy: corporate.attribute_cash_income(outcome,actions.get(outcome['symbol'],[]),strategy.fee_rate)
    result = adaptive.run(tuple(dataset),args.output_dir,outcome_adjuster=adjuster)
    print(json.dumps({k:result[k] for k in ('status','experiment_count','selection_passed_count','holdout_opened')}),flush=True)


if __name__ == '__main__':
    main()
