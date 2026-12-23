"""Replay unhedged long entries after a stable stock/sector relation becomes discounted."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
import parse_industry_archive as industry
import quality_rebound_features as quality
from app.services import recommendation_trade_execution as execution


def relative_statistics(past_stock, past_sector, stock_close, sector_close):
    stock, sector = np.asarray(past_stock, dtype=float), np.asarray(past_sector, dtype=float)
    if (stock.shape != (60,) or sector.shape != (60,) or not np.isfinite(stock).all()
            or not np.isfinite(sector).all() or (stock <= 0).any() or (sector <= 0).any()
            or not np.isfinite(stock_close) or not np.isfinite(sector_close)):
        return None
    y, x = np.log(stock), np.log(sector)
    variance = float(np.sum((x - x.mean()) ** 2))
    if variance <= 1e-10 or stock_close <= 0 or sector_close <= 0:
        return None
    beta = float(np.sum((x - x.mean()) * (y - y.mean())) / variance)
    alpha = float(y.mean() - beta * x.mean())
    residual = y - alpha - beta * x
    sigma = float(np.std(residual, ddof=2))
    denominator = float(np.sum(residual[:-1] ** 2))
    if sigma <= 0 or denominator <= 0:
        return None
    phi = float(np.sum(residual[:-1] * residual[1:]) / denominator)
    half_life = -math.log(2) / math.log(phi) if 0 < phi < 1 else float('inf')
    return {'relative_beta': beta, 'relative_sigma_pct': math.expm1(sigma) * 100,
            'relative_half_life': half_life,
            'relative_z': (math.log(stock_close) - alpha - beta * math.log(sector_close)) / sigma}


def relative_event(row, stats):
    return bool(stats and .5 <= stats['relative_beta'] <= 1.5 and 2 <= stats['relative_half_life'] <= 15
                and 1.5 <= stats['relative_sigma_pct'] <= 4 and -4 <= stats['relative_z'] <= -2
                and row['r5'] <= -4 and 0 < row['r1'] <= 5 and row['green']
                and row['close_location'] >= .6 and row['volume_ratio5'] <= 1.5)


def relative_samples(dataset, archives, financials):
    original, _, indicators, calendar, _ = dataset
    codes = sorted(indicators)
    by_code = {code: i for i, code in enumerate(codes)}
    dates = sorted({day for records in indicators.values() for day in records})
    date_index = {day: i for i, day in enumerate(dates)}
    prices = np.full((len(codes), len(dates)), np.nan)
    for code, records in indicators.items():
        for day, row in records.items():
            if row['成交量'] > 0:
                prices[by_code[code], date_index[day]] = row['收盘']
    markets = {s['report_date']: s['features'] for s in original}
    result = []
    for day in sorted(markets):
        pos = date_index[day]
        if pos < 60:
            continue
        snapshot = industry.classification_as_of(archives, day)
        groups = defaultdict(list)
        for code in codes:
            record = snapshot.get(code)
            if record is not None and not record['行业代码'].startswith('J') and 'ST' not in record['名称'] and '退' not in record['名称']:
                groups[record['行业代码']].append(code)
        today = []
        proxies = [r['收盘'] * r['成交量'] for rows in indicators.values()
                   if (r := rows.get(day)) is not None and r['成交量'] > 0 and 3 <= r['收盘'] <= 300]
        median_liquidity = np.median(proxies) if proxies else float('inf')
        for sector, members in groups.items():
            if len(members) < 10:
                continue
            panel = prices[[by_code[code] for code in members], pos-60:pos+1]
            coverage = np.isfinite(panel).mean(axis=0)
            if (coverage < .9).any():
                continue
            logs = np.log(panel)
            total, count = np.nansum(logs, axis=0), np.isfinite(logs).sum(axis=0)
            for i, code in enumerate(members):
                row = indicators[code].get(day)
                if row is None or not 3 <= row['收盘'] <= 300 or row['收盘'] * row['成交量'] < median_liquidity:
                    continue
                if not (row['r5'] <= -4 and 0 < row['r1'] <= 5 and row['green']
                        and row['close_location'] >= .6 and row['volume_ratio5'] <= 1.5):
                    continue
                valid = np.isfinite(logs[i])
                peers = count - valid
                if (peers / (len(members) - 1) < .9).any() or not valid.all():
                    continue
                # Exclude the stock itself so its decline cannot manufacture a peer benchmark.
                peer_prices = np.exp((total - logs[i]) / peers)
                stats = relative_statistics(panel[i, :-1], peer_prices[:-1], panel[i, -1], peer_prices[-1])
                if not relative_event(row, stats):
                    continue
                f = {key: research.finite(row.get(key)) for key in
                     ('r1','r3','r5','r20','r60','ma5','ma20','ma60','prior_high20','close_location','volume_ratio5','rsi2','atr14_pct')}
                f.update({key: markets[day].get(key) for key in
                          ('index_r1','index_r3','index_r5','index_r20','index_above_ma20','market_breadth','market_breadth_prev','market_breadth_ma5')})
                q = quality.quality_as_of(financials.get(code, []), day)
                score = -stats['relative_z'] * 10 + row['close_location'] * 10
                f.update(stats, **(q or {}), close=float(row['收盘']), high=float(row['最高']), green=bool(row['green']),
                         above_ma20=bool(row['above_ma20']), above_ma60=bool(row['above_ma60']), liquid=True,
                         events={'relative_discount': score, **({'quality_relative_discount': score} if q and q['financial_quality'] else {})})
                today.append({'id':f'{day}:{code}','report_date':day,'symbol':code,'name':snapshot[code]['名称'],
                              'board':execution.infer_board(code),'features':f,
                              'raw':{'industry':sector,'classification_publication':snapshot[code]['分类公告日期']}})
        kept = {i for signal in ('relative_discount','quality_relative_discount') for i in events.event_indices(today, signal, 'all', 20)}
        result.extend(today[i] for i in sorted(kept))
    return result


def replay(rows, mode, cutoff, dataset):
    _, histories, indicators, calendar, _ = dataset
    outcomes = []
    for sample in rows:
        stop = .035 if mode == 'fixed' else sample['features']['relative_sigma_pct'] / 100
        strategy = execution.ExecutionStrategy(stop_loss_pct=stop, take_profit_pct=2*stop, max_holding_days=10)
        result = research.replay_samples([sample], 'gap_3pct', strategy, cutoff, calendar, histories, indicators)[0]
        result['signal_risk'] = asdict(strategy)
        outcomes.append(result)
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset-cache', type=Path, required=True)
    parser.add_argument('--industry-archives', type=Path, required=True)
    parser.add_argument('--fundamentals', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required')
    cached = joblib.load(args.dataset_cache)
    for path, expected in cached['sources'].items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise ValueError(f'Dataset source changed: {path}')
    dataset = list(cached['dataset'])
    research.WINDOWS = {**research.WINDOWS, 'train':('20250421','20260630','20260720'),
                       'validation':('20260721','20260807','20260819')}
    research.MATURITY = 13
    args.output_dir.mkdir(parents=True)
    sources = (Path(__file__), Path(research.__file__), Path(events.__file__), Path(industry.__file__), Path(quality.__file__), Path(execution.__file__))
    protocol = {'windows':research.WINDOWS,'purge_sessions':13,'fit':'Previous 60 tradable observations only; current quote excluded from beta/AR/sigma fit',
                'sector':'Geometric price mean of archived peers excluding the stock itself; each past/current date >=90% coverage',
                'trade':'Unhedged A-share long; gap ceiling, actual fees/T+1/locks; no synthetic sector hedge return',
                'risk':'Fixed3.5% or previous residual sigma1.5..4%; target2x initial risk; maximum10 sessions',
                'source_hashes':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'dataset_hash':hashlib.sha256(args.dataset_cache.read_bytes()).hexdigest(),
                'limitations':['Statistical half-life is a historical estimate, not a win probability','Names/status changes and financial revisions still require promotion audit']}
    (args.output_dir/'protocol_pre_evaluation.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+'\n')
    for p in sources:(args.output_dir/p.name).write_text(p.read_text())
    samples = relative_samples(dataset, industry.load_classification_archives(args.industry_archives), quality.financial_records(args.fundamentals))
    print(json.dumps({'relative_samples':len(samples),'days':len({s['report_date'] for s in samples})}),flush=True)
    records=[]
    for signal in ('relative_discount','quality_relative_discount'):
        for regime in ('all','non_crash','uptrend','breadth_rebound'):
            for cap in (10,20):
                for mode in ('fixed','sigma'):
                    evaluations={}
                    for window in ('train','validation'):
                        rows=research.subset_for_window(samples,dataset[3],window)
                        indices=events.event_indices(rows,signal,regime,cap)
                        outcomes=replay([rows[i] for i in indices],mode,research.WINDOWS[window][2],dataset)
                        evaluations[window]=research.metrics_for(outcomes)
                    record={'signal':signal,'regime':regime,'daily_cap':cap,'risk':mode,**evaluations}
                    record['selection_passed']=research.gate(evaluations['train'],60,5) and research.gate(evaluations['validation'],20,3)
                    records.append(record)
    selected=max((r for r in records if r['selection_passed']),key=research.candidate_score,default=None)
    result={'status':'pending_input_audit' if selected else 'continue_research','experiment_count':len(records),
            'selection_passed_count':sum(r['selection_passed'] for r in records),'selected':selected,
            'best_diagnostics':sorted(records,key=research.candidate_score,reverse=True)[:10],
            'holdout_opened':False,'production_activated':False}
    (args.output_dir/'experiments.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False,allow_nan=False)+'\n' for r in records))
    (args.output_dir/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    print(json.dumps({key:result[key] for key in ('status','experiment_count','selection_passed_count','holdout_opened')}),flush=True)


if __name__ == '__main__':
    main()
