from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import decision_features


def test_leaderboard_uses_only_previously_published_days_and_ignores_forward_returns():
    records = [
        {'SECURITY_CODE': '000001', 'TRADE_DATE': '2026-06-01 00:00:00', 'BILLBOARD_NET_AMT': 20, 'BILLBOARD_BUY_AMT': 70, 'BILLBOARD_SELL_AMT': 50, 'ACCUM_AMOUNT': 200, 'D1_CLOSE_ADJCHRATE': 999},
        {'SECURITY_CODE': '000001', 'TRADE_DATE': '2026-06-02 00:00:00', 'BILLBOARD_NET_AMT': -9999},
    ]
    book = decision_features.LeaderboardHistory(records, [], ['20260601', '20260602', '20260603'])
    f = book.as_of('000001', '20260602')
    assert f['lhb_trade_date'] == '20260601'
    assert f['lhb_net_ratio'] == 10
    assert not any('D1' in key for key in f)


def test_multiple_reasons_do_not_multiply_the_same_flow():
    row = {'SECURITY_CODE': '000001', 'TRADE_DATE': '2026-06-01', 'BILLBOARD_NET_AMT': 20, 'BILLBOARD_BUY_AMT': 70, 'BILLBOARD_SELL_AMT': 50, 'ACCUM_AMOUNT': 200}
    book = decision_features.LeaderboardHistory([row, {**row, 'EXPLAIN': 'another listing reason'}], [], ['20260601', '20260602'])
    assert book.as_of('000001', '20260602')['lhb_net_ratio'] == 10


def test_tencent_daily_fields_have_explicit_money_and_volume_units():
    row = ['2026-06-01', '10', '11', '12', '9', '10000', {}, '2.5', '1100']
    f = decision_features.tencent_day_factors(row)
    assert f['amount'] == 11_000_000
    assert f['volume_shares'] == 1_000_000
    assert f['turnover'] == 2.5


def test_invalid_amount_does_not_become_a_liquidity_signal():
    row = ['2026-06-01', '10', '11', '12', '9', '10000', {}, '2.5', '1100000']
    assert decision_features.tencent_day_factors(row) is None
