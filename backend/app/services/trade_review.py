"""Durable complete-trade evidence, separated by source and frozen execution rule."""
from __future__ import annotations

from collections import Counter, defaultdict
import math
import re
from typing import Any

import pandas as pd

from app.config import AppConfig
from app.services import learning_store as store
from app.services.news_theme import load_news_theme_scan, sources_as_of
from app.services.recommendation_trade_execution import ExecutionStrategy, summarize_outcomes
from app.services.screener import classify_board, normalize_board_filters
from app.utils import normalize_trade_date


DECISION_FIELDS = ('score', '机会标签', '交易板块代码', '行业', '最新价', '涨跌幅', '成交额', '换手率',
    '量比', '60日涨跌幅', '名称题材', '名称联动确认', '计划低吸价', '计划买入上限', '高开放弃价',
    '止损参考价', '第一止盈价', '板块涨跌幅', '营收同比%', '归母净利润同比%')
LABELS = {'target': '目标价成交', 'stop': '止损退出', 'profitable_exit': '盈利退出但未达目标',
    'loss_exit': '退出亏损但未触发止损', 'flat_exit': '退出持平', 'open': '持仓未结束',
    'unfilled': '计划未成交', 'pending': '等待买入日', 'missing_data': '行情缺失'}


def finite(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def snapshot(candidate):
    result = {}
    for key in DECISION_FIELDS:
        value = candidate.get(key)
        if value is None or pd.isna(value):
            continue
        if isinstance(value, (int, float)) and not math.isfinite(value):
            continue
        result[key] = value.item() if hasattr(value, 'item') else value
    return result


def build_review(*, candidate, stock, report_date, scope, strategy, evaluated_through, benchmark_rows,
                 news_items=()):
    outcome = dict(stock.get('execution_outcome') or {})
    code, name = str(stock['code']).zfill(6), stock['name']
    decision = snapshot(candidate)
    outcome.update(symbol=code, name=name, report_date=report_date, entry_date=stock.get('entry_date'))
    exit_event, entry_event = outcome.get('exit_execution') or {}, outcome.get('entry_execution') or {}
    reason = str(exit_event.get('reason_code') or '')
    net = finite(outcome.get('net_return_pct'))
    status = outcome.get('status')
    missing_path = any(e.get('reason') == 'missing_price' for e in outcome.get('unfilled_events', []))
    if status == 'closed' and net is not None:
        classification = ('target' if 'take_profit' in reason else 'stop' if 'stop_loss' in reason
                          else 'profitable_exit' if net > 0 else 'loss_exit' if net < 0 else 'flat_exit')
    elif status == 'closed':
        classification = 'missing_data'
    elif status == 'open':
        classification = 'open'
    elif status == 'pending_entry':
        classification = 'pending'
    elif stock.get('status') == 'no_entry_price' or 'missing' in str(entry_event.get('reason_code', '')):
        classification = 'missing_data'
    else:
        classification = 'unfilled'
    evidence = [{'kind': 'execution', 'text': exit_event.get('reason_label') or entry_event.get('reason_label')
                 or LABELS[classification], 'date': exit_event.get('date') or stock.get('entry_date')}]
    if outcome.get('ambiguous_intraday'):
        evidence.append({'kind': 'path', 'text': '同日同时触及止盈止损，日线无法确定先后，按止损优先回放。'})
    if outcome.get('unfilled_events'):
        evidence.append({'kind': 'execution', 'text': '退出曾受封板、停牌或缺价限制，实际成交延后。'})
    if missing_path:
        evidence.append({'kind': 'data_quality', 'text': '持有期间有缺失行情，无法完整还原价格路径，此笔不进入学习与胜率。'})
    entry_day, exit_day = stock.get('entry_date'), exit_event.get('date')
    index_open = finite((benchmark_rows.get(entry_day) or {}).get('开盘'))
    index_close = finite((benchmark_rows.get(exit_day) or {}).get('收盘'))
    if index_open and index_close:
        evidence.append({'kind': 'market', 'text': f'持有期间上证指数开盘至退出日收盘变化 {(index_close / index_open - 1) * 100:.2f}%。',
                         'date': exit_day})
    end = exit_day or evaluated_through
    for item in news_items:
        published = str(item.get('published_at') or '')[:10].replace('-', '')
        text = str(item.get('title') or '') + str(item.get('summary') or '')
        if report_date <= published <= end and (code in text or len(name) >= 2 and name in text):
            evidence.append({'kind': 'news', 'text': item.get('title'), 'date': published, 'url': item.get('url'),
                             'causal_status': '时间相关证据，尚未证实导致本次盈亏'})
    conditions = [f'信号：{tag}' for tag in re.split(r'[、,，;/|]', str(decision.get('机会标签') or '')) if tag.strip()]
    if decision.get('行业'):
        conditions.append(f'行业：{decision["行业"]}')
    if decision.get('名称联动确认'):
        conditions.append('存在名称联动')
    strategy_key = store.stable_id('rule', strategy)
    outcome.pop('curve', None)
    return {'id': store.stable_id('review', scope, report_date, code, strategy_key, decision),
        'report_date': report_date, 'code': code, 'name': name, 'scope': scope, 'strategy_key': strategy_key,
        'strategy': strategy, 'evaluated_through': evaluated_through, 'exit_date': exit_day,
        'classification': classification, 'classification_label': LABELS[classification],
        'net_return_pct': net if status == 'closed' else None, 'outcome': outcome,
        'decision_snapshot': decision, 'conditions': conditions, 'evidence': evidence,
        'learning_eligible': status == 'closed' and net is not None and not any(
            e.get('reason') == 'missing_price' for e in outcome.get('unfilled_events', [])),
        'reflection': '保留入场时的量价、名称与行业条件，与同规则成功和失败交易比较；相关性须另做时间外验证。',
        'news_attribution': '有新闻时间证据，因果尚未验证' if any(e['kind'] == 'news' for e in evidence)
                            else '缺少该交易期间的公司新闻证据，暂不能判断是否受利空影响。'}


def persist_reviews(config, cohorts, reports, strategy, evaluated_through, benchmark_rows):
    records = []
    news_by_id = {}
    if cohorts:
        start = min(c['report_date'] for c in cohorts)
        for day in sorted({start, *benchmark_rows}):
            if not start <= day <= evaluated_through:
                continue
            news = load_news_theme_scan(config, day) or {}
            for item in sources_as_of(news.get('source_items') or [], day):
                news_by_id[item.get('id') or item.get('url') or store.dump_json(item)] = item
    for cohort in cohorts:
        day = cohort['report_date']
        source = reports[day]
        candidates = {str(row['代码']).zfill(6): row for _, row in source.iterrows()}
        for stock in cohort.get('stocks', []):
            if stock['code'] not in candidates:
                continue
            records.append(build_review(candidate=candidates[stock['code']], stock=stock, report_date=day,
                scope='historical_backfill' if cohort.get('is_backfill') else 'original_report', strategy=strategy,
                evaluated_through=evaluated_through, benchmark_rows=benchmark_rows, news_items=list(news_by_id.values())))
    save_reviews(config, records)
    return {'status': 'persisted', 'record_count': len(records),
            'closed_count': sum(r['learning_eligible'] for r in records)}


def save_reviews(config: AppConfig, records: list[dict[str, Any]]):
    store.ensure_schema(config)
    complete_pattern = '%"learning_eligible":true%'
    with store.connect(config) as conn:
        for record in records:
            # Use canonical compact JSON to reject cache-loss downgrades atomically on both databases.
            store.execute(conn, '''INSERT INTO trade_reviews
                (id, report_date, symbol, scope, strategy_key, evaluated_through, exit_date, record_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET evaluated_through=excluded.evaluated_through,
                exit_date=excluded.exit_date, record_json=excluded.record_json, updated_at=excluded.updated_at
                WHERE excluded.evaluated_through >= trade_reviews.evaluated_through
                    AND (excluded.record_json LIKE ? OR trade_reviews.record_json NOT LIKE ?)''',
                (record['id'], record['report_date'], record['code'], record['scope'], record['strategy_key'],
                 record['evaluated_through'], record.get('exit_date'), store.dump_json(record), store.timestamp(),
                 complete_pattern, complete_pattern))


def read_reviews(config: AppConfig, as_of_date: str | None = None, *, scope=None, strategy_key=None):
    cutoff = normalize_trade_date(as_of_date)
    store.ensure_schema(config)
    filters, params = [], [cutoff, cutoff, cutoff]
    for column, value in (('scope', scope), ('strategy_key', strategy_key)):
        if value is not None:
            filters.append(f'{column} = ?')
            params.append(value)
    where = ''.join(' AND ' + value for value in filters)
    with store.connect(config) as conn:
        rows = store.execute(conn, '''SELECT record_json FROM trade_reviews WHERE report_date <= ?
            AND (evaluated_through <= ? OR exit_date < ?)''' + where + ' ORDER BY report_date DESC, id',
            tuple(params)).fetchall()
    return [store.load_json(store.row_value(row, 'record_json'), {}) for row in rows]


def independent_reviews(rows):
    selected, busy = [], {}
    for row in sorted(rows, key=lambda r: (r['outcome'].get('entry_date') or r['report_date'], r['report_date'], r['code'])):
        outcome = row['outcome']
        entry = outcome.get('entry_date') or row['report_date']
        if outcome.get('status') in ('closed', 'open'):
            if entry <= busy.get(row['code'], ''):
                continue
            busy[row['code']] = row.get('exit_date') or '99999999'
        selected.append(row)
    return selected


def review_metrics(rows):
    eligible = [r for r in rows if r['outcome'].get('status') != 'closed' or r['learning_eligible']]
    result = summarize_outcomes([r['outcome'] for r in eligible])
    result['incomplete_closed_count'] = len(rows) - len(eligible)
    result['target_fill_count'] = sum(r['classification'] == 'target' for r in eligible)
    result['target_fill_rate_pct'] = (result['target_fill_count'] / result['closed_count'] * 100
                                      if result['closed_count'] else None)
    return result


def load_review_summary(config: AppConfig, as_of_date: str | None = None, limit=20, exclude_boards=None):
    cutoff = normalize_trade_date(as_of_date)
    rows = read_reviews(config, cutoff)
    excluded = normalize_board_filters(exclude_boards)
    excluded_count = sum(classify_board(row['code'])[0] in excluded for row in rows)
    rows = [row for row in rows if classify_board(row['code'])[0] not in excluded]
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row['scope'], row['strategy_key'])].append(row)
    groups = []
    for (scope, key), records in grouped.items():
        independent = independent_reviews(records)
        completed = [r for r in independent if r['learning_eligible'] and r['exit_date'] < cutoff]
        conditions = sorted({tag for r in completed for tag in r['conditions']})
        patterns = [{'condition': tag, **review_metrics([r for r in completed if tag in r['conditions']])}
                    for tag in conditions]
        groups.append({'scope': scope, 'strategy_key': key, 'strategy': records[0]['strategy'],
            'metrics': review_metrics(independent), 'mature_learning_count': len(completed),
            'overlap_skipped': len(records) - len(independent),
            'classifications': dict(Counter(r['classification_label'] for r in independent)),
            'patterns': sorted(patterns, key=lambda p: p['closed_count'], reverse=True)[:10]})
    return {'status': 'ready', 'as_of_date': cutoff, 'total_records': len(rows), 'groups': groups,
        'board_filter': {'excluded_boards': excluded, 'excluded_count': excluded_count},
        'recent_records': sorted(rows, key=lambda r: (r['report_date'], r['code']), reverse=True)[:limit],
        'learning_rule': '仅使用退出日期严格早于决策日期的完整交易；同股重叠持仓去重，规则与历史补扫分别统计。',
        'activation': '模式统计为研究证据，尚未自动替换推荐规则。'}


def completed_learning_records(config: AppConfig, as_of_date: str):
    policy = config.strategy
    expected_hash = ExecutionStrategy(version=policy.recommendation_replay_version,
        stop_loss_pct=policy.stop_loss, take_profit_pct=policy.take_profit,
        max_holding_days=policy.max_holding_days, fee_rate=policy.commission_rate,
        slippage_rate=policy.slippage_rate, sell_stamp_tax_rate=policy.sell_stamp_tax_rate).config_hash()
    rows = [r for r in read_reviews(config, as_of_date) if r['scope'] == 'original_report'
            and r['strategy'].get('config_hash') == expected_hash]
    result = []
    for row in independent_reviews(rows):
        if not row['learning_eligible'] or not row.get('exit_date') or row['exit_date'] >= normalize_trade_date(as_of_date):
            continue
        f = row['decision_snapshot']
        result.append({'record_type': 'complete_trade', 'actual_date': row['exit_date'], 'entry_triggered': True,
            'close_return_pct': row['net_return_pct'], 'outcome': 'win' if row['net_return_pct'] > 0
            else 'loss' if row['net_return_pct'] < 0 else 'flat', 'system_reasons': [row['classification_label']],
            'features': {'board_code': f.get('交易板块代码'), 'tag': f.get('机会标签'),
                         'sector': f.get('行业'), 'name_theme': f.get('名称联动确认')}})
    return result


def load_trade_ledger(config: AppConfig, *, as_of_date=None, scope='original_report', strategy_key=None, buy_date=None, exclude_boards=None):
    cutoff = normalize_trade_date(as_of_date)
    if scope not in ('original_report', 'historical_backfill'):
        raise ValueError('推荐来源无效。')
    chosen_day = normalize_trade_date(buy_date) if buy_date else None
    if chosen_day and chosen_day > cutoff:
        raise ValueError('买入日期不能晚于复盘截止日期。')
    records = read_reviews(config, cutoff, scope=scope, strategy_key=strategy_key)
    if not strategy_key and records:
        strategy_key = records[0]['strategy_key']
        records = [r for r in records if r['strategy_key'] == strategy_key]
    excluded = normalize_board_filters(exclude_boards)
    excluded_records = [row for row in records if classify_board(row['code'])[0] in excluded]
    records = [row for row in records if classify_board(row['code'])[0] not in excluded]
    independent = independent_reviews(records)
    by_day = defaultdict(list)
    pending = []
    for row in independent:
        entry_day = row['outcome'].get('entry_date')
        if entry_day and entry_day <= cutoff:
            by_day[entry_day].append(row)
        elif not entry_day:
            pending.append(row)
    dates = sorted(by_day, reverse=True)
    chosen_day = chosen_day or (dates[0] if dates else None)
    day_rows = sorted(by_day.get(chosen_day, []), key=lambda r: (-finite(r['decision_snapshot'].get('score'))
        if finite(r['decision_snapshot'].get('score')) is not None else 0, r['code']))
    days = [{'date': day, 'attempt_count': len(by_day[day]),
             'filled_count': sum(r['outcome'].get('status') in ('closed', 'open') for r in by_day[day])} for day in dates]
    return {'as_of_date': cutoff, 'scope': scope, 'strategy_key': strategy_key, 'buy_date': chosen_day,
        'board_filter': {'excluded_boards': excluded, 'excluded_count': len(excluded_records),
            'excluded_on_day_count': len({row['code'] for row in excluded_records if row['outcome'].get('entry_date') == chosen_day})},
        'days': days, 'records': day_rows, 'pending_count': len(pending),
        'day_metrics': review_metrics(day_rows), 'overlap_skipped': len(records) - len(independent),
        'quantity_basis': '历史回放按每股收益和等权名义资金计算，没有记录账户资金或股数。数量估算不改变回放收益。'}
