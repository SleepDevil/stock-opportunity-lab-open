"""Frozen chronological multi-information research; never opens final holdout."""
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

import search_strategy_goal as research
import search_meta_strategy as meta
import decision_features as inputs
import corporate_action_research as corporate
from app.services.recommendation_trade_execution import ExecutionStrategy


EXTRA_FEATURES = ('log_amount', 'turnover', 'dated_amount_available', 'lhb_recent', 'lhb_net_ratio',
    'lhb_age', 'lhb_turnover', 'lhb_accumulated', 'institution_recent', 'institution_net_ratio',
    'institution_buy_count', 'institution_sell_count')
MODELS = ('logistic', 'tree_depth3')
THRESHOLDS = (.5, .6, .7, .8, .9, .95)
SCOPES = ('all_events', 'name_themes', 'quality_stocks', 'leaderboard')
REGIMES = ('all', 'uptrend', 'non_crash', 'rebound')
CAPS = (3, 10, 20)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def matrix(samples):
    extra = np.asarray([[research.finite(s['features'].get(k)) for k in EXTRA_FEATURES]
                        for s in samples], dtype=float)
    return np.column_stack((meta.feature_matrix(samples), extra))


def select(samples, scores, threshold, regime, cap, scope):
    base_scope = 'all_events' if scope == 'leaderboard' else scope
    # Filter the observable scope before the daily cap, without replacement after nonfills.
    masked = scores.copy()
    if scope == 'leaderboard':
        masked[[i for i, s in enumerate(samples) if not s['features'].get('lhb_recent')]] = np.nan
    return meta.score_selection(samples, masked, threshold, regime, cap, base_scope)


def metrics(outcomes):
    actual, _ = research.non_overlapping(outcomes)
    result = research.metrics_for(outcomes)
    counts = Counter(row['status'] for row in actual)
    target = sum(row['status'] == 'closed' and 'take_profit' in (row.get('exit_execution') or {}).get('reason_code', '')
                 for row in actual)
    result.update(target_fill_count=target, target_fill_rate_pct=target / result['closed_count'] * 100
                  if result['closed_count'] else None, attempt_count=len(actual), statuses=dict(counts))
    return result


def train_rank(record):
    m = record['train']
    enough = m['closed_count'] >= 60 and m['entry_days'] >= 5 and m['open_count'] == 0
    return (research.gate(m, 60, 5), enough, research.finite(m['realized_win_rate_pct'], 0),
            research.finite(m['payoff_ratio'], 0), research.finite(m['expectancy_pct'], -100))


def run(dataset, protocol, actions, output):
    samples, histories, indicators, calendar, quality = dataset
    windows = protocol['windows']
    # Five sessions purged for the longest preregistered arm; actual exit date is also mandatory.
    research.MATURITY = 5
    research.WINDOWS = {k: tuple(windows[k]) for k in ('train', 'validation')}
    subsets = {k: [s for s in research.subset_for_window(samples, calendar, k)
                   if s['features'].get('liquid', False)] for k in ('train', 'validation')}
    matrices = {k: matrix(rows) for k, rows in subsets.items()}
    frozen, diagnostics = [], []
    experiments = 0
    with (output / 'training_experiments.jsonl').open('w') as log:
        for arm_index, arm in enumerate(protocol['execution_arms']):
            strategy = ExecutionStrategy(stop_loss_pct=arm['stop'], take_profit_pct=arm['target'],
                                         max_holding_days=arm['holding_sessions'])
            outcomes = research.replay_samples(subsets['train'], arm['entry'], strategy,
                windows['train'][2], calendar, histories, indicators)
            outcomes = [corporate.attribute_cash_income(row, actions.get(row['symbol'], []), strategy.fee_rate)
                        for row in outcomes]
            joblib.dump(outcomes, output / f'train_outcomes_{arm_index}.joblib', compress=3)
            closed = [i for i in meta.closed_indices(outcomes)
                      if outcomes[i]['exit_execution']['date'] < windows['validation'][0]]
            for spec in MODELS:
                scores, audit = meta.forward_predictions(spec, matrices['train'], subsets['train'], outcomes, calendar)
                model = meta.fit_model(spec, matrices['train'], subsets['train'], outcomes, closed)
                best = None
                for threshold, regime, cap, scope in itertools.product(THRESHOLDS, REGIMES, CAPS, SCOPES):
                    indices = select(subsets['train'], scores, threshold, regime, cap, scope)
                    record = {'arm_index': arm_index, 'model': spec, 'entry': arm['entry'], 'exit': asdict(strategy),
                              'threshold': threshold, 'regime': regime, 'daily_cap': cap, 'scope': scope,
                              'train': metrics([outcomes[i] for i in indices])}
                    log.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
                    experiments += 1
                    if best is None or train_rank(record) > train_rank(best):
                        best = record
                model_path = output / f'frozen_{arm_index}_{spec}.joblib'
                joblib.dump(model, model_path)
                best['model_sha256'] = hashlib.sha256(model_path.read_bytes()).hexdigest()
                best['train_passed'] = research.gate(best['train'], 60, 5)
                best['fit_last_exit'] = max(outcomes[i]['exit_execution']['date'] for i in closed)
                frozen.append(best)
                diagnostics.append({'arm_index': arm_index, 'model': spec, 'folds': audit,
                                    'train': meta.score_diagnostics(scores, outcomes)})
                print(json.dumps({'stage': 'train', **best}, ensure_ascii=False), flush=True)
    # All sixteen thresholds/routes/models are now durable before any validation return.
    write_json(output / 'frozen_candidates.json', frozen)
    write_json(output / 'forward_fit_audit.json', diagnostics)
    reviews = []
    for arm_index, arm in enumerate(protocol['execution_arms']):
        strategy = ExecutionStrategy(stop_loss_pct=arm['stop'], take_profit_pct=arm['target'],
                                     max_holding_days=arm['holding_sessions'])
        outcomes = research.replay_samples(subsets['validation'], arm['entry'], strategy,
            windows['validation'][2], calendar, histories, indicators)
        outcomes = [corporate.attribute_cash_income(row, actions.get(row['symbol'], []), strategy.fee_rate)
                    for row in outcomes]
        for record in (r for r in frozen if r['arm_index'] == arm_index):
            model = joblib.load(output / f'frozen_{arm_index}_{record["model"]}.joblib')
            scores = model.predict_proba(matrices['validation'])[:, 1]
            indices = select(subsets['validation'], scores, record['threshold'], record['regime'],
                             record['daily_cap'], record['scope'])
            chosen = [outcomes[i] for i in indices]
            record['validation'] = metrics(chosen)
            record['numerically_qualified'] = record['train_passed'] and research.gate(record['validation'], 20, 3)
            actual, _ = research.non_overlapping(chosen)
            joblib.dump(actual, output / f'validation_trades_{arm_index}_{record["model"]}.joblib', compress=3)
            reviews.append({'arm_index': arm_index, 'model': record['model'],
                'diagnostics': meta.score_diagnostics(scores, outcomes),
                'baseline': metrics(outcomes)})
            print(json.dumps({'stage': 'validation', **record}, ensure_ascii=False), flush=True)
    result = {'status': 'await_input_audit' if any(r['numerically_qualified'] for r in frozen) else 'continue_research',
        'experiment_count': experiments, 'selection_passed_count': sum(r['numerically_qualified'] for r in frozen),
        'candidates': frozen, 'validation_diagnostics': reviews, 'input_quality': quality,
        'holdout_opened': False, 'production_activated': False,
        'missing_information': 'No full dated historical news corpus; no causal news attribution inferred. Filing/status audit required.'}
    write_json(output / 'result.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset-cache', type=Path, required=True)
    parser.add_argument('--protocol', type=Path, required=True)
    parser.add_argument('--leaderboard-dir', type=Path, required=True)
    parser.add_argument('--raw-history-dir', type=Path, required=True)
    parser.add_argument('--actions', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('Use a fresh directory, preserving earlier experiments')
    args.output_dir.mkdir(parents=True)
    source_paths = [Path(__file__), *[Path(m.__file__) for m in (research, meta, inputs, corporate)],
                    Path(research.simulate_trade.__code__.co_filename)]
    protocol = json.loads(args.protocol.read_text())
    protocol.update(models=MODELS, thresholds=THRESHOLDS, scopes=SCOPES, regimes=REGIMES, daily_caps=CAPS,
        features=[*meta.FEATURES, *EXTRA_FEATURES], purge_sessions=5,
        selection='One train-only winner per arm/model; freeze all before validation; final holdout never evaluated',
        dataset_sha256=hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest(),
        source_hashes={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths})
    write_json(args.output_dir / 'protocol_pre_evaluation.json', protocol)
    for path in source_paths:
        (args.output_dir / path.name).write_bytes(path.read_bytes())
    cached = joblib.load(args.dataset_cache)
    for path, expected in cached['sources'].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Cached dataset source changed: {path}')
    dataset = cached['dataset']
    feature_audit = inputs.augment_samples(dataset[0], args.raw_history_dir,
        inputs.load_leaderboard(args.leaderboard_dir, dataset[3]))
    write_json(args.output_dir / 'feature_coverage.json', feature_audit)
    print(json.dumps(feature_audit, ensure_ascii=False), flush=True)
    actions = corporate.action_records(pd.read_csv(args.actions, dtype={'SECURITY_CODE': str}))
    result = run(dataset, protocol, actions, args.output_dir)
    print(json.dumps({k: result[k] for k in ('status', 'experiment_count', 'selection_passed_count', 'holdout_opened')},
                     ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
