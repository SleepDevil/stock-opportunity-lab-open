"""Dated decision inputs, never provider forward returns or later trade outcomes."""
from __future__ import annotations

from bisect import bisect_left
import json
import math
from pathlib import Path


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else float('nan')
    except (ValueError, TypeError):
        return float('nan')


def date_key(value):
    return str(value)[:10].replace('-', '')


def tencent_day_factors(row):
    if len(row) < 9:
        return None
    opening, close, high, low, hands, turnover, amount = map(number, [row[1], row[2], row[3], row[4], row[5], row[7], row[8]])
    shares, money = hands * 100, amount * 10000
    if not all(math.isfinite(value) for value in (opening, close, high, low, shares, money)):
        return None
    if shares <= 0 or money <= 0:
        return None
    average = money / shares
    if not low * .98 <= average <= high * 1.02:
        return None
    return {'amount': money, 'volume_shares': shares, 'turnover': turnover}


class LeaderboardHistory:
    def __init__(self, records, institutions, calendar):
        self.calendar = calendar
        self.daily = self.index(records, 'BILLBOARD_NET_AMT')
        self.institutions = self.index(institutions, 'NET_BUY_AMT')

    @staticmethod
    def index(records, net_key):
        result = {}
        for row in records:
            code, day = str(row['SECURITY_CODE']).zfill(6), date_key(row['TRADE_DATE'])
            reason = str(row.get('EXPLAIN') or row.get('EXPLANATION') or '')
            rank = ('连续' in reason or '累计' in reason, -abs(number(row.get(net_key)) or 0))
            key = (code, day)
            if key not in result or rank < result[key][0]:
                result[key] = (rank, row)
        groups = {}
        for (code, day), (_, row) in result.items():
            groups.setdefault(code, []).append((day, row))
        return {code: sorted(rows) for code, rows in groups.items()}

    def prior(self, groups, code, day):
        rows = groups.get(code, [])
        index = bisect_left([value[0] for value in rows], day) - 1
        if index < 0:
            return None
        source_day, row = rows[index]
        age = bisect_left(self.calendar, day) - bisect_left(self.calendar, source_day)
        return (source_day, age, row) if 1 <= age <= 5 else None

    def as_of(self, code, day):
        result = {'lhb_recent': 0, 'institution_recent': 0}
        daily = self.prior(self.daily, code, day)
        if daily:
            source_day, age, row = daily
            amount = number(row.get('ACCUM_AMOUNT'))
            result.update(lhb_recent=1, lhb_trade_date=source_day, lhb_age=age,
                lhb_net_ratio=number(row.get('BILLBOARD_NET_AMT')) / amount * 100 if amount > 0 else float('nan'),
                lhb_turnover=number(row.get('TURNOVERRATE')),
                lhb_accumulated=int('连续' in str(row.get('EXPLAIN') or row.get('EXPLANATION') or '')))
        institutional = self.prior(self.institutions, code, day)
        if institutional:
            source_day, age, row = institutional
            amount = number(row.get('ACCUM_AMOUNT'))
            result.update(institution_recent=1, institution_trade_date=source_day, institution_age=age,
                institution_net_ratio=number(row.get('NET_BUY_AMT')) / amount * 100 if amount > 0 else float('nan'),
                institution_buy_count=number(row.get('BUY_COUNT', row.get('BUY_TIMES'))),
                institution_sell_count=number(row.get('SELL_COUNT', row.get('SELL_TIMES'))))
        return result


def load_leaderboard(directory, calendar):
    root = Path(directory)
    return LeaderboardHistory(json.loads((root / 'RPT_DAILYBILLBOARD_DETAILSNEW.json').read_text()),
        json.loads((root / 'RPT_ORGANIZATION_TRADE_DETAILS.json').read_text()), calendar)


def augment_samples(samples, raw_history_dir, leaderboard):
    factors, missing = {}, 0
    for sample in samples:
        code, day = sample['symbol'], sample['report_date']
        if code not in factors:
            prefix = 'sz' if code.startswith(('00', '30')) else 'sh' if code.startswith(('60', '68')) else 'bj'
            path = Path(raw_history_dir) / f'{prefix}{code}.json'
            raw = json.loads(path.read_text()) if path.exists() else {}
            rows = ((raw.get('data') or {}).get(prefix + code) or {}).get('day') or []
            factors[code] = {date_key(row[0]): value for row in rows if (value := tencent_day_factors(row)) is not None}
        current = factors[code].get(day)
        sample['features'].update(leaderboard.as_of(code, day))
        if current:
            sample['features'].update(current, log_amount=math.log1p(current['amount']))
        else:
            missing += 1
        sample['features']['dated_amount_available'] = bool(current)
    return {'sample_count': len(samples), 'dated_amount_missing': missing,
            'leaderboard_timing': 'trade_date strictly before signal, at most five prior sessions'}
