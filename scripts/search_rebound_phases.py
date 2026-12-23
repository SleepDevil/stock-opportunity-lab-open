"""Separate low-volatility dips, exhausted selling and sector rebound confirmations."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

import joblib
import numpy as np
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
import quality_rebound_features as quality
import parse_industry_archive as industry_archive
from app.services import recommendation_trade_execution as execution


SIGNALS = ('quality_sector_rebound', 'low_vol_sector_rebound', 'quality_rsi_dip',
           'quality_dry_reversal', 'sector_recovery', 'quality_low_vol_dip')
EXITS = tuple(execution.ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=take, max_holding_days=5)
              for stop, take in ((.035, .025), (.025, .04), (.04, .06)))


def rebound_signals(row, financial, sector):
    if financial is None or not financial['financial_quality']:
        return {}
    scores = {}
    score = -row['r5'] + row['close_location'] * 10
    if quality.quality_rebound_event(row, financial, sector):
        scores['quality_sector_rebound'] = score
        if row['atr14_pct'] <= 4 and row['r20'] >= -20:
            scores['low_vol_sector_rebound'] = score
    if (row['above_ma60'] and row['rsi2'] <= 10 and row['r3'] <= -3
            and row['volume_ratio5'] <= 1.2 and row['atr14_pct'] <= 4):
        scores['quality_rsi_dip'] = 100 - row['rsi2'] - row['r3']
    if (-12 <= row['r5'] <= -5 and row['r20'] >= -20 and row['volume_ratio5'] <= .9
            and row['green'] and row['r1'] > 0 and row['close_location'] >= .7):
        scores['quality_dry_reversal'] = score
    if (sector and sector['sector_r5'] <= -3 and sector['sector_declining_share'] >= .6
            and sector['sector_r1'] > 0 and sector['sector_advancing_share'] >= .6
            and -15 <= row['r5'] <= -5 and row['r5'] >= sector['sector_r5'] - 5
            and 0 < row['r1'] <= 5 and row['green'] and row['close_location'] >= .7):
        scores['sector_recovery'] = score
    if (row['above_ma60'] and -8 <= row['r5'] <= -3 and row['atr14_pct'] <= 3.5
            and row['volume_ratio5'] <= 1.2 and row['close_location'] >= .6):
        scores['quality_low_vol_dip'] = score
    return scores


def build_phase_samples(dataset, records, universe, archives=None):
    markets = {s['report_date']: {key: s['features'].get(key) for key in
               ('index_r1', 'index_r3', 'index_r5', 'index_r20', 'index_above_ma20',
                'market_breadth', 'market_breadth_prev', 'market_breadth_ma5')} for s in dataset[0]}
    indicators = dataset[2]
    names = dict(zip(universe['代码'], universe['名称']))
    sectors, groups = {}, defaultdict(set)
    for code in names:
        annuals = [r for r in records.get(code, []) if r['report_period'] == '20251231']
        if not annuals:
            continue
        sector = annuals[0].get('PUBLISHNAME')
        if isinstance(sector, str) and sector and not any(word in sector for word in ('银行', '保险', '证券', '多元金融')):
            sectors[code] = sector
            groups[sector].add(code)
    result = []
    for day, market in sorted(markets.items()):
        if archives is not None:
            snapshot = industry_archive.classification_as_of(archives, day)
            sectors, groups = {}, defaultdict(set)
            for code in names:
                row = snapshot.get(code)
                if not row or row['行业代码'].startswith('J') or re.search(r'ST|退|^[NC]', row['名称']):
                    continue
                sectors[code] = row['行业代码']
                groups[row['行业代码']].add(code)
        sectors_today = quality.sector_snapshot(day, indicators, groups)
        for sector, stats in sectors_today.items():
            changes = [research.finite(indicators.get(code, {}).get(day, {}).get('r1')) for code in groups[sector]]
            changes = [x for x in changes if np.isfinite(x)]
            if len(changes) / len(groups[sector]) < .9:
                continue
            stats.update(sector_r1=float(np.median(changes)),
                         sector_advancing_share=sum(x > 0 for x in changes) / len(groups[sector]))
        bars = {code: row for code, rows in indicators.items() if (row := rows.get(day)) is not None
                and row['成交量'] > 0 and 3 <= row['收盘'] <= 300}
        liquidity = np.median([row['收盘'] * row['成交量'] for row in bars.values()]) if bars else float('inf')
        today = []
        for code, row in bars.items():
            if code not in sectors or row['收盘'] * row['成交量'] < liquidity:
                continue
            financial = quality.quality_as_of(records.get(code, []), day)
            sector = sectors_today.get(sectors[code])
            if sector and 'sector_r1' not in sector:
                sector = None
            signals = rebound_signals(row, financial, sector)
            if not signals:
                continue
            f = {key: research.finite(row.get(key)) for key in
                 ('r1', 'r3', 'r5', 'r20', 'r60', 'ma5', 'ma20', 'ma60', 'prior_high20',
                  'close_location', 'volume_ratio5', 'rsi2', 'atr14_pct')}
            f.update(market, **financial, **(sector or {}), close=float(row['收盘']), high=float(row['最高']),
                     above_ma20=bool(row['above_ma20']), above_ma60=bool(row['above_ma60']),
                     green=bool(row['green']), liquidity_proxy=float(row['收盘'] * row['成交量']),
                     liquid=True, events=signals)
            today.append({'id': f'{day}:{code}', 'report_date': day, 'symbol': code, 'name': names[code],
                          'board': execution.infer_board(code), 'features': f,
                          'raw': {'industry': sectors[code], 'requires_filing_and_industry_vintage_audit': True}})
            if archives is not None:
                today[-1]['name'] = snapshot[code]['名称']
                today[-1]['raw']['industry_publication'] = snapshot[code].get('分类公告日期')
        kept = {i for signal in SIGNALS for i in events.event_indices(today, signal, 'all', 20)}
        result.extend(today[i] for i in sorted(kept))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset-cache', type=Path, required=True)
    parser.add_argument('--fundamentals', type=Path, required=True)
    parser.add_argument('--universe', type=Path, required=True)
    parser.add_argument('--industry-archives', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required')
    cached = joblib.load(args.dataset_cache)
    for path, expected in cached['sources'].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Cached builder changed: {path}')
    dataset = list(cached['dataset'])
    args.output_dir.mkdir(parents=True)
    sources = (Path(__file__), Path(quality.__file__), Path(research.__file__), Path(events.__file__), Path(execution.__file__), Path(industry_archive.__file__))
    inputs = (args.dataset_cache, args.universe, *sorted(args.fundamentals.glob('*_vintage_members.csv')),
              *(sorted(args.industry_archives.glob('classification_*.csv')) if args.industry_archives else ()))
    protocol = {'windows': research.WINDOWS, 'signals': SIGNALS,
                'industry_source': 'Dated CAPCO classification; latest published archive before signal date' if args.industry_archives else 'Provider current industry labels; audit required',
                'source_hashes': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs},
                'limitations': ['Current financial versions and industry membership still need original filing audit',
                                'Selection window previously used; no quality rebound regime there is an absence of evidence',
                                'Only research candidates; never auto-promote a financial-vintage-dependent rule']}
    (args.output_dir / 'phase_protocol.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for path in sources:
        (args.output_dir / path.name).write_text(path.read_text())
    dataset[0] = build_phase_samples(dataset, quality.financial_records(args.fundamentals),
                                     pd.read_csv(args.universe, dtype={'代码': str}),
                                     industry_archive.load_classification_archives(args.industry_archives) if args.industry_archives else None)
    dataset[-1] = {**dataset[-1], 'phase_sample_count': len(dataset[0]), 'financial_vintage_audit_required': True}
    joblib.dump({'dataset': tuple(dataset), 'sources': protocol['source_hashes']}, args.output_dir / 'phase_dataset.joblib', compress=3)
    print(json.dumps({'samples': len(dataset[0]), 'days': len({s['report_date'] for s in dataset[0]})}), flush=True)
    research.SIGNALS, research.EXITS = SIGNALS, EXITS
    research.ENTRIES, research.REGIMES, research.DAILY_CAPS = ('next_open', 'discount_1pct', 'wait_reversal'), ('all', 'non_crash', 'uptrend', 'breadth_rebound'), (10, 20)
    research.selected_indices = events.event_indices
    # Financial-vintage evidence must be audited before opening the last holdout.
    original_gate = research.gate
    research.gate = lambda *args, **kwargs: False
    result = research.search(tuple(dataset), args.output_dir)
    rows = [json.loads(line) for line in (args.output_dir / 'experiments.jsonl').read_text().splitlines()]
    for row in rows:
        row['selection_passed'] = original_gate(row['train'], 60, 5) and original_gate(row['validation'], 20, 3)
    qualified = [row for row in rows if row['selection_passed']]
    result.update(status='pending_input_audit' if qualified else 'continue_research',
                  selected=max(qualified, key=research.candidate_score, default=None),
                  selection_passed_count=len(qualified), best_diagnostics=sorted(rows, key=research.candidate_score, reverse=True)[:20])
    result['input_audit_required'] = True
    (args.output_dir / 'experiments.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in rows))
    for name in ('selection.json', 'result.json'):
        (args.output_dir / name).write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    print(json.dumps({key: result[key] for key in ('status', 'experiment_count', 'selection_passed_count', 'holdout_opened')}), flush=True)


if __name__ == '__main__':
    main()
