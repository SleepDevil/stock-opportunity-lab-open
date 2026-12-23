"""Test dated earnings improvement alongside price, dividend and regime experts."""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
import search_adaptive_strategy as adaptive
import quality_rebound_features as quality
import parse_industry_archive as industry
import corporate_action_research as corporate


FAMILIES = ('earnings_drift', 'earnings_pullback', 'earnings_sector_rebound')


def earnings_as_of(rows, day, session_index):
    available = [r for r in rows if r['available_after'] < day and r['report_period'] <= day]
    if not available:
        return None
    latest = max(available, key=lambda r: (r['report_period'], r['available_after']))
    announced = [r for r in rows if r.get('announced_on', r['available_after']) < day and r['report_period'] <= day]
    if max(r['report_period'] for r in announced) > latest['report_period']:
        return None
    notice = latest.get('announced_on', latest['available_after'])
    # Revisions discovered much later are not a new earnings announcement.
    if (pd.Timestamp(latest['available_after']) - pd.Timestamp(notice)).days > 2:
        return None
    age = session_index[day] - np.searchsorted(list(session_index), notice, side='right') + 1
    if not 1 <= age <= 25:
        return None
    f = research.finite
    if not (f(latest.get('PARENT_NETPROFIT')) > 0 and f(latest.get('MGJYXJJE')) > 0
            and f(latest.get('YSTZ')) >= 10 and f(latest.get('SJLTZ')) >= 30):
        return None
    return {'earnings_age_sessions': int(age), 'earnings_announced_on': notice,
            'financial_available_after': latest['available_after'], 'financial_period': latest['report_period'],
            'latest_profit_growth': f(latest.get('SJLTZ')), 'latest_revenue_growth': f(latest.get('YSTZ')),
            'reported_cash_per_share': f(latest.get('MGJYXJJE'))}


def earnings_events(row, financial, sector):
    if financial is None or not row.get('adjustment_known', True):
        return {}
    score = min(financial['latest_profit_growth'], 100) + min(financial['latest_revenue_growth'], 50)
    result = {}
    if (financial['earnings_age_sessions'] <= 15 and row['above_ma20']
            and -10 <= row['r20'] <= 20 and 0 < row['r1'] <= 5
            and row['close_location'] >= .65 and .8 <= row['volume_ratio5'] <= 2.5):
        result['earnings_drift'] = score + row['close_location'] * 10
    if (row['above_ma60'] and -8 <= row['r5'] <= -2 and 0 < row['r1'] <= 4
            and row['green'] and row['volume_ratio5'] <= 1.2 and row['close_location'] >= .6):
        result['earnings_pullback'] = score - row['r5']
    if (sector and sector['sector_r5'] <= -3 and sector['sector_declining_share'] >= .6
            and -15 <= row['r5'] <= -5 and row['r5'] >= sector['sector_r5'] - 5
            and 0 < row['r1'] <= 5 and row['green'] and row['close_location'] >= .7):
        result['earnings_sector_rebound'] = score - row['r5']
    return result


def build_earnings_samples(dataset, records, archives):
    samples, _, indicators, calendar, _ = dataset
    market_keys = ('index_r1', 'index_r3', 'index_r5', 'index_r20', 'index_above_ma20',
                   'market_breadth', 'market_breadth_prev', 'market_breadth_ma5',
                   'previous_limit_count', 'previous_limit_coverage', 'previous_limit_median',
                   'previous_limit_breadth', 'previous_profit_median', 'limit_down_count', 'failed_limit_share')
    markets = {s['report_date']: {k: s['features'][k] for k in market_keys if k in s['features']
                                and s['features'][k] is not None
                                and (not isinstance(s['features'][k], float) or np.isfinite(s['features'][k]))}
               for s in samples}
    session_index = {day: i for i, day in enumerate(calendar)}
    results = []
    for day, market in sorted(markets.items()):
        # The original final holdout and unassigned August dates remain unused.
        if not (research.WINDOWS['train'][0] <= day <= research.WINDOWS['train'][1]
                or research.WINDOWS['validation'][0] <= day <= research.WINDOWS['validation'][1]):
            continue
        snapshot = industry.classification_as_of(archives, day)
        groups = {}
        for code, member in snapshot.items():
            if code in indicators and not member['行业代码'].startswith('J') and not any(x in member['名称'] for x in ('ST', '退')):
                groups.setdefault(member['行业代码'], set()).add(code)
        sectors = quality.sector_snapshot(day, indicators, groups)
        bars = {code: rows[day] for code, rows in indicators.items() if day in rows
                and rows[day]['成交量'] > 0 and 3 <= rows[day]['收盘'] <= 300}
        liquidity = np.median([r['收盘'] * r['成交量'] for r in bars.values()]) if bars else float('inf')
        today = []
        for code, row in bars.items():
            member = snapshot.get(code)
            if member is None or any(x in member['名称'] for x in ('ST', '退')) or row['收盘'] * row['成交量'] < liquidity:
                continue
            financial = earnings_as_of(records.get(code, []), day, session_index)
            sector = sectors.get(member['行业代码'])
            signals = earnings_events(row, financial, sector)
            if not signals:
                continue
            keys = ('r1', 'r3', 'r5', 'r20', 'r60', 'ma5', 'ma20', 'ma60', 'prior_high20',
                    'close_location', 'volume_ratio5', 'rsi2', 'atr14_pct', 'observed_cash_yield_pct')
            f = {k: research.finite(row.get(k)) for k in keys}
            f.update(market, **financial, **(sector or {}), close=float(row['收盘']), high=float(row['最高']),
                     above_ma20=bool(row['above_ma20']), above_ma60=bool(row['above_ma60']), green=bool(row['green']),
                     adjustment_known=bool(row.get('adjustment_known', True)),
                     liquidity_proxy=float(row['收盘'] * row['成交量']), liquid=True, events=signals)
            today.append({'id': f'{day}:{code}', 'report_date': day, 'symbol': code, 'name': member['名称'],
                          'board': adaptive.execution.infer_board(code), 'features': f,
                          'raw': {'industry': member['行业代码'], 'classification_publication': member['分类公告日期'],
                                  'requires_original_filing_audit': True}})
        kept = {i for family in FAMILIES for i in events.event_indices(today, family, 'all', 20)}
        results.extend(today[i] for i in sorted(kept))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('dataset-cache', 'fundamentals', 'industry-archives', 'actions', 'output-dir'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh experiment directory is required')
    cached = joblib.load(args.dataset_cache)
    for path, expected in cached['sources'].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Dataset source changed: {path}')
    research.WINDOWS = {**research.WINDOWS, 'train': ('20250421', '20260630', '20260720'),
                       'validation': ('20260721', '20260807', '20260819')}
    research.MATURITY = 13
    adaptive.FAMILIES = (*adaptive.FAMILIES, 'dividend_pullback', 'dividend_rebound', *FAMILIES)
    adaptive.STATE_FAMILIES = {**adaptive.STATE_FAMILIES,
        'recovery': (*adaptive.STATE_FAMILIES['recovery'], 'dividend_rebound', 'earnings_sector_rebound', 'earnings_pullback'),
        'range': (*adaptive.STATE_FAMILIES['range'], 'dividend_rebound', 'dividend_pullback', 'earnings_pullback'),
        'trend': (*adaptive.STATE_FAMILIES['trend'], 'dividend_pullback', 'earnings_drift', 'earnings_pullback'),
        'speculation': (*adaptive.STATE_FAMILIES['speculation'], 'earnings_drift')}
    adaptive.FIXED_ROUTES = {**adaptive.FIXED_ROUTES,
        'dividend': {'recovery': 'dividend_rebound', 'range': 'dividend_pullback', 'trend': 'dividend_pullback', 'speculation': 'first_limit_up'},
        'earnings': {'recovery': 'earnings_sector_rebound', 'range': 'earnings_pullback', 'trend': 'earnings_drift', 'speculation': 'earnings_drift'}}
    args.output_dir.mkdir(parents=True)
    sources = [Path(__file__), *[Path(m.__file__) for m in (research, events, adaptive, quality, industry, corporate, adaptive.execution)]]
    inputs = [args.dataset_cache, args.actions, *sorted(args.fundamentals.glob('*_vintage_members.csv')),
              *sorted(args.industry_archives.glob('classification_*.csv'))]
    protocol = {'windows': research.WINDOWS, 'purge_sessions': 13, 'families': adaptive.FAMILIES,
                'states': adaptive.STATE_FAMILIES, 'routes': adaptive.FIXED_ROUTES, 'holding_arms': [5, 10],
                'earnings': 'Latest already available report: positive profit/cash, revenue growth >=10%, profit growth >=30%; original announcement within25 sessions; available version no more than2 calendar days after notice',
                'ranking': 'Growth capped at100/50 to limit tiny-base outliers; public dated membership and actual liquidity proxy',
                'audit': 'Provider growth is not analyst surprise; original filings, status and corporate actions require promotion audit',
                'validation': 'Previously observed selection period, not a new independent holdout',
                'source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}}
    (args.output_dir / 'protocol_pre_evaluation.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for p in sources:
        (args.output_dir / p.name).write_text(p.read_text())
    dataset = list(cached['dataset'])
    added = build_earnings_samples(dataset, quality.financial_records(args.fundamentals), industry.load_classification_archives(args.industry_archives))
    dataset[0] = adaptive.merge_samples(dataset[0], added)
    (args.output_dir / 'earnings_samples.json').write_text(json.dumps(added, ensure_ascii=False, allow_nan=False) + '\n')
    print(json.dumps({'earnings_candidates': len(added), 'days': len({s['report_date'] for s in added})}), flush=True)
    actions = corporate.action_records(pd.read_csv(args.actions, dtype={'SECURITY_CODE': str}))
    adjuster = lambda row, strategy: corporate.attribute_cash_income(row, actions.get(row['symbol'], []), strategy.fee_rate)
    exits = adaptive.EXITS
    results = []
    for hold in (5, 10):
        adaptive.EXITS = tuple(replace(s, max_holding_days=hold) for s in exits)
        destination = args.output_dir / f'hold_{hold}'
        destination.mkdir()
        results.append(adaptive.run(tuple(dataset), destination, outcome_adjuster=adjuster))
    result = {'status': 'pending_input_audit' if any(r['selection_passed_count'] for r in results) else 'continue_research',
              'experiment_count': sum(r['experiment_count'] for r in results),
              'selection_passed_count': sum(r['selection_passed_count'] for r in results),
              'earnings_candidates': len(added), 'holdout_opened': False, 'production_activated': False}
    (args.output_dir / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
