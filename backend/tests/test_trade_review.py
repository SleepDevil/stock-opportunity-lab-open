from copy import deepcopy

import pandas as pd

from app.config import AppConfig
from app.services import learning, trade_review
from app.services.recommendation_trade_execution import ExecutionStrategy, strategy_snapshot


def review(net=2, reason='take_profit', scope='original_report'):
    return trade_review.build_review(candidate=pd.Series({'机会标签': '超跌反弹', '换手率': 5, '名称题材': '名称·东方'}),
        stock={'code': '000001', 'name': '样本', 'entry_date': '20260602', 'execution_outcome': {
            'status': 'closed', 'net_return_pct': net, 'entry_execution': {'fill_price': 10},
            'exit_execution': {'date': '20260603', 'reason_code': reason, 'fill_price': 10.2}}},
        report_date='20260601', scope=scope, strategy=strategy_snapshot(ExecutionStrategy()),
        evaluated_through='20260603', benchmark_rows={}, news_items=[
            {'published_at': '2026-06-04 10:00:00', 'title': '样本亏损公告', 'url': 'https://example.com/future'},
            {'published_at': '2026-06-02 10:00:00', 'title': '样本公告', 'url': 'https://example.com/known'}])


def test_factual_target_is_distinct_from_net_win_and_news_causality():
    row = review(net=-.1)
    assert row['classification'] == 'target'
    assert row['net_return_pct'] < 0
    assert len([e for e in row['evidence'] if e['kind'] == 'news']) == 1
    assert '尚未验证' in row['news_attribution']
    assert row['decision_snapshot']['换手率'] == 5
    assert not trade_review.snapshot(pd.Series({'换手率': float('inf')}))


def test_reviews_upsert_without_time_travel_or_source_mixing(tmp_path):
    config = AppConfig(data_dir=tmp_path, database_url=None)
    row = review()
    trade_review.save_reviews(config, [row, row, review(scope='historical_backfill')])
    earlier = deepcopy(row)
    earlier.update(evaluated_through='20260602', exit_date=None, classification='open', learning_eligible=False)
    earlier['outcome'].update(status='open', exit_execution=None)
    trade_review.save_reviews(config, [earlier])
    assert len(trade_review.read_reviews(config, '20260602')) == 0
    summary = trade_review.load_review_summary(config, '20260603')
    assert summary['total_records'] == 2
    assert all(g['mature_learning_count'] == 0 for g in summary['groups'])
    mature = trade_review.load_review_summary(config, '20260604')
    assert len(mature['groups']) == 2
    assert all(g['mature_learning_count'] == 1 for g in mature['groups'])


def test_complete_reviews_survive_incomplete_replays_at_same_or_later_cutoff(tmp_path):
    config = AppConfig(data_dir=tmp_path, database_url=None)
    original = review()
    missing = deepcopy(original)
    missing.update(classification='missing_data', learning_eligible=False, net_return_pct=None)
    missing['outcome']['net_return_pct'] = None
    trade_review.save_reviews(config, [missing])
    trade_review.save_reviews(config, [original])
    for cutoff in ('20260603', '20260604'):
        for status in ('not_filled', 'open', 'closed'):
            incomplete = deepcopy(original)
            incomplete.update(evaluated_through=cutoff, exit_date=None, classification='missing_data',
                              learning_eligible=False, net_return_pct=None)
            incomplete['outcome'].update(status=status, exit_execution=None, net_return_pct=None)
            trade_review.save_reviews(config, [incomplete])
            assert trade_review.read_reviews(config, '20260604') == [original]
            assert trade_review.load_review_summary(config, '20260604')['groups'][0]['metrics']['closed_count'] == 1
    corrected = deepcopy(original)
    corrected.update(evaluated_through='20260604', net_return_pct=3)
    corrected['outcome']['net_return_pct'] = 3
    trade_review.save_reviews(config, [corrected])
    assert trade_review.read_reviews(config, '20260604') == [corrected]


def test_trade_review_write_uses_valid_postgres_placeholders(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from psycopg.adapt import Transformer
    from psycopg._queries import PostgresQuery

    writes = []

    class PostgresConnection:
        __module__ = 'psycopg'

        def execute(self, sql, params):
            query = PostgresQuery(Transformer())
            query.convert(sql, params)
            writes.append(query)

    @contextmanager
    def connect(config):
        yield PostgresConnection()

    monkeypatch.setattr(trade_review.store, 'ensure_schema', lambda config: None)
    monkeypatch.setattr(trade_review.store, 'connect', connect)
    trade_review.save_reviews(AppConfig(data_dir=tmp_path, database_url=None), [review()])
    assert len(writes) == 1


def test_missing_prices_are_neither_success_nor_missed_learning():
    candidate = pd.Series({'交易板块代码': 'main', '机会标签': '反弹'})
    records = [dict(actual_date=day, entry_triggered=entered, close_return_pct=net, outcome='win',
                    features={'board_code': 'main', 'tag': '反弹'})
               for day, entered, net in [('20260601', True, 2), ('20260603', True, 3),
                                        ('20260602', False, None), ('20260602', True, None)]]
    signal = learning.candidate_learning_signal(candidate, records, as_of_date='20260603')
    assert signal['学习样本数'] == 1
    assert signal['学习平均收益%'] == 2


def test_completed_records_feed_only_same_policy_and_mature_date(tmp_path):
    config = AppConfig(data_dir=tmp_path, database_url=None)
    row = review(net=-1, reason='stop_loss')
    trade_review.save_reviews(config, [row, review(scope='historical_backfill')])
    assert not trade_review.completed_learning_records(config, '20260603')
    records = trade_review.completed_learning_records(config, '20260604')
    assert len(records) == 1
    candidate = pd.Series({'机会标签': '超跌反弹'})
    signal = learning.candidate_learning_signal(candidate, records, '20260604')
    assert signal['学习胜率%'] == 0
    assert signal['学习平均收益%'] == -1
    assert '完整交易净收益' in signal['学习提示']
    config.strategy.stop_loss = .02
    assert not trade_review.completed_learning_records(config, '20260604')


def test_daily_ledger_defaults_to_latest_buy_date_and_separates_sources(tmp_path):
    config = AppConfig(data_dir=tmp_path, database_url=None)
    rows = []
    for ident, code, signal, entry, exit_day, scope in [
        ('first', '000001', '20260601', '20260602', '20260603', 'original_report'),
        ('second', '000002', '20260601', '20260602', '20260603', 'original_report'),
        ('overlap', '000001', '20260602', '20260603', '20260604', 'original_report'),
        ('latest', '000003', '20260603', '20260604', '20260605', 'original_report'),
        ('backfill', '000004', '20260601', '20260602', '20260603', 'historical_backfill')]:
        row = review(scope=scope)
        row.update(id=ident, code=code, report_date=signal, exit_date=exit_day, evaluated_through='20260605')
        row['outcome'].update(symbol=code, report_date=signal, entry_date=entry)
        row['outcome']['exit_execution']['date'] = exit_day
        rows.append(row)
    trade_review.save_reviews(config, rows)
    key = rows[0]['strategy_key']
    latest = trade_review.load_trade_ledger(config, as_of_date='20260606', strategy_key=key)
    assert latest['buy_date'] == '20260604'
    assert [row['code'] for row in latest['records']] == ['000003']
    assert latest['overlap_skipped'] == 1
    day = trade_review.load_trade_ledger(config, as_of_date='20260606', buy_date='20260602', strategy_key=key)
    assert [row['code'] for row in day['records']] == ['000001', '000002']
    assert day['day_metrics']['filled_count'] == 2
    assert all('quantity' not in row['outcome'] for row in day['records'])
    assert day['records'][0]['outcome']['entry_execution']['fill_price'] == 10
    empty = trade_review.load_trade_ledger(config, as_of_date='20260606', buy_date='20260605', strategy_key=key)
    assert empty['records'] == []


def test_daily_ledger_returns_every_stock_and_rejects_future_dates(tmp_path, monkeypatch):
    import pytest
    from app import main
    config = AppConfig(data_dir=tmp_path, database_url=None)
    rows = []
    for index in range(30):
        row = review()
        row.update(id=f'daily-{index}', code=f'{index:06d}')
        row['outcome']['symbol'] = row['code']
        rows.append(row)
    trade_review.save_reviews(config, rows)
    monkeypatch.setattr(main, 'CONFIG', config)
    payload = main.trade_review_trades(as_of_date='20260604', buy_date='20260602', strategy_key=rows[0]['strategy_key'])
    assert len(payload['records']) == 30
    assert payload['records'][0]['decision_snapshot']['机会标签'] == '超跌反弹'
    with pytest.raises(ValueError, match='不能晚于'):
        trade_review.load_trade_ledger(config, as_of_date='20260604', buy_date='20260605')
    with pytest.raises(ValueError, match='来源无效'):
        trade_review.load_trade_ledger(config, as_of_date='20260604', scope="original_report' OR 1=1")


def test_saved_trade_queries_filter_all_restricted_board_codes_and_recompute_metrics(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    config = AppConfig(data_dir=tmp_path, database_url=None)
    rows = []
    for code, net in [('600267', -1), ('000001', 2), ('300007', 8), ('301001', 8), ('302001', 8),
                      ('688001', 8), ('689001', 8), ('430001', 8), ('830001', 8), ('920001', 8)]:
        row = review(net=net)
        row.update(id=code, code=code)
        row['outcome']['symbol'] = code
        row['decision_snapshot']['交易板块代码'] = 'main'
        rows.append(row)
    trade_review.save_reviews(config, rows)
    monkeypatch.setattr(main, 'CONFIG', config)
    client = TestClient(main.app)
    query = 'as_of_date=20260604&exclude_boards=startup&exclude_boards=star&exclude_boards=bse'
    ledger = client.get('/api/trade-reviews/trades?' + query + '&buy_date=20260602').json()
    assert {row['code'] for row in ledger['records']} == {'600267', '000001'}
    assert ledger['day_metrics']['closed_count'] == 2
    assert ledger['day_metrics']['win_count'] == 1
    assert ledger['board_filter']['excluded_on_day_count'] == 8
    summary = client.get('/api/trade-reviews?' + query).json()
    assert summary['groups'][0]['metrics']['closed_count'] == 2
    assert summary['groups'][0]['metrics']['expectancy_pct'] == .5
    assert {r['code'] for r in summary['recent_records']} == {'600267', '000001'}
    assert len(trade_review.read_reviews(config, '20260604')) == 10
    assert len(client.get('/api/trade-reviews/trades?as_of_date=20260604').json()['records']) == 10
