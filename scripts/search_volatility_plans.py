"""Compare dated volatility price plans after observed gap-stop failures."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import itertools
import json
from pathlib import Path

import joblib
import pandas as pd

import search_strategy_goal as research
import search_adaptive_strategy as adaptive
import search_decision_feedback as decision
import corporate_action_research as corporate
from app.services.recommendation_trade_execution import ExecutionStrategy


def volatility_strategy(sample, fraction, holding):
    atr = research.finite(sample['features'].get('atr14_pct'), 0)
    if atr <= 0:
        return None
    stop = max(.015, min(.08, atr / 100 * fraction))
    return ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=stop * 2, max_holding_days=holding)


def selected(samples, family, cap=10):
    indices = []
    counts = {}
    for i, sample in sorted(enumerate(samples), key=lambda pair: (pair[1]['report_date'], -research.finite(pair[1]['features'].get('score'), 0), pair[1]['symbol'])):
        f = sample['features']
        quality = (f.get('financial_quality') and research.finite(f.get('r20'), 0) < 0
                   and research.finite(f.get('sector_r5'), 0) < 0 and research.finite(f.get('volume_ratio5'), 0) >= 1)
        name = f.get('has_name_theme') and research.finite(f.get('theme_rank_pct'), 0) >= .8
        state = adaptive.market_state(f)
        ready = (quality if family == 'quality_rebound' else name if family == 'name_leader'
                 else quality and state in ('recovery', 'range', 'trend')
                 or name and state in ('speculation', 'trend'))
        if not ready or research.finite(f.get('market_breadth'), 0) < .5:
            continue
        day = sample['report_date']
        counts[day] = counts.get(day, 0) + 1
        if counts[day] <= cap:
            indices.append(i)
    return indices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('dataset-cache', 'actions', 'output-dir'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('Use a fresh output directory')
    args.output_dir.mkdir(parents=True)
    sources = [Path(__file__), *[Path(m.__file__) for m in (research, adaptive, decision, corporate)]]
    windows = {'train': ('20250421', '20260630', '20260720'), 'validation': ('20260721', '20260807', '20260819')}
    protocol = {'windows': windows, 'purge_sessions': 11, 'entries': ['gap_3pct', 'discount_1pct'],
        'atr_fractions': [.5, 1], 'holding_sessions': [5, 10], 'reward_risk': 2,
        'families': ['quality_rebound', 'name_leader', 'state_router'], 'daily_cap': 10,
        'plan': 'Signal ATR only; stop between1.5% and8%, target twice stop, strategy formula fixed before entry',
        'selection': 'One train-only policy frozen before validation; reused validation diagnostic only',
        'validation_horizon': 'Common11-session requirement for all arms; actual delayed/open exits retained',
        'source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
        'dataset_sha256': hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest()}
    decision.write_json(args.output_dir / 'protocol_pre_evaluation.json', protocol)
    for p in sources:
        (args.output_dir / p.name).write_bytes(p.read_bytes())
    cached = joblib.load(args.dataset_cache)
    for p, expected in cached['sources'].items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Dataset source changed: {p}')
    samples, histories, indicators, calendar, _ = cached['dataset']
    research.WINDOWS, research.MATURITY = windows, 11
    subsets = {name: [s for s in research.subset_for_window(samples, calendar, name) if s['features'].get('liquid')]
               for name in windows}
    actions = corporate.action_records(pd.read_csv(args.actions, dtype={'SECURITY_CODE': str}))
    experiments = []
    for entry, fraction, holding, family in itertools.product(protocol['entries'], protocol['atr_fractions'], protocol['holding_sessions'], protocol['families']):
        rows = subsets['train']
        outcomes = []
        for i in selected(rows, family):
            sample = rows[i]
            strategy = volatility_strategy(sample, fraction, holding)
            if strategy is None:
                outcomes.append({'symbol': sample['symbol'], 'report_date': sample['report_date'], 'status': 'blocked_entry'})
                continue
            row = research.replay_samples([sample], entry, strategy, windows['train'][2], calendar, histories, indicators)[0]
            row = corporate.attribute_cash_income(row, actions.get(row['symbol'], []), strategy.fee_rate)
            row['pre_entry_exit_parameters'] = asdict(strategy)
            outcomes.append(row)
        record = {'entry': entry, 'atr_fraction': fraction, 'holding_sessions': holding, 'family': family,
                  'train': decision.metrics(outcomes)}
        record['train_passed'] = research.gate(record['train'], 60, 5)
        experiments.append(record)
        print(json.dumps(record), flush=True)
    winner = max(experiments, key=decision.train_rank)
    decision.write_json(args.output_dir / 'frozen_volatility_policy.json', winner)
    outcomes = []
    for i in selected(subsets['validation'], winner['family']):
        sample = subsets['validation'][i]
        strategy = volatility_strategy(sample, winner['atr_fraction'], winner['holding_sessions'])
        if strategy is None:
            outcomes.append({'symbol': sample['symbol'], 'report_date': sample['report_date'], 'status': 'blocked_entry'})
            continue
        row = research.replay_samples([sample], winner['entry'], strategy, windows['validation'][2], calendar, histories, indicators)[0]
        row = corporate.attribute_cash_income(row, actions.get(row['symbol'], []), strategy.fee_rate)
        row['pre_entry_exit_parameters'] = asdict(strategy)
        outcomes.append(row)
    winner['validation'] = decision.metrics(outcomes)
    actual, _ = research.non_overlapping(outcomes)
    decision.write_json(args.output_dir / 'validation_trades.json', actual)
    result = {'status': 'await_input_audit' if winner['train_passed'] and research.gate(winner['validation'], 20, 3)
              else 'continue_research', 'experiment_count': len(experiments), 'selected': winner,
              'experiments': experiments, 'holdout_opened': False, 'production_activated': False}
    decision.write_json(args.output_dir / 'result.json', result)
    print(json.dumps({'status': result['status'], 'selected': winner}), flush=True)


if __name__ == '__main__':
    main()
