"""Rolling multi-input ranking and mature feedback, using observed windows only."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import itertools
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

import search_decision_feedback as decision
import search_adaptive_strategy as adaptive
import search_meta_strategy as meta
import search_strategy_goal as research
import decision_features as features
import corporate_action_research as corporate
from app.services.recommendation_trade_execution import ExecutionStrategy


ARMS = (1, 3, 5, 7)
CAPS = (3, 10, 20)
LEVELS = (55, 70, 80)
HISTORY = (40, 80, None)


def rolling_scores(x, samples, outcomes, calendar):
    scores = np.full(len(samples), np.nan)
    dates = sorted({s['report_date'] for s in samples})
    session = {d: i for i, d in enumerate(calendar)}
    folds = [*np.array_split([d for d in dates[12:] if d <= '20260630'], 6),
             *np.array_split([d for d in dates if '20260721' <= d <= '20260807'], 3)]
    audit = []
    for fold in folds:
        if not len(fold):
            continue
        start, end = str(fold[0]), str(fold[-1])
        train = [i for i in meta.closed_indices(outcomes) if session[start] - 80 <= session[samples[i]['report_date']]
                 and session[samples[i]['report_date']] + 5 < session[start]
                 and outcomes[i]['exit_execution']['date'] < start]
        test = [i for i, s in enumerate(samples) if start <= s['report_date'] <= end]
        if len(train) < 150 or len({outcomes[i]['net_return_pct'] > 0 for i in train}) < 2:
            continue
        model = meta.fit_model('tree_depth3', x, samples, outcomes, train)
        scores[test] = model.predict_proba(x[test])[:, 1]
        audit.append({'fit_count': len(train), 'fit_last_signal': max(samples[i]['report_date'] for i in train),
                      'fit_last_exit': max(outcomes[i]['exit_execution']['date'] for i in train),
                      'predict_first': start, 'predict_last': end})
    return scores, audit


def replay(dates, states, bank, sessions, recent, level):
    rows, decisions = [], []
    by_day = {key: {} for key in bank}
    for key, expert in bank.items():
        for row in expert['outcomes']:
            by_day[key].setdefault(row['report_date'], []).append(row)
    for day in dates:
        choice = adaptive.choose_expert(bank, states[day], day, sessions, recent_sessions=recent,
                                       min_win=level, min_payoff=1.5)
        chosen = by_day[choice['expert']].get(day, []) if choice['expert'] else []
        rows.extend(chosen)
        decisions.append({'date': day, 'state': states[day], **choice, 'submitted_count': len(chosen)})
    actual, _ = research.non_overlapping(rows)
    return {'metrics': decision.metrics(rows), 'decisions': decisions, 'trades': actual}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('dataset-cache', 'round19-dir', 'raw-history-dir', 'leaderboard-dir', 'actions', 'output-dir'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('Use a fresh research directory')
    args.output_dir.mkdir(parents=True)
    sources = [Path(__file__), *[Path(m.__file__) for m in (decision, adaptive, meta, research, features, corporate)]]
    protocol = {'arms': ARMS, 'daily_caps': CAPS, 'feedback_min_win_pct': LEVELS, 'feedback_min_payoff': 1.5,
        'feedback_sessions': HISTORY, 'model_fit_recent_sessions': 80, 'purge_sessions': 5,
        'model': 'tree_depth3', 'ranking': 'daily descending score, independent of absolute probability thresholds',
        'windows': {'train': ['20250421', '20260630', '20260720'], 'validation': ['20260721', '20260807', '20260819']},
        'validation': 'Previously observed window, diagnostic only; one training-selected policy frozen before replay',
        'holdout': 'Never evaluated or used for learning',
        'source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
        'dataset_sha256': hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest()}
    decision.write_json(args.output_dir / 'protocol_pre_evaluation.json', protocol)
    for p in sources:
        (args.output_dir / p.name).write_bytes(p.read_bytes())
    cached = joblib.load(args.dataset_cache)
    for p, expected in cached['sources'].items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Dataset source changed: {p}')
    dataset = cached['dataset']
    samples, histories, indicators, calendar, _ = dataset
    features.augment_samples(samples, args.raw_history_dir, features.load_leaderboard(args.leaderboard_dir, calendar))
    research.MATURITY = 5
    research.WINDOWS = {k: tuple(v) for k, v in protocol['windows'].items()}
    train = [s for s in research.subset_for_window(samples, calendar, 'train') if s['features'].get('liquid')]
    validation = [s for s in research.subset_for_window(samples, calendar, 'validation') if s['features'].get('liquid')]
    rows = train + validation
    states = {s['report_date']: adaptive.market_state(s['features']) for s in rows}
    sessions = {d: i for i, d in enumerate(calendar)}
    x, bank, audits = decision.matrix(rows), {}, []
    arms = json.loads((args.round19_dir / 'protocol_pre_evaluation.json').read_text())['execution_arms']
    # The existing selector now chooses among these model-ranked experts in each eligible state.
    adaptive.STATE_FAMILIES = {state: (() if state in ('panic', 'risk_off') else decision.SCOPES)
                               for state in ('panic', 'risk_off', 'recovery', 'speculation', 'trend', 'range')}
    for arm_index in ARMS:
        arm = arms[arm_index]
        strategy = ExecutionStrategy(stop_loss_pct=arm['stop'], take_profit_pct=arm['target'], max_holding_days=arm['holding_sessions'])
        outcomes = joblib.load(args.round19_dir / f'train_outcomes_{arm_index}.joblib')
        assert len(outcomes) == len(train)
        extra = research.replay_samples(validation, arm['entry'], strategy, '20260819', calendar, histories, indicators)
        actions = corporate.action_records(pd.read_csv(args.actions, dtype={'SECURITY_CODE': str}))
        outcomes += [corporate.attribute_cash_income(r, actions.get(r['symbol'], []), strategy.fee_rate) for r in extra]
        scores, audit = rolling_scores(x, rows, outcomes, calendar)
        audits.append({'arm_index': arm_index, 'fits': audit})
        for cap, scope in itertools.product(CAPS, decision.SCOPES):
            indices = decision.select(rows, scores, 0, 'all', cap, scope)
            selected = [{**outcomes[i], 'market_state': states[rows[i]['report_date']]} for i in indices]
            bank[f'{arm_index}:{cap}:{scope}'] = {'family': scope, 'entry': arm['entry'], 'exit': asdict(strategy), 'outcomes': selected}
        print(json.dumps({'arm_index': arm_index, 'fits': len(audit), 'experts': len(bank)}), flush=True)
    decision.write_json(args.output_dir / 'model_fit_audit.json', audits)
    experiments = []
    for recent, level in itertools.product(HISTORY, LEVELS):
        replayed = replay(sorted({s['report_date'] for s in train}), states, bank, sessions, recent, level)
        record = {'feedback_sessions': recent, 'min_past_win_pct': level, 'train': replayed['metrics']}
        record['train_passed'] = research.gate(record['train'], 60, 5)
        experiments.append(record)
        decision.write_json(args.output_dir / f'train_history{recent}_level{level}.json', replayed)
        print(json.dumps(record), flush=True)
    selected = max(experiments, key=decision.train_rank)
    decision.write_json(args.output_dir / 'frozen_feedback_policy.json', selected)
    validation_result = replay(sorted({s['report_date'] for s in validation}), states, bank, sessions,
                               selected['feedback_sessions'], selected['min_past_win_pct'])
    decision.write_json(args.output_dir / 'validation_replay.json', validation_result)
    selected['validation'] = validation_result['metrics']
    result = {'status': 'await_input_audit' if selected['train_passed'] and research.gate(selected['validation'], 20, 3)
              else 'continue_research', 'selected': selected, 'experiments': experiments,
              'holdout_opened': False, 'production_activated': False, 'validation_is_diagnostic': True}
    decision.write_json(args.output_dir / 'result.json', result)
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
