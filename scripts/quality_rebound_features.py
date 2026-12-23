"""Exploratory quality/sector-rebound features from dated financial vintages."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

import search_strategy_goal as research
from app.services.recommendation_trade_execution import infer_board


def financial_records(directory):
    records = defaultdict(list)
    for path in sorted(Path(directory).glob('*_vintage_members.csv')):
        frame = pd.read_csv(path, dtype={'SECURITY_CODE': str})
        for row in frame.to_dict('records'):
            dates = [pd.to_datetime(row.get(key), errors='coerce') for key in ('NOTICE_DATE', 'UPDATE_DATE', 'EITIME')]
            report = pd.to_datetime(row.get('REPORTDATE'), errors='coerce')
            if pd.isna(report) or any(pd.isna(date) for date in dates) or report.normalize() > dates[0].normalize():
                continue
            row['available_after'] = max(dates).strftime('%Y%m%d')
            row['announced_on'] = dates[0].strftime('%Y%m%d')
            row['report_period'] = report.strftime('%Y%m%d')
            records[row['SECURITY_CODE']].append(row)
    return records


def quality_as_of(rows, day):
    # Date-only provider fields do not establish pre-close availability on the publication day.
    available = [row for row in rows if row['available_after'] < day and row['report_period'] <= day]
    annuals = [row for row in available if row['report_period'].endswith('1231')]
    if not annuals or not available:
        return None
    annual = max(annuals, key=lambda row: (row['report_period'], row['available_after']))
    latest = max(available, key=lambda row: (row['report_period'], row['available_after']))
    announced = [row for row in rows if row.get('announced_on', row['available_after']) < day
                 and row['report_period'] <= day]
    if announced and max(row['report_period'] for row in announced) > latest['report_period']:
        return None
    f = research.finite
    annual_quality = (f(annual.get('PARENT_NETPROFIT')) > 0 and f(annual.get('WEIGHTAVG_ROE')) >= 8
                      and f(annual.get('MGJYXJJE')) > 0 and f(annual.get('YSTZ')) >= 0
                      and f(annual.get('SJLTZ')) >= -10)
    latest_stable = (f(latest.get('PARENT_NETPROFIT')) > 0 and f(latest.get('YSTZ')) >= -10
                     and f(latest.get('SJLTZ')) >= -20)
    return {'financial_quality': bool(annual_quality and latest_stable),
            'annual_roe': f(annual.get('WEIGHTAVG_ROE')), 'annual_cash_per_share': f(annual.get('MGJYXJJE')),
            'latest_revenue_growth': f(latest.get('YSTZ')), 'latest_profit_growth': f(latest.get('SJLTZ')),
            'financial_period': latest['report_period'], 'financial_available_after': latest['available_after'],
            'annual_period': annual['report_period'], 'annual_available_after': annual['available_after']}


def sector_snapshot(day, indicators, groups):
    result = {}
    for sector, codes in groups.items():
        changes = []
        for code in codes:
            row = indicators.get(code, {}).get(day)
            if row is not None and row['成交量'] > 0 and np.isfinite(research.finite(row.get('r5'))):
                changes.append(float(row['r5']))
        coverage = len(changes) / len(codes) if codes else 0
        if len(codes) < 10 or coverage < .9:
            continue
        result[sector] = {'sector_r5': float(np.median(changes)),
                          'sector_declining_share': sum(x < 0 for x in changes) / len(codes),
                          'sector_coverage': coverage, 'sector_member_count': len(codes)}
    return result


def quality_rebound_event(row, quality, sector):
    if quality is None or sector is None or not quality['financial_quality']:
        return False
    # A sector selloff, limited extra weakness, and an observable rebound must all be present.
    return (sector['sector_r5'] <= -3 and sector['sector_declining_share'] >= .6
            and -15 <= row['r5'] <= -5 and row['r5'] >= sector['sector_r5'] - 5
            and row['收盘'] < row['ma20'] * .97
            and 0 < row['r1'] <= 5 and row['green'] and row['close_location'] >= .6)


def build_quality_samples(dataset, records, universe):
    samples, _, indicators, _, _ = dataset
    market_keys = ('index_r1', 'index_r3', 'index_r5', 'index_r20', 'index_above_ma20',
                   'market_breadth', 'market_breadth_prev', 'market_breadth_ma5')
    markets = {s['report_date']: {key: s['features'].get(key) for key in market_keys} for s in samples}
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
        sector_stats = sector_snapshot(day, indicators, groups)
        bars = {code: row for code, rows in indicators.items() if (row := rows.get(day)) is not None
                and row['成交量'] > 0 and 3 <= row['收盘'] <= 300}
        liquidity = np.median([row['收盘'] * row['成交量'] for row in bars.values()]) if bars else float('inf')
        for code, row in bars.items():
            quality = quality_as_of(records.get(code, []), day)
            sector = sector_stats.get(sectors.get(code))
            if not quality_rebound_event(row, quality, sector) or row['收盘'] * row['成交量'] < liquidity:
                continue
            f = {key: research.finite(row.get(key)) for key in
                 ('r1', 'r3', 'r5', 'r20', 'r60', 'ma5', 'ma20', 'ma60', 'prior_high20',
                  'close_location', 'volume_ratio5', 'rsi2', 'atr14_pct')}
            f.update(market, **quality, **sector, close=float(row['收盘']), high=float(row['最高']),
                     above_ma20=bool(row['above_ma20']), above_ma60=bool(row['above_ma60']), green=bool(row['green']),
                     liquidity_proxy=float(row['收盘'] * row['成交量']), liquid=True,
                     events={'quality_sector_rebound': -float(row['r5']) + float(row['close_location']) * 10})
            result.append({'id': f'{day}:{code}', 'report_date': day, 'symbol': code, 'name': names[code],
                           'board': infer_board(code), 'features': f,
                           'raw': {'industry': sectors[code], 'quality_source': 'dated_downloadable_financial_vintage',
                                   'requires_filing_and_industry_vintage_audit': True}})
    return result
