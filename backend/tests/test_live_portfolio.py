from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from app.config import AppConfig
from app.main import app
from app.services.live_portfolio import (
    MAX_DAILY_PORTFOLIO_SNAPSHOTS,
    PORTFOLIO_WEBHOOK_TOKEN_ENV,
    _normalize_qmt_clock,
    apply_portfolio_snapshot,
    apply_trade_event,
    get_active_holding_codes,
    is_portfolio_owner_allowed,
    load_daily_portfolio_snapshots,
    load_live_portfolio,
    parse_trade_notification,
    portfolio_daily_snapshots_path,
    verify_portfolio_webhook_token,
)
from app.services.stock_quotes import SHANGHAI_TZ


@pytest.fixture(autouse=True)
def _isolate_test_database(monkeypatch) -> None:
    """确保所有实时持仓单测仅使用临时目录 SQLite，绝不连接外部或线上数据库。"""
    monkeypatch.delenv("STOCK_LAB_DATABASE_URL", raising=False)
    monkeypatch.setenv("STOCK_LAB_PORTFOLIO_OWNER", "demo.trader")
    monkeypatch.setenv("STOCK_LAB_PORTFOLIO_WHITELIST", "demo.trader")
    monkeypatch.setenv("STOCK_LAB_SELL_ALERT_WHITELIST", "demo.trader")
    monkeypatch.setattr("app.services.live_portfolio.DEFAULT_PORTFOLIO_OWNER", "demo.trader")
    monkeypatch.setattr("app.services.live_portfolio.DEFAULT_PORTFOLIO_OWNER_WHITELIST", ("demo.trader",))


def test_parse_csc_real_sell_and_buy_notifications() -> None:
    """验证中信建投蜻蜓点金实测成交通知报文与营销干扰通知的准确解析。"""
    sell_msg = (
        "【APP成交提醒】您委托的证券卖出已全部成交，证券名称：舍得酒业，"
        "证券代码：600702，成交价格：31.490，成交数量：700，成交时间：2026-12-08 14:05"
    )
    event = parse_trade_notification(sell_msg, package="zhongxinjiantou.szkingdom.android.newphone")
    assert event is not None
    assert event.side == "sell"
    assert event.code == "600702"
    assert event.name == "舍得酒业"
    assert event.price == 31.49
    assert event.shares == 700
    assert event.trade_time == "2026-12-08 14:05"

    buy_msg = (
        "【APP成交提醒】您委托的证券买入已部分成交，证券名称：新坐标，"
        "证券代码：603040，成交价格：43.36，成交数量：500，成交时间：2026-12-09 09:42"
    )
    buy_event = parse_trade_notification(buy_msg)
    assert buy_event is not None
    assert buy_event.side == "buy"
    assert buy_event.code == "603040"
    assert buy_event.shares == 500
    assert buy_event.fill_type == "部分"

    ad_msg = "没认证公众号？没加企微？首次双微认证，现金红包直接领！"
    assert parse_trade_notification(ad_msg) is None


def test_apply_trade_event_clear_position_idempotency_and_t_plus_1(tmp_path: Path) -> None:
    """验证卖出清仓自动移除持仓、重复推送幂等保护以及买入按 A 股 T+1 冻结当日可用股数。"""
    config = AppConfig(data_dir=tmp_path, database_url=None)
    apply_portfolio_snapshot(
        config,
        {
            "broker": "中信建投证券",
            "total_assets": 185523.22,
            "available_cash": 127920.22,
            "market_value": 57601.00,
            "positions": [
                {
                    "code": "001309",
                    "name": "德明利",
                    "shares": 200,
                    "available_shares": 0,
                    "cost_price": 257.214,
                    "last_price": 177.79,
                },
                {
                    "code": "600702",
                    "name": "舍得酒业",
                    "shares": 700,
                    "available_shares": 700,
                    "cost_price": 31.281,
                    "last_price": 31.49,
                },
            ],
        },
        owner_email="demo.trader@example.com",
    )

    sell_event = parse_trade_notification(
        "【APP成交提醒】您委托的证券卖出已全部成交，证券名称：舍得酒业，"
        "证券代码：600702，成交价格：31.490，成交数量：700，成交时间：2026-12-08 14:05"
    )
    assert sell_event is not None
    first = apply_trade_event(config, sell_event, owner_email="demo.trader@example.com")
    assert first["applied"] is True
    assert first["duplicate"] is False
    codes = [p["code"] for p in first["portfolio"]["positions"]]
    assert codes == ["001309"]
    assert abs(first["portfolio"]["available_cash"] - (127920.22 + 31.49 * 700)) < 0.05

    # 同一条成交通知重复推送应被幂等忽略，不得二次加钱或扣股。
    dup = apply_trade_event(config, sell_event, owner_email="demo.trader@example.com")
    assert dup["applied"] is False
    assert dup["duplicate"] is True
    assert dup["portfolio"]["available_cash"] == first["portfolio"]["available_cash"]

    # 当日新买入遵循 T+1，可用股数保持 0。
    buy_event = parse_trade_notification(
        "【APP成交提醒】您委托的证券买入已全部成交，证券名称：新坐标，"
        "证券代码：603040，成交价格：43.36，成交数量：500，成交时间：2026-12-09 09:45"
    )
    assert buy_event is not None
    bought = apply_trade_event(config, buy_event, owner_email="demo.trader@example.com")
    assert bought["applied"] is True
    new_pos = next(p for p in bought["portfolio"]["positions"] if p["code"] == "603040")
    assert new_pos["shares"] == 500
    assert new_pos["available_shares"] == 0
    assert new_pos["cost_price"] == 43.36


def test_private_portfolio_api_auth_and_webhook_flow(tmp_path: Path, monkeypatch) -> None:
    """验证实时持仓 API 严格限定私有密钥与本人白名单，未授权用户或未设密钥时一律 403。"""
    config = AppConfig(data_dir=tmp_path, database_url=None)
    monkeypatch.setattr("app.main.CONFIG", config)
    client = TestClient(app)

    # 1. 未设置环境变量密钥时必须 fail-closed 拒绝。
    monkeypatch.delenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, raising=False)
    assert verify_portfolio_webhook_token("any") is False
    resp_unconfigured = client.get("/api/portfolio", headers={"X-Portfolio-Token": "any"})
    assert resp_unconfigured.status_code == 403

    # 2. 设置密钥后，错误密钥或非白名单邮箱仍被 403 拒绝。
    monkeypatch.setenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "secret-token-123")
    assert is_portfolio_owner_allowed("demo.trader@example.com") is True
    assert is_portfolio_owner_allowed("other.user@example.com") is False

    assert client.get("/api/portfolio", headers={"X-Portfolio-Token": "wrong"}).status_code == 403
    assert client.get(
        "/api/portfolio",
        params={"owner_email": "other.user@example.com"},
        headers={"X-Portfolio-Token": "secret-token-123"},
    ).status_code == 403

    # 3. 合法快照 + 合法成交 Webhook 端到端生效。
    snap_resp = client.post(
        "/api/portfolio/snapshot",
        headers={"X-Portfolio-Token": "secret-token-123"},
        json={
            "total_assets": 185523.22,
            "available_cash": 127920.22,
            "positions": [
                {"code": "600702", "name": "舍得酒业", "shares": 700, "available_shares": 700, "cost_price": 31.281, "last_price": 31.49},
            ],
        },
    )
    assert snap_resp.status_code == 200
    assert len(snap_resp.json()["positions"]) == 1

    ev_resp = client.post(
        "/api/portfolio/trade-event",
        headers={"X-Portfolio-Token": "secret-token-123"},
        json={
            "title": "成交提醒",
            "content": "【APP成交提醒】您委托的证券卖出已全部成交，证券名称：舍得酒业，证券代码：600702，成交价格：31.490，成交数量：700，成交时间：2026-12-08 14:05",
            "package": "zhongxinjiantou.szkingdom.android.newphone",
        },
    )
    assert ev_resp.status_code == 200
    body = ev_resp.json()
    assert body["applied"] is True
    assert body["portfolio"]["positions"] == []

    get_resp = client.get("/api/portfolio", headers={"X-Portfolio-Token": "secret-token-123"})
    assert get_resp.status_code == 200
    assert get_resp.json()["positions"] == []
    assert load_live_portfolio(config) is not None


def test_adb_xml_parser_extracts_positions_without_ocr() -> None:
    """验证同花顺持仓页 XML 节点解析器无需 OCR 即可精准提取总资产、可用资金与每只持仓股。"""
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "sync_portfolio_adb.py"
    spec = importlib.util.spec_from_file_location("sync_portfolio_adb", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    nodes = [
        {"text": "中信建投证券", "desc": "", "x1": 423, "y1": 144, "x2": 657, "y2": 193, "cx": 540, "cy": 168},
        {"text": "仓位 19.2%", "desc": "", "x1": 871, "y1": 417, "x2": 1012, "y2": 454, "cx": 941, "cy": 435},
        {"text": "总资产", "desc": "", "x1": 48, "y1": 530, "x2": 174, "y2": 587, "cx": 111, "cy": 558},
        {"text": "185,494.98", "desc": "", "x1": 48, "y1": 602, "x2": 346, "y2": 659, "cx": 197, "cy": 630},
        {"text": "总市值", "desc": "", "x1": 48, "y1": 743, "x2": 174, "y2": 800, "cx": 111, "cy": 771},
        {"text": "35,546.00", "desc": "", "x1": 48, "y1": 815, "x2": 346, "y2": 872, "cx": 197, "cy": 843},
        {"text": "可用", "desc": "", "x1": 376, "y1": 743, "x2": 460, "y2": 800, "cx": 418, "cy": 771},
        {"text": "149,946.98", "desc": "", "x1": 376, "y1": 815, "x2": 674, "y2": 872, "cx": 525, "cy": 843},
        {"text": "持仓/可用", "desc": "", "x1": 534, "y1": 1097, "x2": 744, "y2": 1205, "cx": 639, "cy": 1151},
        {"text": "德明利", "desc": "", "x1": 48, "y1": 1228, "x2": 225, "y2": 1288, "cx": 136, "cy": 1258},
        {"text": "35,546.00", "desc": "", "x1": 48, "y1": 1288, "x2": 225, "y2": 1348, "cx": 136, "cy": 1318},
        {"text": "200", "desc": "", "x1": 534, "y1": 1228, "x2": 771, "y2": 1288, "cx": 652, "cy": 1258},
        {"text": "0", "desc": "", "x1": 534, "y1": 1288, "x2": 771, "y2": 1348, "cx": 652, "cy": 1318},
        {"text": "257.214", "desc": "", "x1": 795, "y1": 1228, "x2": 1032, "y2": 1288, "cx": 913, "cy": 1258},
        {"text": "177.730", "desc": "", "x1": 795, "y1": 1288, "x2": 1032, "y2": 1348, "cx": 913, "cy": 1318},
        {"text": "查看已清仓股票", "desc": "", "x1": 733, "y1": 1562, "x2": 985, "y2": 1611, "cx": 859, "cy": 1586},
    ]
    parsed = mod.parse_ths_holdings_xml(nodes, {"德明利": "001309"})
    assert parsed["total_assets"] == 185494.98
    assert parsed["available_cash"] == 149946.98
    assert parsed["position_ratio_pct"] == 19.2
    assert len(parsed["positions"]) == 1
    assert parsed["positions"][0]["code"] == "001309"
    assert parsed["positions"][0]["shares"] == 200
    assert parsed["positions"][0]["available_shares"] == 0


def test_normalize_qmt_clock() -> None:
    """验证 5~6 位纯数字 QMT 成交时间规范化与非法时钟拒绝。"""
    assert _normalize_qmt_clock("93811") == "09:38:11"
    assert _normalize_qmt_clock("140501") == "14:05:01"
    assert _normalize_qmt_clock("000000") == "00:00:00"
    assert _normalize_qmt_clock("235959") == "23:59:59"
    assert _normalize_qmt_clock("250000") is None
    assert _normalize_qmt_clock("126000") is None
    assert _normalize_qmt_clock("120060") is None
    assert _normalize_qmt_clock("9381") is None
    assert _normalize_qmt_clock("2026-12-11 10:34") is None


def test_daily_portfolio_snapshots_upsert_and_retention(tmp_path: Path) -> None:
    """验证每日持仓快照按日期 upsert 归档、升序排列并严格截断保留最近 180 天。"""
    from datetime import date, timedelta

    config = AppConfig(data_dir=tmp_path, database_url=None)
    owner = "demo.trader@example.com"
    start_day = date(2026, 1, 1)
    for offset in range(MAX_DAILY_PORTFOLIO_SNAPSHOTS + 5):
        day_str = (start_day + timedelta(days=offset)).isoformat()
        apply_portfolio_snapshot(
            config,
            {
                "broker": "国金证券QMT",
                "source": "qmt_builtin_python",
                "updated_at": f"{day_str}T15:00:00+08:00",
                "total_assets": 100000.0 + offset,
                "available_cash": 80000.0,
                "market_value": 20000.0 + offset,
                "positions": [
                    {
                        "code": "002368",
                        "name": "太极股份",
                        "shares": 1000,
                        "available_shares": 1000,
                        "cost_price": 15.0,
                        "last_price": 20.0,
                    }
                ],
            },
            owner_email=owner,
        )

    # 同一天重复写入应覆盖更新而不是新增重复日期行。
    last_day = (start_day + timedelta(days=MAX_DAILY_PORTFOLIO_SNAPSHOTS + 4)).isoformat()
    apply_portfolio_snapshot(
        config,
        {
            "broker": "国金证券QMT",
            "source": "qmt_builtin_python",
            "updated_at": f"{last_day}T15:05:00+08:00",
            "total_assets": 188888.88,
            "available_cash": 188888.88,
            "market_value": 0.0,
            "position_ratio_pct": 0.0,
            "positions": [],
        },
        owner_email=owner,
    )

    assert portfolio_daily_snapshots_path(config, owner).exists()
    snaps = load_daily_portfolio_snapshots(config, owner)
    assert len(snaps) == MAX_DAILY_PORTFOLIO_SNAPSHOTS
    dates = [item["date"] for item in snaps]
    assert dates == sorted(dates)
    assert dates[0] == (start_day + timedelta(days=5)).isoformat()
    assert dates[-1] == last_day
    assert snaps[-1]["total_assets"] == 188888.88
    assert snaps[-1]["updated_at"] == f"{last_day}T15:05:00+08:00"
    assert snaps[-1]["source"] == "qmt_builtin_python"
    assert snaps[-1]["positions"] == []


def test_apply_portfolio_snapshot_dates_only_new_qmt_trades_and_preserves_old(tmp_path: Path) -> None:
    """验证快照合并仅对全新无日期 QMT 成交补写首见日期，历史无日期旧成交原样保留且重复同步幂等。"""
    import json
    from app.services.live_portfolio import portfolio_state_path

    config = AppConfig(data_dir=tmp_path, database_url=None)
    owner = "demo.trader@example.com"
    state_path = portfolio_state_path(config, owner)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # 模拟历史账本中一条无日期有 event_id、一条无日期且无 event_id 的旧 QMT 成交。
    state_path.write_text(
        json.dumps(
            {
                "owner_id": "demo.trader",
                "broker": "国金证券QMT",
                "updated_at": "2026-12-21T15:00:00+08:00",
                "last_sync_source": "qmt_builtin_python",
                "total_assets": 100000.0,
                "available_cash": 100000.0,
                "market_value": 0.0,
                "position_ratio_pct": 0.0,
                "positions": [],
                "pending_orders": [],
                "recent_trades": [
                    {
                        "event_id": "old-with-id",
                        "side": "sell",
                        "code": "002368",
                        "name": "太极股份",
                        "price": 17.33,
                        "shares": 600,
                        "trade_time": "93811",
                    },
                    {
                        "side": "buy",
                        "code": "002368",
                        "name": "太极股份",
                        "price": 13.18,
                        "shares": 1200,
                        "trade_time": "93628",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    first_state = apply_portfolio_snapshot(
        config,
        {
            "broker": "国金证券QMT",
            "source": "qmt_builtin_python",
            "updated_at": "2026-12-22T10:30:00+08:00",
            "total_assets": 100000.0,
            "available_cash": 80000.0,
            "positions": [],
            "recent_trades": [
                {
                    "event_id": "old-with-id",
                    "side": "sell",
                    "code": "002368",
                    "name": "太极股份",
                    "price": 17.33,
                    "shares": 600,
                    "trade_time": "93811",
                },
                {
                    "side": "buy",
                    "code": "002368",
                    "name": "太极股份",
                    "price": 13.18,
                    "shares": 1200,
                    "trade_time": "93628",
                },
                {
                    "event_id": "brand-new-qmt-1",
                    "side": "buy",
                    "code": "600036",
                    "name": "招商银行",
                    "price": 38.5,
                    "shares": 500,
                    "trade_time": "101509",
                },
            ],
        },
        owner_email=owner,
    )

    trades_by_id = {t["event_id"]: t for t in first_state["recent_trades"]}
    assert len(trades_by_id) == 3

    old_with_id = trades_by_id["old-with-id"]
    assert old_with_id["trade_time"] == "93811"
    assert "trade_date" not in old_with_id
    assert "first_seen_at" not in old_with_id

    old_no_id = next(t for t in first_state["recent_trades"] if t["shares"] == 1200)
    assert old_no_id["trade_time"] == "93628"
    assert "trade_date" not in old_no_id
    assert "first_seen_at" not in old_no_id

    new_qmt = trades_by_id["brand-new-qmt-1"]
    assert new_qmt["trade_date"] == "2026-12-22"
    assert new_qmt["first_seen_at"] == "2026-12-22T10:30:00+08:00"
    assert new_qmt["trade_time"] == "2026-12-22 10:15:09"

    # 次日重复同步同一批快照，新成交的首见日期和时间戳应保持不变且不产生重复。
    second_state = apply_portfolio_snapshot(
        config,
        {
            "broker": "国金证券QMT",
            "source": "qmt_builtin_python",
            "updated_at": "2026-12-23T09:40:00+08:00",
            "total_assets": 100000.0,
            "available_cash": 80000.0,
            "positions": [],
            "recent_trades": [
                {
                    "event_id": "brand-new-qmt-1",
                    "side": "buy",
                    "code": "600036",
                    "name": "招商银行",
                    "price": 38.5,
                    "shares": 500,
                    "trade_time": "101509",
                },
            ],
        },
        owner_email=owner,
    )
    assert len(second_state["recent_trades"]) == 3
    kept_new = next(t for t in second_state["recent_trades"] if t["event_id"] == "brand-new-qmt-1")
    assert kept_new["trade_date"] == "2026-12-22"
    assert kept_new["first_seen_at"] == "2026-12-22T10:30:00+08:00"
    assert kept_new["trade_time"] == "2026-12-22 10:15:09"

    # 验证快照已持久化当日带日期成交统计，无日期旧成交不混入 2026-12-22，且次日回放截断时不归零。
    snaps = {s["date"]: s for s in load_daily_portfolio_snapshots(config, owner)}
    assert snaps["2026-12-22"]["day_buy_count"] == 1
    assert snaps["2026-12-22"]["day_sell_count"] == 0
    assert snaps["2026-12-22"]["day_trade_amount"] == 19250.0
    assert snaps["2026-12-23"]["day_buy_count"] == 0
    assert snaps["2026-12-23"]["day_sell_count"] == 0
    assert snaps["2026-12-23"]["day_trade_amount"] == 0.0

    # 模拟 recent_trades 截断清空当日成交后再次同日写快照，应保留已有非零统计。
    from app.services.live_portfolio import _upsert_daily_portfolio_snapshot

    _upsert_daily_portfolio_snapshot(
        config,
        "demo.trader",
        {
            "updated_at": "2026-12-22T15:00:00+08:00",
            "broker": "国金证券QMT",
            "last_sync_source": "qmt_builtin_python",
            "total_assets": 100000.0,
            "available_cash": 80000.0,
            "market_value": 20000.0,
            "position_ratio_pct": 20.0,
            "positions": [],
            "recent_trades": [],
        },
    )
    snaps_after = {s["date"]: s for s in load_daily_portfolio_snapshots(config, owner)}
    assert snaps_after["2026-12-22"]["day_buy_count"] == 1
    assert snaps_after["2026-12-22"]["day_trade_amount"] == 19250.0
