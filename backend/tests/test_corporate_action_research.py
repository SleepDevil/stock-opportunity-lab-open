import importlib.util
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def corporate(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('corporate_research', scripts / 'corporate_action_research.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rows():
    return [{'SECURITY_CODE': '600000', 'NOTICE_DATE': '2026-05-20', 'EQUITY_RECORD_DATE': '2026-05-27',
             'EX_DIVIDEND_DATE': '2026-05-28', 'REPORT_DATE': period, 'PRETAX_BONUS_RMB': cash,
             'BONUS_RATIO': None, 'IT_RATIO': None, 'BONUS_IT_RATIO': None}
            for period, cash in [('2025-12-31', 5.6), ('2026-03-31', 14.1)]]


def test_two_report_components_on_one_ex_date_are_both_real_dividends(corporate):
    actions = corporate.action_records(pd.DataFrame(rows()))['600000']
    assert sum(a['cash_per_original_share'] for a in actions) == pytest.approx(1.97)
    assert corporate.historical_cash_yield(actions, '20260528', 10) == 0
    assert corporate.historical_cash_yield(actions, '20260529', 10) == pytest.approx(19.7)
    with pytest.raises(ValueError, match='Duplicate'):
        corporate.action_records(pd.DataFrame([*rows(), rows()[0]]))


def trade(entry='20260527', exit_='20260528'):
    return {'status': 'closed', 'entry_date': entry, 'entry_execution': {'fill_price': 10},
            'exit_execution': {'date': exit_}, 'net_return_pct': -2, 'pnl_r': -.5, 'curve': []}


def test_cash_is_attributed_only_when_stock_was_owned_at_the_record_close(corporate):
    actions = corporate.action_records(pd.DataFrame(rows()))['600000']
    result = corporate.attribute_cash_income(trade(), actions, .0003)
    assert result['cash_income_per_share'] == pytest.approx(1.576)
    assert result['dividend_tax_per_share'] == pytest.approx(.394)
    assert result['net_return_pct'] == pytest.approx(-2 + 1.576 / 10.003 * 100)
    assert corporate.attribute_cash_income(trade(entry='20260528'), actions, .0003)['cash_income_per_share'] == 0
    assert corporate.attribute_cash_income(trade(exit_='20260527'), actions, .0003)['cash_income_per_share'] == 0


def test_future_quotes_do_not_enter_historical_cash_yield(corporate):
    actions = corporate.action_records(pd.DataFrame(rows()))['600000']
    before = corporate.historical_cash_yield(actions, '20260601', 10)
    actions.append(dict(actions[0], ex_date='20260810', cash_per_original_share=100))
    assert corporate.historical_cash_yield(actions, '20260601', 10) == before


def test_unsupported_share_distribution_is_exposed_for_the_promotion_gate(corporate):
    actions = corporate.action_records(pd.DataFrame(rows()))['600000']
    actions[0]['total_new_shares_per_original_share'] = 1
    result = corporate.attribute_cash_income(trade(), actions, .0003)
    assert result['corporate_action_audit_count'] == 1
    assert result['cash_income_per_share'] == pytest.approx(1.376)
    assert result['shares_per_initial_share'] == 2
    with pytest.raises(ValueError, match='curve'):
        corporate.attribute_cash_income(dict(trade(), curve=[{}]), actions, .0003)


def test_same_day_share_components_use_the_same_original_share_base(corporate):
    actions = corporate.action_records(pd.DataFrame(rows()))['600000']
    actions += [dict(actions[0], ex_date='20260620', cash_per_original_share=0, total_new_shares_per_original_share=1),
                dict(actions[1], ex_date='20260620', cash_per_original_share=0, total_new_shares_per_original_share=.5)]
    assert corporate.historical_cash_yield(actions, '20260625', 10) == pytest.approx(1.97 / 2.5 / 10 * 100)


def test_forward_performance_columns_are_ignored_and_negative_cash_is_rejected(corporate):
    frame = pd.DataFrame(rows())
    before = corporate.action_records(frame)
    frame['D10_CLOSE_ADJCHRATE'] = [1000, -99]
    assert corporate.action_records(frame) == before
    frame.loc[0, 'PRETAX_BONUS_RMB'] = -1
    with pytest.raises(ValueError, match='nonnegative'):
        corporate.action_records(frame)


def price_frame():
    dates = pd.bdate_range('2026-05-20', periods=6).strftime('%Y-%m-%d').tolist()
    return pd.DataFrame({'日期': dates, '开盘': [10.0]*6, '收盘': [10.0]*6,
                         '最高': [10.1]*6, '最低': [9.9]*6, '成交量': [1000]*6})


def action():
    return {'symbol':'600000','declared_on':'20260520','record_date':'20260526','ex_date':'20260527',
            'report_period':'20260331','cash_per_original_share':.5,'bonus_per_original_share':0,
            'capitalization_per_original_share':0,'total_new_shares_per_original_share':0,'timeline_verified':True}


def test_cash_ex_date_does_not_become_an_oversold_price_signal(corporate):
    f=price_frame()
    f.loc[5, ['开盘','收盘','最高','最低']] -= .5
    result=corporate.total_return_indicators('600000', f, [action()])
    assert result.iloc[-1]['收盘'] == 9.5
    assert result.iloc[-1]['昨收'] == 9.5
    assert result.iloc[-1]['r1'] == pytest.approx(0)
    assert result.iloc[-1]['total_return_close'] == pytest.approx(10)
    assert result.iloc[-1]['adjustment_known']


def test_share_distribution_preserves_value_and_does_not_create_volume_expansion(corporate):
    f=price_frame()
    f.loc[5, ['开盘','收盘','最高','最低']] /= 2
    f.loc[5,'成交量'] = 2000
    a=dict(action(), cash_per_original_share=0, capitalization_per_original_share=1,total_new_shares_per_original_share=1)
    result=corporate.total_return_indicators('600000', f, [a])
    assert result.iloc[-1]['r1'] == pytest.approx(0)
    assert result.iloc[-1]['volume_ratio5'] == pytest.approx(1)
    assert result.iloc[-1]['昨收'] == pytest.approx(5)


def test_future_dividend_cannot_rewrite_earlier_indicators(corporate):
    f=price_frame()
    before=corporate.total_return_indicators('600000',f,[])
    after=corporate.total_return_indicators('600000',f,[dict(action(), record_date='20260629',ex_date='20260630')])
    pd.testing.assert_frame_equal(before,after)
