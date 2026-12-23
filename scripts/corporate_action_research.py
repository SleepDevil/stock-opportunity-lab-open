"""Dated dividend facts and conservative cash attribution for curve-free research trades."""
from __future__ import annotations

from collections import defaultdict
import math

import pandas as pd

import search_strategy_goal as research


def action_records(frame):
    result = defaultdict(list)
    seen = set()
    for row in frame.to_dict('records'):
        code = str(row['SECURITY_CODE']).zfill(6)
        if len(code) != 6 or not code.isdigit():
            raise ValueError('Invalid corporate action stock code')
        dates = {key: pd.to_datetime(row.get(key), errors='coerce') for key in
                 ('NOTICE_DATE', 'EQUITY_RECORD_DATE', 'EX_DIVIDEND_DATE', 'REPORT_DATE')}
        if any(pd.isna(date) for date in dates.values()):
            raise ValueError(f'Missing corporate action date: {code}')
        key = (code, dates['REPORT_DATE'], dates['EX_DIVIDEND_DATE'])
        if key in seen:
            raise ValueError('Duplicate dividend report component')
        seen.add(key)
        numbers = {}
        for column in ('PRETAX_BONUS_RMB', 'BONUS_RATIO', 'IT_RATIO', 'BONUS_IT_RATIO'):
            value = row.get(column)
            number = 0.0 if value is None or pd.isna(value) else float(value)
            if not math.isfinite(number) or number < 0:
                raise ValueError('Corporate action amounts must be nonnegative finite numbers')
            numbers[column] = number
        record = {'symbol': code, 'declared_on': dates['NOTICE_DATE'].strftime('%Y%m%d'),
                  'record_date': dates['EQUITY_RECORD_DATE'].strftime('%Y%m%d'),
                  'ex_date': dates['EX_DIVIDEND_DATE'].strftime('%Y%m%d'),
                  'report_period': dates['REPORT_DATE'].strftime('%Y%m%d'),
                  'cash_per_original_share': numbers['PRETAX_BONUS_RMB'] / 10,
                  'bonus_per_original_share': numbers['BONUS_RATIO'] / 10,
                  'capitalization_per_original_share': numbers['IT_RATIO'] / 10,
                  'total_new_shares_per_original_share': numbers['BONUS_IT_RATIO'] / 10,
                  'profile': str(row.get('IMPL_PLAN_PROFILE', ''))}
        record['timeline_verified'] = record['declared_on'] < record['record_date'] < record['ex_date']
        result[code].append(record)
    return dict(result)


def historical_cash_yield(actions, day, price):
    if not math.isfinite(price) or price <= 0:
        raise ValueError('Cash-yield price must be positive and finite')
    cutoff = (pd.Timestamp(day) - pd.Timedelta(days=365)).strftime('%Y%m%d')
    known = [a for a in actions if a['timeline_verified'] and a['ex_date'] < day]
    cash = 0.0
    share_events = defaultdict(float)
    for action in known:
        share_events[action['ex_date']] += max(action['total_new_shares_per_original_share'],
                                               action['bonus_per_original_share'] + action['capitalization_per_original_share'])
    for action in known:
        if action['ex_date'] < cutoff:
            continue
        factor = math.prod(1 + shares for ex_date, shares in share_events.items() if action['ex_date'] < ex_date)
        cash += action['cash_per_original_share'] / factor
    return cash / price * 100


def attribute_cash_income(outcome, actions, fee_rate):
    result = dict(outcome)
    result.update(corporate_action_audit_count=0, cash_income_per_share=0.0, dividend_tax_per_share=0.0)
    if outcome['status'] != 'closed':
        return result
    if outcome.get('curve'):
        raise ValueError('Cash attribution requires curve-free replay; a price-only curve would be inconsistent')
    if not 0 <= fee_rate < .1:
        raise ValueError('Invalid research fee rate')
    entry, exit_ = outcome['entry_date'], outcome['exit_execution']['date']
    gross_cash, tax, units = 0.0, 0.0, 1.0
    grouped = defaultdict(list)
    for action in actions:
        if not entry <= action['record_date'] < exit_ or action['ex_date'] > exit_:
            continue
        grouped[action['ex_date']].append(action)
    for _, components in sorted(grouped.items()):
        if not all(a['timeline_verified'] for a in components):
            result['corporate_action_audit_count'] += 1
            continue
        cash = sum(a['cash_per_original_share'] for a in components)
        shares = sum(max(a['total_new_shares_per_original_share'],
                         a['bonus_per_original_share'] + a['capitalization_per_original_share']) for a in components)
        gross_cash += cash * units
        # shortcut: 20% cash-dividend tax for short-horizon research; audit delayed exits before promotion.
        tax += cash * units * .2
        if shares:
            # shortcut: share-distribution tax uses a nominal 1 yuan and remains unaudited; verify before promotion.
            tax += shares * units * .2
            result['corporate_action_audit_count'] += 1
        units *= 1 + shares
    if gross_cash and (pd.Timestamp(exit_)-pd.Timestamp(entry)).days > 27:
        result['corporate_action_audit_count'] += 1
    entry_cost = outcome['entry_execution']['fill_price'] * (1 + fee_rate)
    result.update(price_net_return_pct=outcome['net_return_pct'], cash_income_per_share=gross_cash-tax,
                  dividend_tax_per_share=tax, shares_per_initial_share=units,
                  net_return_pct=((1+outcome['net_return_pct']/100)*units-1+(gross_cash-tax)/entry_cost)*100)
    old_r = outcome.get('pnl_r')
    result['pnl_r'] = (old_r * result['net_return_pct'] / outcome['net_return_pct']
                       if old_r is not None and outcome['net_return_pct'] else None)
    return result


def total_return_indicators(code, frame, actions):
    """Use only implemented actions through each quote; execution prices stay unadjusted."""
    raw = research.indicator_frame(frame)
    tradable = raw[(raw['成交量'] > 0) & (raw['收盘'] > 0)].copy()
    if tradable.empty:
        return raw
    adjusted, references, steps_known = [], {}, []
    previous_day, previous_close, wealth, cumulative_shares = None, None, None, 1.0
    ordered = sorted(actions, key=lambda a: (a['ex_date'], a['report_period']))
    for row in tradable.to_dict('records'):
        day = row['date_key']
        shares, cash, known = 1.0, 0.0, True
        grouped = defaultdict(list)
        if previous_day:
            for action in ordered:
                if previous_day < action['ex_date'] <= day:
                    grouped[action['ex_date']].append(action)
        for _, components in sorted(grouped.items()):
            if not all(a['timeline_verified'] for a in components):
                known = False
                continue
            cash += shares * sum(a['cash_per_original_share'] for a in components)
            shares *= 1 + sum(max(a['total_new_shares_per_original_share'],
                                  a['bonus_per_original_share'] + a['capitalization_per_original_share']) for a in components)
        cumulative_shares *= shares
        multiplier = wealth / previous_close if previous_close else 1.0
        adjusted.append({**row, **{key: (row[key] * shares + cash) * multiplier for key in ('开盘','收盘','最高','最低')},
                         '成交量': row['成交量'] / cumulative_shares})
        references[day] = (previous_close - cash) / shares if previous_close else float('nan')
        steps_known.append(known)
        wealth, previous_close, previous_day = adjusted[-1]['收盘'], row['收盘'], day
    total = research.indicator_frame(pd.DataFrame(adjusted)).set_index('date_key')
    total['adjustment_known'] = pd.Series(steps_known, index=total.index).rolling(60, min_periods=1).min().astype(bool)
    result = raw.set_index('date_key')
    cols = ('r1','r3','r5','r20','r60','close_location','volume_ratio5','rsi2','atr14_pct','above_ma20','above_ma60','green')
    for column in cols:
        result[column] = total[column].reindex(result.index)
    scale = result['收盘'] / total['收盘'].reindex(result.index)
    for column in ('ma5','ma20','ma60','prior_high20'):
        result[column] = total[column].reindex(result.index) * scale
    result['total_return_close'] = total['收盘'].reindex(result.index)
    result['adjustment_known'] = total['adjustment_known'].reindex(result.index).fillna(False).astype(bool)
    result['昨收'] = pd.Series(references).reindex(result.index)
    result['observed_cash_yield_pct'] = [historical_cash_yield(actions, day, float(price))
                                       for day, price in zip(result.index, result['收盘'])]
    return result.reset_index()
