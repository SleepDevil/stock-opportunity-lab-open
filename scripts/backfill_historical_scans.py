"""Rescan missing dates from dated historical inputs without rewriting original reports."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

import corporate_action_research as corporate
import parse_industry_archive as industry
from app.config import AppConfig
from app.models import ScreenResponse
from app.services.ai import build_payload
from app.services.data_provider import normalize_rebuilt_spot_frame
from app.services.recommendation_performance import load_window_reports, normalize_daily_frame
from app.services.screen_report_store import save_screen_report_snapshot
from app.services.screener import run_screen
from app.utils import json_records


VINTAGE = '20260603'


def circulating_share_frame(records):
    frame = pd.DataFrame(records)
    if not {'date','amount'} <= set(frame):
        raise ValueError('Historical circulating-share rows require date and amount')
    frame = frame[['date','amount']].rename(columns={'amount':'outstanding_share'})
    frame['date'] = pd.to_datetime(frame['date'],errors='raise')
    frame['outstanding_share'] = pd.to_numeric(frame['outstanding_share'],errors='raise')*10000
    if frame.empty or not np.isfinite(frame['outstanding_share']).all() or (frame['outstanding_share']<0).any():
        raise ValueError('Historical circulating shares must be finite and nonnegative')
    return frame.sort_values('date')


def historical_rows(code, reference, source, wanted_dates, actions, archives):
    frame = source.rename(columns={'date':'日期','open':'开盘','close':'收盘','high':'最高','low':'最低',
                                   'volume':'成交量','amount':'成交额'})
    frame = frame.copy()
    frame = frame[pd.to_numeric(frame['收盘'],errors='coerce').gt(0)]
    frame['成交量'] = frame['成交量'] / 100
    adjusted = corporate.total_return_indicators(code, frame, actions)
    share_events = defaultdict(float)
    for action in actions:
        if action['timeline_verified']:
            share_events[action['ex_date']] += max(action['total_new_shares_per_original_share'],
                                                   action['bonus_per_original_share'] + action['capitalization_per_original_share'])
    result = []
    for row in adjusted.to_dict('records'):
        day = row['date_key']
        if day not in wanted_dates or not row['adjustment_known'] or row['成交量'] <= 0:
            continue
        shares = row.get('outstanding_share')
        if not np.isfinite(shares) or shares <= 0 or not np.isfinite(row['volume_ratio5']):
            continue
        member = industry.classification_as_of(archives, day).get(code)
        name = (member['名称'] if member and member['分类公告日期'] > VINTAGE else reference['名称'])
        close, previous = row['收盘'], row['昨收']
        factor = np.prod([1 + value for date, value in share_events.items() if VINTAGE < date <= day])
        result.append((day, {
            '代码':code,'名称':name,'最新价':close,'今开':row['开盘'],'最高':row['最高'],'最低':row['最低'],
            '昨收':previous,'涨跌额':close-previous,'涨跌幅':(close/previous-1)*100,
            '成交量':row['成交量'],'成交额':row['成交额'],'换手率':row['成交量']*100/shares*100,
            '量比':row['volume_ratio5'],'60日涨跌幅':row['r60'],
            '总市值':float(reference['总市值'])/float(reference['最新价'])*factor*close,
            '流通市值':shares*close,
        }))
    return result


class HistoricalProvider:
    def __init__(self, snapshots):
        self.snapshots = snapshots

    def spot(self, trade_date, refresh=False):
        return self.snapshots[trade_date].copy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ['data-dir','history-dir','universe','actions','industry-archives','output-dir']:
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--end-date', default='20261107')
    parser.add_argument('--lookback-days', type=int, default=62)
    args = parser.parse_args()
    config = AppConfig(data_dir=args.data_dir.resolve(), database_url=None)
    start = (datetime.strptime(args.end_date,'%Y%m%d')-timedelta(days=args.lookback_days-1)).strftime('%Y%m%d')
    originals = load_window_reports(config,start,args.end_date)
    index_paths = sorted(config.history_dir.glob('index_sh000001_*.csv'))
    index = normalize_daily_frame(pd.concat([pd.read_csv(p) for p in index_paths],ignore_index=True))
    trading_dates = sorted(set(index.loc[index['date_key'].between(start,args.end_date),'date_key']))
    wanted = set(trading_dates)-set(originals)
    if not wanted:
        print('All available trading dates already have reports',flush=True)
        return
    args.output_dir.mkdir(parents=True,exist_ok=True)
    universe = pd.read_csv(args.universe,dtype={'代码':str})
    universe = universe[universe['代码'].str.fullmatch(r'(?:00|30|60|68)\d{4}')].drop_duplicates('代码')
    universe = universe[pd.to_numeric(universe['最新价'],errors='coerce').gt(0)]
    protocol = {'generation_source':'historical_backfill','missing_dates':sorted(wanted),'original_dates':sorted(originals),
                'scan_parameters':config.screen.__dict__,'trade_parameters':config.strategy.__dict__,
                'universe_vintage':VINTAGE,'universe_count':len(universe),'scope':'Fixed historically archived mainland universe; Beijing stocks omitted where this source has no history',
                'inputs':'Actual Sina unadjusted OHLC/amount/volume; circulating shares join backward by effective date; verified ordinary distributions correct ex-right reference and volume',
                'limitations':['Total cap estimates June3 implied shares plus known ordinary distributions; financing/reorganization changes and between-archive ST transitions still require audit',
                               'Historical rescan uses current rules and is not an original recommendation or an independent strategy-validation result'],
                'source_hashes':{str(Path(m.__file__)):hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
                                 for m in [corporate,industry]},
                'input_hashes':{str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in [args.universe,args.actions]},
                'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    (args.output_dir/'protocol_pre_scan.json').write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+'\n')
    actions = corporate.action_records(pd.read_csv(args.actions,dtype={'SECURITY_CODE':str}))
    archives = industry.load_classification_archives(args.industry_archives)
    daily, missing, history_inputs = defaultdict(list), [], {}
    for i, reference in enumerate(universe.to_dict('records'),1):
        code = reference['代码'];path = args.history_dir/f'{code}.csv'
        if not path.exists():
            missing.append(code)
            continue
        source = pd.read_csv(path)
        if not source['outstanding_share'].notna().any():
            raise ValueError(f'Historical circulating shares missing for {code}')
        for day,row in historical_rows(code,reference,source,wanted,actions.get(code,[]),archives):
            daily[day].append(row)
        history_inputs[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        execution = source.rename(columns={'date':'日期','open':'开盘','close':'收盘','high':'最高','low':'最低',
                                          'volume':'成交量','amount':'成交额','turnover_pct':'换手率'})
        execution['成交量'] = execution['成交量']/100
        execution['股票代码'] = code
        execution.to_csv(config.history_dir/f'{code}_20260301_20261106_none.csv',index=False)
        if i%500==0:print('Prepared histories',i,len(universe),flush=True)
    counts = {day:len(daily[day]) for day in wanted}
    (args.output_dir/'input_audit.json').write_text(json.dumps({'coverage':counts,'missing_symbols':missing,
        'history_hashes':history_inputs},ensure_ascii=False,indent=2)+'\n')
    if any(count < len(universe)*.9 for count in counts.values()):
        raise ValueError(f'Historical input coverage below90%: {counts}')
    provider = HistoricalProvider({day:normalize_rebuilt_spot_frame(pd.DataFrame(rows)) for day,rows in daily.items()})
    results = []
    for day in sorted(wanted):
        if day in load_window_reports(config,day,day):
            continue
        result = run_screen(provider=provider,config=config,trade_date=day,refresh=False,limit=30,enrich=False,
                            include_trends=False,require_complete_factors=True)
        generated = datetime.now(timezone.utc).isoformat()
        metadata = {'generation_source':'historical_backfill','generated_at':generated,'trade_date':day,
                    'source':'Sina dated OHLC/amount/circulating shares','universe_vintage':VINTAGE,
                    'input_rows':counts[day],'limitations':protocol['limitations']}
        snapshot = ScreenResponse(trade_date=day,generation_source='historical_backfill',generated_at=generated,
            raw_count=result.raw_count,filtered_count=result.filtered_count,target_count=result.target_count,
            board_excluded_count=result.board_excluded_count,excluded_boards=result.excluded_boards,
            candidates=json_records(result.candidates),targets=json_records(result.targets),report_paths=result.report_paths,
            ai_payload={**build_payload(config,day,result.candidates),'historical_backfill':metadata},
            analysis=f"历史补扫：以 {day} 当时已可见的历史数据，按当前筛选条件重建。扫描 {result.raw_count} 只，入围 {result.filtered_count} 只，展示 {len(result.candidates)} 只。总市值按历史股本估算，不能作为当时的真实推荐或独立验证成绩。")
        (config.reports_dir/f'screen_{day}.backfill.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n')
        save_screen_report_snapshot(config,snapshot.model_dump(mode='json'),generation_source='historical_backfill',generated_at=generated)
        provider.snapshots[day].to_csv(config.raw_dir/f'spot_{day}.csv',index=False)
        item = {'date':day,'raw_count':result.raw_count,'filtered_count':result.filtered_count,'candidates':len(result.candidates)}
        results.append(item);print(json.dumps(item),flush=True)
    final = {'status':'completed','backfilled_dates':results,'original_dates_preserved':sorted(originals),
             'remaining_missing':sorted(set(trading_dates)-set(load_window_reports(config,start,args.end_date)))}
    (args.output_dir/'result.json').write_text(json.dumps(final,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(final,ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
