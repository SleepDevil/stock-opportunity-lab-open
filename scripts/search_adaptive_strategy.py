"""Compare fixed experts with causal market-state routing and an abstaining selector."""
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
import search_market_events as events
import search_market_sentiment as sentiment
import quality_rebound_features as quality
from app.services import recommendation_trade_execution as execution


FAMILIES = ('quality_sector_rebound', 'oversold_trend', 'quiet_pullback',
            'strong_breakout', 'first_limit_up', 'name_leader')
STATE_FAMILIES = {'panic': (), 'risk_off': (),
                  'recovery': ('quality_sector_rebound', 'oversold_trend'),
                  'range': ('quality_sector_rebound', 'oversold_trend'),
                  'trend': ('quiet_pullback', 'strong_breakout'),
                  'speculation': ('first_limit_up', 'name_leader')}
FIXED_ROUTES = {
    'defensive': {'recovery': 'quality_sector_rebound', 'range': 'oversold_trend',
                  'trend': 'quiet_pullback', 'speculation': 'first_limit_up'},
    'momentum': {'recovery': 'quality_sector_rebound', 'trend': 'strong_breakout', 'speculation': 'name_leader'},
}
EXITS = tuple(execution.ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=take, max_holding_days=5)
              for stop, take in ((.025, .05), (.035, .08)))
DIVIDEND_EXITS = tuple(execution.ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=take, max_holding_days=10)
                       for stop, take in ((.015, .03), (.025, .05)))
ENTRIES = ('discount_1pct', 'wait_reversal')
EXPERT_LEVELS = {'balanced': (55, 1.2), 'strict': (70, 1.5), 'target': (80, 1.5)}


def market_state(f):
    r1, r3, r5 = (research.finite(f.get(key)) for key in ('index_r1', 'index_r3', 'index_r5'))
    breadth = research.finite(f.get('market_breadth'))
    if (r1 <= -1.5 and breadth < .2) or (r3 < -4 and breadth < .35):
        return 'panic'
    if r5 < 0 and r1 > 0 and breadth >= .6:
        return 'recovery'
    if sentiment.sentiment_matches(f, 'orderly_heat') and r1 > -1:
        return 'speculation'
    if f.get('index_above_ma20') and r5 > 0 and research.finite(f.get('market_breadth_ma5')) >= .5:
        return 'trend'
    if research.finite(f.get('index_r20')) > -3 and r1 > -1:
        return 'range'
    return 'risk_off'


def merge_samples(original, additions):
    merged = {s['id']: s for s in original}
    for sample in additions:
        if sample['id'] not in merged:
            merged[sample['id']] = sample
            continue
        old = merged[sample['id']]
        f = {**old['features'], **sample['features']}
        f['events'] = {**old['features']['events'], **sample['features']['events']}
        merged[sample['id']] = {**old, 'features': f, 'raw': {**old['raw'], **sample['raw']}}
    return sorted(merged.values(), key=lambda s: (s['report_date'], s['symbol']))


def expert_id(family, entry, risk):
    return f'{family}:{entry}:{risk}'


def build_bank(subset, states, cap, cutoff, dataset, *, outcome_adjuster=None):
    _, histories, indicators, calendar, _ = dataset
    bank = {}
    for family in FAMILIES:
        selected = events.event_indices(subset, family, 'all', cap)
        rows = [subset[i] for i in selected]
        exits = DIVIDEND_EXITS if family.startswith('dividend_') else EXITS
        for entry, risk in itertools.product(ENTRIES, range(len(exits))):
            key = expert_id(family, entry, risk)
            outcomes = research.replay_samples(rows, entry, exits[risk], cutoff, calendar, histories, indicators)
            if outcome_adjuster is not None:
                outcomes = [outcome_adjuster(row, exits[risk]) for row in outcomes]
            for outcome in outcomes:
                outcome['expert'] = key
                outcome['market_state'] = states[outcome['report_date']]
            bank[key] = {'family': family, 'entry': entry, 'exit': asdict(exits[risk]), 'outcomes': outcomes}
    return bank


def history_as_of(outcomes, day, session_index):
    rows = []
    for row in outcomes:
        if session_index[row['report_date']] + research.MATURITY >= session_index[day]:
            continue
        if row['status'] == 'closed' and row['exit_execution']['date'] >= day:
            # An unresolved old loss must not disappear from expert selection.
            rows.append({**row, 'status': 'open', 'net_return_pct': None, 'exit_execution': None})
        else:
            rows.append(row)
    return rows


def choose_expert(bank, state, day, session_index, *, recent_sessions=None, min_win=55, min_payoff=1.2):
    allowed = STATE_FAMILIES[state]
    if not allowed:
        return {'expert': None, 'reason': 'cash_for_market_state'}
    history = {key: history_as_of(value['outcomes'], day, session_index)
               for key, value in bank.items() if value['family'] in allowed}
    if recent_sessions is not None:
        if recent_sessions < research.MATURITY + 1:
            raise ValueError('Recent history must exceed the label purge')
        history = {key: [row for row in rows if session_index[row['report_date']] >= session_index[day] - recent_sessions
                        or row['status'] == 'open'] for key, rows in history.items()}
    for scope, minimum, minimum_days in (('same_state', 20, 3), ('family_fallback', 60, 5)):
        choices = []
        for key, all_rows in history.items():
            rows = [r for r in all_rows if r['market_state'] == state] if scope == 'same_state' else all_rows
            metrics = research.metrics_for(rows)
            if (metrics['closed_count'] < minimum or metrics['entry_days'] < minimum_days or metrics['open_count']
                    or research.finite(metrics['realized_win_rate_pct'], 0) < min_win
                    or research.finite(metrics['payoff_ratio'], 0) < min_payoff
                    or research.finite(metrics['expectancy_pct'], -1) <= 0):
                continue
            choices.append({'expert': key, 'reason': scope, 'fit_metrics': metrics,
                            'fit_last_exit': max(r['exit_execution']['date'] for r in rows if r['status'] == 'closed')})
        if choices:
            return max(choices, key=lambda c: (c['fit_metrics']['win_rate_lower_95_pct'],
                                               c['fit_metrics']['expectancy_pct'], c['expert']))
    return {'expert': None, 'reason': 'insufficient_profitable_history'}


def evaluate_policy(policy, dates, states, bank, train_bank, session_index, frozen=None):
    by_day = {key: {} for key in bank}
    for key, expert in bank.items():
        for row in expert['outcomes']:
            by_day[key].setdefault(row['report_date'], []).append(row)
    outcomes, decisions = [], []
    for day in dates:
        state = states[day]
        if policy['mode'] == 'learned':
            min_win, min_payoff = EXPERT_LEVELS[policy.get('evidence_level', 'balanced')]
            decision = frozen[state] if frozen is not None else choose_expert(train_bank, state, day, session_index,
                                                                             min_win=min_win, min_payoff=min_payoff)
        else:
            family = FIXED_ROUTES[policy['mode']].get(state)
            decision = {'expert': expert_id(family, policy['entry'], policy['risk']) if family else None,
                        'reason': 'predeclared_state_mapping' if family else 'cash_for_market_state'}
        key = decision['expert']
        selected = by_day[key].get(day, []) if key else []
        outcomes.extend(selected)
        decisions.append({'date': day, 'state': state, **decision, 'submitted_candidates': len(selected)})
    actual, _ = research.non_overlapping(outcomes)
    return {'metrics': research.metrics_for(outcomes), 'decisions': decisions, 'trades': actual,
            'by_state': {state: research.metrics_for([row for row in actual if row['market_state'] == state])
                         for state in STATE_FAMILIES}}


def run(dataset, output_dir, *, outcome_adjuster=None):
    samples, _, _, calendar, _ = dataset
    subsets = {window: research.subset_for_window(samples, calendar, window) for window in ('train', 'validation')}
    states = {s['report_date']: market_state(s['features']) for s in samples}
    dates = {window: sorted({s['report_date'] for s in rows}) for window, rows in subsets.items()}
    session_index = {day: i for i, day in enumerate(calendar)}
    policies = [{'mode': mode, 'entry': entry, 'risk': risk, 'daily_cap': cap}
                for mode, entry, risk, cap in itertools.product(FIXED_ROUTES, ENTRIES, range(len(EXITS)), (10, 20))]
    policies += [{'mode': 'learned', 'daily_cap': cap, 'evidence_level': level}
                 for cap, level in itertools.product((10, 20), EXPERT_LEVELS)]
    train_banks = {cap: build_bank(subsets['train'], states, cap, research.WINDOWS['train'][2], dataset, outcome_adjuster=outcome_adjuster) for cap in (10, 20)}
    frozen = {f'{cap}:{level}': {state: choose_expert(train_banks[cap], state, dates['validation'][0], session_index,
                                                    min_win=thresholds[0], min_payoff=thresholds[1])
                               for state in STATE_FAMILIES}
              for cap, (level, thresholds) in itertools.product((10, 20), EXPERT_LEVELS.items())}
    (output_dir / 'frozen_validation_mapping.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + '\n')
    validation_banks = {cap: build_bank(subsets['validation'], states, cap, research.WINDOWS['validation'][2], dataset, outcome_adjuster=outcome_adjuster)
                        for cap in (10, 20)}
    baselines = [{'daily_cap': cap, 'expert': key,
                  'train': research.metrics_for(expert['outcomes']),
                  'validation': research.metrics_for(validation_banks[cap][key]['outcomes'])}
                 for cap, bank in train_banks.items() for key, expert in bank.items()]
    (output_dir / 'fixed_expert_baselines.json').write_text(json.dumps(baselines, ensure_ascii=False, indent=2) + '\n')
    results = []
    with (output_dir / 'experiments.jsonl').open('w') as log:
        for i, policy in enumerate(policies):
            cap = policy['daily_cap']
            evaluations = {window: evaluate_policy(policy, dates[window], states, bank, train_banks[cap], session_index,
                                                   frozen[f'{cap}:{policy.get("evidence_level", "balanced")}']
                                                   if window == 'validation' and policy['mode'] == 'learned' else None)
                           for window, bank in (('train', train_banks[cap]), ('validation', validation_banks[cap]))}
            record = {'policy_id': i, 'policy': policy, **{w: e['metrics'] for w, e in evaluations.items()}}
            record['corporate_action_audit_count'] = sum(row.get('corporate_action_audit_count',0)
                                                         for value in evaluations.values() for row in value['trades'])
            record['selection_passed'] = research.gate(record['train'], 60, 5) and research.gate(record['validation'], 20, 3)
            record['selection_passed'] = record['selection_passed'] and record['corporate_action_audit_count'] == 0
            results.append(record)
            log.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
            (output_dir / f'policy_{i:02}.json').write_text(json.dumps(evaluations, ensure_ascii=False, allow_nan=False) + '\n')
            print(json.dumps(record, ensure_ascii=False), flush=True)
    selected = max((r for r in results if r['selection_passed']), key=research.candidate_score, default=None)
    report = {'status': 'pending_input_audit' if selected else 'continue_research', 'selected': selected,
              'experiment_count': len(results), 'fixed_expert_count': len(baselines),
              'selection_passed_count': sum(r['selection_passed'] for r in results),
              'best_diagnostics': sorted(results, key=research.candidate_score, reverse=True)[:5],
              'holdout_opened': False, 'production_activated': False,
              'input_audit_required': 'Verify original financial filings, superseded versions and historical industry membership before final holdout'}
    for name in ('selection.json', 'result.json'):
        (output_dir / name).write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset-cache', type=Path, required=True)
    parser.add_argument('--quality-cache', type=Path, required=True)
    parser.add_argument('--universe', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required')
    cached, extra = joblib.load(args.dataset_cache), joblib.load(args.quality_cache)
    for path, expected in {**cached['sources'], **extra['audit']['sources']}.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Cached dataset source changed: {path}')
    dataset = list(cached['dataset'])
    dataset[0] = merge_samples(dataset[0], extra['samples'])
    universe = pd.read_csv(args.universe, dtype={'代码': str})
    sentiment.attach_sentiment(dataset[0], sentiment.daily_speculation(dataset[2], dict(zip(universe['代码'], universe['名称']))))
    args.output_dir.mkdir(parents=True)
    sources = (Path(__file__), Path(research.__file__), Path(events.__file__), Path(sentiment.__file__),
               Path(quality.__file__), Path(execution.__file__))
    protocol = {'windows': research.WINDOWS, 'families': FAMILIES, 'state_families': STATE_FAMILIES,
                'expert_levels': EXPERT_LEVELS,
                'fixed_routes': FIXED_ROUTES, 'entries': ENTRIES, 'exits': [asdict(x) for x in EXITS],
                'training': 'Expanding history, purge 8 sessions, no exit on/after decision date in fitting',
                'validation': 'Expert map saved before validation outcomes are computed',
                'source_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                 (args.dataset_cache, args.quality_cache, args.universe)},
                'quality_audit': extra['audit'], 'scope': 'Routing new entries; existing exits remain as planned'}
    (args.output_dir / 'protocol.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for path in sources:
        (args.output_dir / path.name).write_text(path.read_text())
    report = run(tuple(dataset), args.output_dir)
    print(json.dumps({k: report[k] for k in ('status', 'experiment_count', 'selection_passed_count', 'holdout_opened')}), flush=True)


if __name__ == '__main__':
    main()
