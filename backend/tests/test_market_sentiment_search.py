import importlib.util
from pathlib import Path

import pytest
import pandas as pd


@pytest.fixture
def sentiment(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('market_sentiment', scripts / 'search_market_sentiment.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bar(close, high, previous, volume=100):
    return {'收盘': close, '最高': high, '昨收': previous, '成交量': volume, 'r1': (close / previous - 1) * 100}


def test_profit_effect_uses_yesterdays_cohort_including_todays_losers(sentiment):
    indicators = {'600001': {'20260604': bar(11, 11, 10), '20260605': bar(10, 11, 11)},
                  '600002': {'20260604': bar(10, 11, 10), '20260605': bar(11, 11, 10)}}
    daily = sentiment.daily_speculation(indicators, {})
    assert daily['20260604']['failed_limit_share'] == .5
    assert daily['20260605']['previous_limit_count'] == 1
    assert daily['20260605']['previous_limit_median'] == pytest.approx(-100 / 11)
    assert daily['20260605']['previous_limit_breadth'] == 0
    indicators['600001']['20260608'] = bar(99, 100, 10)
    pd.testing.assert_series_equal(pd.Series(sentiment.daily_speculation(indicators, {})['20260605']),
                                   pd.Series(daily['20260605']))


def test_missing_prior_winners_reduce_coverage_and_are_not_replaced(sentiment):
    indicators = {'600001': {'20260604': bar(11, 11, 10)},
                  '600002': {'20260604': bar(11, 11, 10), '20260605': bar(12, 12, 11)}}
    day = sentiment.daily_speculation(indicators, {})['20260605']
    assert day['previous_limit_count'] == 2
    assert day['previous_limit_coverage'] == .5
    assert day['previous_limit_breadth'] == .5


def test_name_signal_conjunction_requires_both_sources(sentiment):
    samples = [{'symbol': 'a', 'report_date': '20260605',
                'features': {'events': {'name_leader': 5, 'first_limit_up': 10}, 'close': 11, 'prior_high20': 10}},
               {'symbol': 'b', 'report_date': '20260605',
                'features': {'events': {'first_limit_up': 10}, 'close': 11, 'prior_high20': 10}}]
    sentiment.attach_sentiment(samples, {'20260605': {'limit_up_codes': {'a', 'b'}}})
    assert {'name_limit_leader', 'name_first_limit', 'name_breakout_leader'} <= samples[0]['features']['events'].keys()
    assert set(samples[1]['features']['events']) == {'first_limit_up'}


def test_heat_filters_require_coverage_and_control_failed_seals(sentiment):
    features = {'previous_limit_count': 15, 'previous_limit_coverage': 1, 'previous_limit_median': 2,
                'previous_limit_breadth': .7, 'previous_profit_median': -1,
                'failed_limit_share': .3, 'limit_down_count': 2}
    assert all(sentiment.sentiment_matches(features, key) for key in ('profit_effect', 'orderly_heat', 'profit_recovery'))
    assert not sentiment.sentiment_matches(dict(features, failed_limit_share=.5), 'orderly_heat')
    assert not sentiment.sentiment_matches(dict(features, previous_limit_coverage=.8), 'profit_effect')
    assert not sentiment.sentiment_matches(dict(features, previous_profit_median=1), 'profit_recovery')


def test_price_jump_above_limit_is_not_a_normal_limit_close(sentiment):
    daily = sentiment.daily_speculation({'600001': {'20260604': bar(12, 12, 10)}}, {})
    assert daily['20260604']['limit_up_count'] == 0
    assert daily['20260604']['failed_limit_share'] == 1
