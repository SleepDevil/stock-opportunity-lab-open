"""Re-select experts from mature feedback while excluding the untouched holdout signals."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import joblib
import pandas as pd

import search_strategy_goal as research
import search_adaptive_strategy as adaptive
import search_market_sentiment as sentiment


def allowed_learning_samples(samples, calendar):
    start, end, _ = research.WINDOWS['holdout']
    prior = [*research.subset_for_window(samples, calendar, 'train'),
             *research.subset_for_window(samples, calendar, 'validation')]
    recent = research.subset_for_window(samples, calendar, 'recent_observed')
    allowed = {s['id']: s for s in [*prior, *recent] if not start <= s['report_date'] <= end}
    return sorted(allowed.values(), key=lambda s: (s['report_date'], s['symbol']))


def online_replay(dates, states, bank, session_index, recent_sessions=None):
    decisions, outcomes = [], []
    by_day = {}
    for key, expert in bank.items():
        by_day[key] = {}
        for row in expert['outcomes']:
            by_day[key].setdefault(row['report_date'], []).append(row)
    for day in dates:
        decision = adaptive.choose_expert(bank, states[day], day, session_index, recent_sessions=recent_sessions)
        key = decision['expert']
        selected = by_day[key].get(day, []) if key else []
        outcomes.extend(selected)
        decisions.append({'date': day, 'state': states[day], **decision, 'submitted_candidates': len(selected)})
    actual, _ = research.non_overlapping(outcomes)
    return {'metrics': research.metrics_for(outcomes), 'decisions': decisions, 'trades': actual,
            'by_state': {state: research.metrics_for([r for r in actual if r['market_state'] == state])
                         for state in adaptive.STATE_FAMILIES}}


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
            raise ValueError(f'Dataset source changed: {path}')
    dataset = list(cached['dataset'])
    dataset[0] = adaptive.merge_samples(dataset[0], extra['samples'])
    u = pd.read_csv(args.universe, dtype={'代码': str})
    sentiment.attach_sentiment(dataset[0], sentiment.daily_speculation(dataset[2], dict(zip(u['代码'], u['名称']))))
    sources = (Path(__file__), Path(adaptive.__file__), Path(research.__file__), Path(sentiment.__file__))
    args.output_dir.mkdir(parents=True)
    protocol = {'windows': research.WINDOWS, 'evaluation': 'Previously observed recent period diagnostic only',
                'feedback': 'Select at signal close from exited past trades, purge 8 sessions; replay fees and T+1 unchanged',
                'excluded_feedback': 'All holdout signal dates, plus the other August signals not in original training/selection',
                'recent_history_sessions': [None, 20, 40], 'daily_caps': [10, 20],
                'quality_audit': extra['audit'],
                'source_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                                 (args.dataset_cache, args.quality_cache, args.universe)}}
    (args.output_dir / 'protocol_pre_evaluation.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for path in sources:
        (args.output_dir / path.name).write_text(path.read_text())
    recent = research.subset_for_window(dataset[0], dataset[3], 'recent_observed')
    dates = sorted({s['report_date'] for s in recent})
    states = {s['report_date']: adaptive.market_state(s['features']) for s in dataset[0]}
    session_index = {day: i for i, day in enumerate(dataset[3])}
    samples = allowed_learning_samples(dataset[0], dataset[3])
    summaries = []
    for cap in (10, 20):
        bank = adaptive.build_bank(samples, states, cap, research.WINDOWS['recent_observed'][2], dataset)
        for recent_sessions in (None, 20, 40):
            result = online_replay(dates, states, bank, session_index, recent_sessions)
            record = {'daily_cap': cap, 'recent_sessions': recent_sessions, 'metrics': result['metrics']}
            summaries.append(record)
            name = f'cap{cap}_history{recent_sessions or "expanding"}.json'
            (args.output_dir / name).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n')
            print(json.dumps(record, ensure_ascii=False), flush=True)
    report = {'status': 'diagnostic_only', 'holdout_opened': False, 'production_activated': False, 'results': summaries}
    (args.output_dir / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()
