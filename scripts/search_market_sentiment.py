"""Test name/price signals when the preceding limit-up cohort is still profitable."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
from search_confirmed_events import EXITS
from app.services import recommendation_trade_execution as execution


SIGNALS = ('name_leader', 'name_follower', 'first_limit_up', 'strong_breakout',
           'name_limit_leader', 'name_first_limit', 'name_breakout_leader')
REGIMES = ('all', 'uptrend', 'profit_effect', 'orderly_heat', 'profit_recovery')


def daily_speculation(indicators, names):
    daily = defaultdict(dict)
    for code, rows in indicators.items():
        for day, row in rows.items():
            daily[day][code] = row
    result, previous_up = {}, set()
    previous_median = float('nan')
    for day, rows in sorted(daily.items()):
        limit_up, limit_down, touched = set(), 0, 0
        cohort = []
        for code, row in rows.items():
            if row['成交量'] <= 0:
                continue
            if code in previous_up and np.isfinite(research.finite(row.get('r1'))):
                cohort.append(float(row['r1']))
            previous = research.finite(row.get('昨收'), 0)
            rule = execution.price_limit_rule(code, names.get(code, ''), day)
            if previous <= 0 or not rule.rule_known:
                continue
            upper = execution.daily_limit_price(previous, rule.limit_pct, direction='up')
            lower = execution.daily_limit_price(previous, rule.limit_pct, direction='down')
            # Exact ticks avoid interpreting an ex-rights jump as a normal limit-up.
            if abs(row['收盘'] - upper) < .005:
                limit_up.add(code)
            if abs(row['收盘'] - lower) < .005:
                limit_down += 1
            if row['最高'] >= upper - .005:
                touched += 1
        median = float(np.median(cohort)) if cohort else float('nan')
        result[day] = {'limit_up_count': len(limit_up), 'limit_down_count': limit_down,
                       'failed_limit_share': (touched - len(limit_up)) / touched if touched else float('nan'),
                       'previous_limit_count': len(previous_up),
                       'previous_limit_coverage': len(cohort) / len(previous_up) if previous_up else 0,
                       'previous_limit_median': median,
                       'previous_limit_breadth': sum(x > 0 for x in cohort) / len(previous_up) if previous_up else 0,
                       'previous_profit_median': previous_median, 'limit_up_codes': limit_up}
        previous_up, previous_median = limit_up, median
    return result


def sentiment_matches(features, regime):
    profitable = (features.get('previous_limit_count', 0) >= 10
                  and features.get('previous_limit_coverage', 0) >= .9
                  and features.get('previous_limit_median', float('nan')) >= 1
                  and features.get('previous_limit_breadth', 0) >= .6)
    if regime == 'profit_effect':
        return profitable
    if regime == 'orderly_heat':
        return profitable and features.get('failed_limit_share', 1) <= .35 and features.get('limit_down_count', 99) <= 5
    if regime == 'profit_recovery':
        return profitable and features.get('previous_profit_median', float('nan')) <= 0
    raise ValueError(regime)


def attach_sentiment(samples, daily):
    for sample in samples:
        f = sample['features']
        day = daily.get(sample['report_date'], {})
        f.update({key: value for key, value in day.items() if key != 'limit_up_codes'})
        if 'name_leader' not in f['events']:
            continue
        score = f['events']['name_leader']
        if sample['symbol'] in day.get('limit_up_codes', set()):
            f['events']['name_limit_leader'] = score
        if 'first_limit_up' in f['events']:
            f['events']['name_first_limit'] = score
        if f['close'] > f['prior_high20']:
            f['events']['name_breakout_leader'] = score


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset-cache', type=Path, required=True)
    parser.add_argument('--universe', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required; do not overwrite an experiment')
    cached = joblib.load(args.dataset_cache)
    for path, expected in cached['sources'].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Dataset builder changed after cache creation: {path}')
    dataset = cached['dataset']
    universe = pd.read_csv(args.universe, dtype={'代码': str})
    names = dict(zip(universe['代码'], universe['名称']))
    daily = daily_speculation(dataset[2], names)
    attach_sentiment(dataset[0], daily)
    args.output_dir.mkdir(parents=True)
    sources = (Path(__file__), Path(events.__file__), Path(research.__file__),
               Path(execution.__file__), Path(__file__).with_name('search_confirmed_events.py'))
    protocol = {'windows': research.WINDOWS, 'signals': SIGNALS, 'regimes': REGIMES,
                'cohort': 'Select all prior-session limit-up stocks before observing current-session returns',
                'entry': 'Next-session orders only, including sentiment known at the signal close',
                'source_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'dataset_sha256': hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest(),
                'universe_sha256': hashlib.sha256(args.universe.read_bytes()).hexdigest(),
                'limitations': ['Same historical vintage and candidate caps as round 5',
                               'Daily upper-limit touches proxy failed seals; not intraday queue evidence',
                               'Historical name/ST changes and corporate actions still require final audit',
                               'Selection validation has already been used; final holdout remains single-use']}
    (args.output_dir / 'sentiment_protocol.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for path in sources:
        (args.output_dir / path.name).write_text(path.read_text())
    original_regime = research.regime_matches
    research.regime_matches = lambda f, key: (original_regime(f, key) if key in ('all', 'uptrend')
                                             else sentiment_matches(f, key))
    research.selected_indices = events.event_indices
    research.SIGNALS, research.REGIMES = SIGNALS, REGIMES
    research.ENTRIES, research.DAILY_CAPS, research.EXITS = ('discount_1pct', 'gap_3pct', 'wait_reversal'), (10, 20), EXITS
    print(json.dumps({'samples': len(dataset[0]), 'sentiment_dates': len(daily)}), flush=True)
    result = research.search(dataset, args.output_dir)
    print(json.dumps({key: result[key] for key in ('status', 'experiment_count', 'selection_passed_count', 'holdout_opened')}), flush=True)


if __name__ == '__main__':
    main()
