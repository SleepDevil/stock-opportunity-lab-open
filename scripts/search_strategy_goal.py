"""Search historical signal/entry combinations; keep the holdout closed until selection passes."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import asdict
import hashlib
import itertools
import json
from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.services.recommendation_performance import normalize_daily_frame, execution_history_rows
from app.services.recommendation_trade_execution import ExecutionStrategy, simulate_trade, summarize_outcomes

WINDOWS = {
    'train': ('20260601', '20260731', '20260731'),
    'validation': ('20260804', '20260807', '20260819'),
    'holdout': ('20260820', '20260904', '20260918'),
    'recent_observed': ('20260907', '20261021', '20261106'),
}
ENTRIES = ('next_open', 'gap_3pct', 'discount_1pct', 'discount_3pct', 'original_low',
           'wait_reversal', 'wait_breakout')
SIGNALS = ('recommended', 'top_rank', 'liquid_quiet', 'trend', 'pullback', 'breakout',
           'reversal', 'oversold', 'relative_leader', 'close_strength', 'low_position', 'volume_expansion')
REGIMES = ('all', 'uptrend', 'non_crash', 'rebound')
DAILY_CAPS = (10, 0)
# 3 waiting sessions followed by at most 5 holding sessions, common to all variants.
MATURITY = 8
EXITS = tuple(ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=take, max_holding_days=days)
              for stop, take, days in itertools.product((.015, .025, .04), (.03, .05, .08), (2, 3, 5)))
METRICS = ('closed_count', 'open_count', 'blocked_count', 'win_count', 'loss_count',
           'realized_win_rate_pct', 'win_rate_lower_95_pct', 'payoff_ratio', 'expectancy_pct', 'profit_factor')


def finite(value, default=float('nan')):
    try:
        number = float(value)
        return number if np.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def indicator_frame(frame):
    """All rolling indicators use only the current close and earlier bars."""
    out = normalize_daily_frame(frame).copy()
    if out.empty:
        return out
    close, high, low, opening, volume = (pd.to_numeric(out[k], errors='coerce')
                                        for k in ('收盘', '最高', '最低', '开盘', '成交量'))
    for days in (1, 3, 5, 20, 60):
        out[f'r{days}'] = close.pct_change(days, fill_method=None) * 100
    for days in (5, 20, 60):
        out[f'ma{days}'] = close.rolling(days).mean()
    out['prior_high20'] = high.shift().rolling(20).max()
    spread = (high - low).replace(0, np.nan)
    out['close_location'] = ((close - low) / spread).fillna(.5)
    out['volume_ratio5'] = volume / volume.shift().rolling(5).mean().replace(0, np.nan)
    changes = close.diff()
    gain = changes.clip(lower=0).rolling(2).mean()
    loss = (-changes.clip(upper=0)).rolling(2).mean()
    out['rsi2'] = (100 * gain / (gain + loss).replace(0, np.nan)).fillna(50)
    tr = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    out['atr14_pct'] = tr.rolling(14).mean() / close * 100
    out['above_ma20'] = close > out['ma20']
    out['above_ma60'] = close > out['ma60']
    out['green'] = close > opening
    return out


def read_reports(roots):
    reports = {}
    for root in roots:
        for path in sorted(Path(root).glob('screen_*.json')):
            match = re.fullmatch(r'screen_(targets_)?(\d{8})', path.stem)
            if not match:
                continue
            day, is_recommended = match[2], not bool(match[1])
            rows = json.loads(path.read_text()) or []
            if not isinstance(rows, list):
                raise ValueError(f'Expected stock array: {path}')
            stocks = reports.setdefault(day, {})
            for raw in rows:
                code = str(raw.get('代码', '')).zfill(6)
                if not re.fullmatch(r'\d{6}', code):
                    continue
                prior = stocks.get(code)
                if prior is None or is_recommended:
                    stocks[code] = {**raw, '代码': code, '_recommended': is_recommended or bool(prior and prior['_recommended'])}
    return reports


def build_dataset(roots, history_dir):
    reports = read_reports(roots)
    symbols = {code for rows in reports.values() for code in rows}
    histories, indicators = {}, {}
    for code in sorted(symbols):
        paths = sorted(history_dir.glob(f'{code}_*_none.csv'))
        if not paths:
            continue
        frame = indicator_frame(pd.concat([pd.read_csv(p) for p in paths], ignore_index=True))
        histories[code] = execution_history_rows(frame)
        indicators[code] = {row['date_key']: row for row in frame.to_dict('records')}
    paths = sorted(history_dir.glob('index_sh000001_*.csv'))
    if not paths:
        raise ValueError('A dated index calendar is required')
    index = indicator_frame(pd.concat([pd.read_csv(p) for p in paths], ignore_index=True))
    calendar = sorted(set(index['date_key']))
    index_rows = {row['date_key']: row for row in index.to_dict('records')}
    samples, missing = [], 0
    for day, stocks in sorted(reports.items()):
        market = index_rows.get(day)
        if not market:
            continue
        for code, raw in stocks.items():
            row = indicators.get(code, {}).get(day)
            if not row:
                missing += 1
                continue
            feature = {key: finite(row.get(key)) for key in ('r1', 'r3', 'r5', 'r20', 'r60', 'ma5', 'ma20', 'ma60',
                       'prior_high20', 'close_location', 'volume_ratio5', 'rsi2', 'atr14_pct')}
            feature.update(close=finite(row['收盘']), high=finite(row['最高']), green=bool(row['green']),
                           above_ma20=bool(row['above_ma20']), above_ma60=bool(row['above_ma60']),
                           amount=finite(raw.get('成交额')), turnover=finite(raw.get('换手率')),
                           score=finite(raw.get('score'), -1), rank=finite(raw.get('排名'), 10000),
                           recommended=bool(raw['_recommended']),
                           index_r1=finite(market['r1']), index_r3=finite(market['r3']),
                           index_r5=finite(market['r5']), index_r20=finite(market['r20']),
                           index_above_ma20=bool(market['above_ma20']))
            samples.append({'id': f'{day}:{code}', 'symbol': code, 'report_date': day,
                            'name': str(raw.get('名称', code)), 'board': raw.get('交易板块代码') or None,
                            'features': feature, 'raw': raw})
    return samples, histories, indicators, calendar, {'samples': len(samples), 'missing_signal_bars': missing,
                                                     'report_days': len(reports), 'history_symbols': len(histories)}


def signal_matches(f, key):
    if key == 'recommended': return f['recommended']
    if key == 'top_rank': return f['recommended'] and f['rank'] <= 10
    if key == 'liquid_quiet': return f['amount'] >= 500e6 and f['atr14_pct'] <= 4 and 0 <= f['r1'] <= 4
    if key == 'trend': return f['above_ma20'] and f['close'] >= f['ma5'] and 0 <= f['r5'] <= 10
    if key == 'pullback': return f['above_ma20'] and -6 <= f['r3'] <= 0 and f['volume_ratio5'] < 1 and f['close_location'] >= .5
    if key == 'breakout': return f['close'] > f['prior_high20'] and f['volume_ratio5'] >= 1.5 and f['close_location'] >= .7 and f['r20'] < 35
    if key == 'reversal': return f['r3'] < -5 and f['green'] and f['close_location'] >= .7
    if key == 'oversold': return f['rsi2'] < 15 and f['above_ma60']
    if key == 'relative_leader': return f['r20']-f['index_r20'] >= 8 and f['r3'] <= 5 and f['amount'] >= 300e6
    if key == 'close_strength': return f['close_location'] >= .85 and f['volume_ratio5'] >= 1.2 and f['r20'] < 25
    if key == 'low_position': return f['r20'] < 10 and f['r60'] < 20 and f['r1'] <= 5 and f['amount'] >= 300e6
    if key == 'volume_expansion': return f['volume_ratio5'] >= 2 and f['r1'] <= 6 and f['close_location'] >= .6
    raise ValueError(key)


def regime_matches(f, key):
    if key == 'all': return True
    if key == 'uptrend': return f['index_above_ma20'] and f['index_r5'] > 0
    if key == 'non_crash': return f['index_r1'] > -1 and f['index_r3'] > -2
    if key == 'rebound': return f['index_r5'] < 0 and f['index_r1'] > 0
    if key == 'breadth_uptrend':
        return f['index_above_ma20'] and f.get('market_breadth',0)>=.55 and f.get('market_breadth_ma5',0)>=.5
    if key == 'breadth_rebound':
        return f.get('market_breadth',0)>=.65 and f.get('market_breadth_prev',1)<.4
    raise ValueError(key)


def subset_for_window(samples, calendar, name):
    start, last_signal, cutoff = WINDOWS[name]
    return [s for s in samples if start <= s['report_date'] <= last_signal
            and len([d for d in calendar if s['report_date'] < d <= cutoff]) >= MATURITY]


def entry_order(sample, entry, calendar, indicators):
    start = bisect_right(calendar, sample['report_date'])
    if start >= len(calendar): return None
    order = {'entry_date': calendar[start], 'decision_date': sample['report_date']}
    close = sample['features']['close']
    if entry == 'gap_3pct': order['entry_max_open_price'] = round(close*1.03, 2)
    elif entry in ('discount_1pct', 'discount_3pct', 'close_limit_1pct', 'close_limit_3pct'):
        order['entry_limit_price'] = round(close*(.99 if entry.endswith('1pct') else .97), 2)
        if entry.startswith('close_limit_'):
            order['entry_timing']='closing_auction'
    elif entry == 'original_low':
        limit, ceiling = finite(sample['raw'].get('计划低吸价')), finite(sample['raw'].get('高开放弃价'))
        if not (limit > 0 and ceiling > 0): return None
        order.update(entry_limit_price=limit, entry_max_open_price=ceiling)
    elif entry.startswith('wait_'):
        for i in range(start, min(start+3, len(calendar)-1)):
            row = indicators.get(sample['symbol'], {}).get(calendar[i])
            if row is None: continue
            ready = (bool(row['green']) and row['r1'] > 0 and row['close_location'] >= .6
                     if entry == 'wait_reversal' else row['收盘'] > sample['features']['high'] and row['volume_ratio5'] >= 1)
            if ready:
                order.update(entry_date=calendar[i+1], decision_date=calendar[i])
                return order
        return None
    elif entry != 'next_open': raise ValueError(entry)
    return order


def replay_samples(samples, entry, strategy, cutoff, calendar, histories, indicators):
    results = []
    for sample in samples:
        order = entry_order(sample, entry, calendar, indicators)
        if order is None or order['entry_date'] > cutoff:
            results.append({'symbol': sample['symbol'], 'report_date': sample['report_date'], 'status': 'blocked_entry'})
            continue
        history = [r for r in histories[sample['symbol']] if order['entry_date'] <= r['date'] <= cutoff]
        kwargs = {key: value for key, value in order.items() if key != 'decision_date'}
        result = simulate_trade(symbol=sample['symbol'], name=sample['name'], board=sample['board'],
                                report_date=sample['report_date'], history_rows=history,
                                trading_dates=[d for d in calendar if order['entry_date'] <= d <= cutoff],
                                requested_end=cutoff, strategy=strategy, include_curve=False, **kwargs)
        result['decision_date'] = order['decision_date']
        results.append(result)
    return results


def selected_indices(samples, signal, regime, daily_cap):
    eligible = [i for i,s in enumerate(samples) if signal_matches(s['features'], signal) and regime_matches(s['features'], regime)]
    eligible.sort(key=lambda i: (samples[i]['report_date'], -samples[i]['features']['score'], samples[i]['symbol']))
    counts, result = {}, []
    for i in eligible:
        day = samples[i]['report_date']
        counts[day] = counts.get(day, 0)+1
        if daily_cap == 0 or counts[day] <= daily_cap: result.append(i)
    return result


def non_overlapping(outcomes):
    ordered = sorted(outcomes, key=lambda r: (r.get('entry_date') or r['report_date'], r['report_date'], r['symbol']))
    busy_until, results, skipped = {}, [], 0
    for row in ordered:
        entry = row.get('entry_date') or row['report_date']
        if row['status'] in ('closed', 'open') and entry <= busy_until.get(row['symbol'], ''):
            skipped += 1
            continue
        results.append(row)
        if row['status'] == 'closed': busy_until[row['symbol']] = row['exit_execution']['date']
        elif row['status'] == 'open': busy_until[row['symbol']] = '99999999'
    return results, skipped


def metrics_for(outcomes):
    rows, skipped = non_overlapping(outcomes)
    metrics = summarize_outcomes(rows)
    result = {key: metrics[key] for key in METRICS}
    result['entry_days'] = len({row['entry_date'] for row in rows if row['status'] == 'closed'})
    result['symbols'] = len({row['symbol'] for row in rows if row['status'] == 'closed'})
    result['overlapping_skipped'] = skipped
    return result


def gate(metrics, n, days, win_rate=80):
    return (metrics['closed_count'] >= n and metrics['entry_days'] >= days and metrics['open_count'] == 0
            and finite(metrics['realized_win_rate_pct'], 0) > win_rate
            and finite(metrics['payoff_ratio'], 0) >= 1.5 and finite(metrics['expectancy_pct'], -1) > 0)


def candidate_score(row):
    train, val = row['train'], row['validation']
    sufficient = train['closed_count'] >= 60 and val['closed_count'] >= 20 and train['entry_days'] >= 5 and val['entry_days'] >= 3
    return (sufficient, min(finite(train['realized_win_rate_pct'], 0), finite(val['realized_win_rate_pct'], 0)),
            min(finite(train['payoff_ratio'], 0), finite(val['payoff_ratio'], 0)),
            min(finite(train['expectancy_pct'], -100), finite(val['expectancy_pct'], -100)))


def evaluate_frozen(candidate, window, dataset):
    samples, histories, indicators, calendar, _ = dataset
    subset = subset_for_window(samples, calendar, window)
    strategy = ExecutionStrategy(**candidate['exit'])
    selected = selected_indices(subset, candidate['signal'], candidate['regime'], candidate['daily_cap'])
    rows = replay_samples([subset[i] for i in selected], candidate['entry'], strategy, WINDOWS[window][2], calendar, histories, indicators)
    actual, _ = non_overlapping(rows)
    return {'metrics': metrics_for(rows), 'trades': actual}


def search(dataset, output_dir):
    samples, histories, indicators, calendar, quality = dataset
    output_dir.mkdir(parents=True, exist_ok=True)
    if (output_dir/'selection.json').exists():
        raise ValueError('Existing frozen selection: use a new experiment directory')
    config = {'windows': WINDOWS, 'entries': ENTRIES, 'signals': SIGNALS, 'regimes': REGIMES,
              'daily_caps': DAILY_CAPS, 'exits': [asdict(x) for x in EXITS], 'quality': quality,
              'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    (output_dir/'protocol.json').write_text(json.dumps(config,ensure_ascii=False,indent=2)+'\n')
    (output_dir/'search_source.py').write_text(Path(__file__).read_text())
    subsets = {name: subset_for_window(samples, calendar, name) for name in ('train', 'validation')}
    masks = {(signal, regime, cap): {name: selected_indices(rows, signal, regime, cap) for name,rows in subsets.items()}
             for signal, regime, cap in itertools.product(SIGNALS, REGIMES, DAILY_CAPS)}
    needed = {name: sorted({i for indices in masks.values() for i in indices[name]}) for name in subsets}
    top, passed, total = [], [], 0
    with (output_dir/'experiments.jsonl').open('w') as log:
        for entry, strategy in itertools.product(ENTRIES, EXITS):
            replay = {name: dict(zip(needed[name], replay_samples([rows[i] for i in needed[name]], entry, strategy,
                                     WINDOWS[name][2], calendar, histories, indicators)))
                      for name, rows in subsets.items()}
            for (signal, regime, cap), indices in masks.items():
                metrics = {name: metrics_for([replay[name][i] for i in indices[name]]) for name in subsets}
                record = {'signal':signal, 'regime':regime, 'daily_cap':cap, 'entry':entry, 'exit':asdict(strategy), **metrics}
                record['selection_passed'] = gate(metrics['train'],60,5) and gate(metrics['validation'],20,3)
                log.write(json.dumps(record,ensure_ascii=False,allow_nan=False)+'\n')
                total += 1
                top.append(record)
                top = sorted(top,key=candidate_score,reverse=True)[:20]
                if record['selection_passed']: passed.append(record)
            print(json.dumps({'entry':entry,'exit':[strategy.stop_loss_pct,strategy.take_profit_pct,strategy.max_holding_days],
                              'experiments':total,'selection_passed':len(passed),
                              'best_train_win':top[0]['train']['realized_win_rate_pct'],
                              'best_val_win':top[0]['validation']['realized_win_rate_pct']},ensure_ascii=False),flush=True)
    selected = max(passed,key=candidate_score,default=None)
    report = {'status':'selected' if selected else 'continue_research', 'experiment_count':total,
              'selection_passed_count':len(passed), 'quality':quality, 'best_diagnostics':top,
              'selected':selected, 'holdout_opened':False, 'production_activated':False}
    (output_dir/'selection.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    if selected:
        # Selection is saved before any held-out returns are evaluated.
        holdout = evaluate_frozen(selected,'holdout',dataset)
        recent = evaluate_frozen(selected,'recent_observed',dataset)
        report.update(holdout_opened=True,holdout=holdout,recent_observed=recent,
                      target_passed=gate(holdout['metrics'],30,5))
    (output_dir/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reports-dir',type=Path,action='append',required=True)
    parser.add_argument('--history-dir',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args()
    dataset=build_dataset(args.reports_dir,args.history_dir)
    print(json.dumps(dataset[-1]),flush=True)
    result=search(dataset,args.output_dir)
    print(json.dumps({key:result[key] for key in ('status','experiment_count','selection_passed_count','holdout_opened')},ensure_ascii=False))


if __name__=='__main__': main()
