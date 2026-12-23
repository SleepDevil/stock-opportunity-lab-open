from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from app.config import AppConfig
from app.services.feishu_portfolio_bot import (
    apply_vision_result_to_portfolio,
    dispatch_feishu_event_async,
    handle_feishu_message_event,
)
from app.services.live_portfolio import (
    apply_portfolio_snapshot,
    load_live_portfolio,
    parse_trade_notification,
)


def _temp_config(tmp_path: Path) -> AppConfig:
    """构造隔离数据目录的测试配置（避免污染真实本地持仓与远端数据库）。"""
    return AppConfig(
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'test.sqlite3'}",
        feishu_app_id="cli_test_app",
        feishu_app_secret="test_secret",
        zhipu_api_key="test_zhipu_key",
    )


def test_parse_wechat_multiline_and_colloquial_trades() -> None:
    """验证升级后的文本解析器支持中信建投微信多行成交卡片与飞书口语报单。"""
    wechat_card = (
        "成交提醒\n"
        "委托方向：证券卖出\n"
        "证券名称：兴业银锡\n"
        "证券代码：000426\n"
        "成交价格：20.630\n"
        "成交数量：900\n"
        "成交时间：2026-12-11 10:26:12"
    )
    ev1 = parse_trade_notification(wechat_card)
    assert ev1 is not None
    assert ev1.side == "sell"
    assert ev1.code == "000426"
    assert ev1.name == "兴业银锡"
    assert ev1.price == 20.63
    assert ev1.shares == 900

    # 口语化带现有持仓名称反查代码（不触发外网）
    existing = [{"code": "002317", "name": "众生药业", "shares": 2800}]
    ev2 = parse_trade_notification("卖 众生药业 1000股 20.75元", existing_positions=existing)
    assert ev2 is not None
    assert ev2.side == "sell"
    assert ev2.code == "002317"
    assert ev2.shares == 1000
    assert ev2.price == 20.75

    ev3 = parse_trade_notification("买入 000400 500股 27.1")
    assert ev3 is not None
    assert ev3.side == "buy"
    assert ev3.code == "000400"
    assert ev3.shares == 500
    assert ev3.price == 27.1


def test_feishu_url_verification_challenge(tmp_path: Path) -> None:
    """验证飞书回调地址配置时的 url_verification 挑战握手正确原样返回 challenge。"""
    cfg = _temp_config(tmp_path)
    resp = dispatch_feishu_event_async(cfg, {"type": "url_verification", "challenge": "abc-123-xyz"})
    assert resp == {"challenge": "abc-123-xyz"}


def test_feishu_bind_query_and_text_trade_flow(tmp_path: Path, monkeypatch) -> None:
    """验证未授权拦截 -> 私密密钥自助绑定 -> 发文字报单自动记账 -> 发‘持仓’查账本全流程。"""
    cfg = _temp_config(tmp_path)
    monkeypatch.setenv("STOCK_LAB_PORTFOLIO_WEBHOOK_TOKEN", "secret-token-999")
    monkeypatch.delenv("STOCK_LAB_FEISHU_ALLOWED_OPEN_IDS", raising=False)

    apply_portfolio_snapshot(
        cfg,
        {
            "total_assets": 186067.52,
            "available_cash": 126847.52,
            "positions": [{"code": "002317", "name": "众生药业", "shares": 2800, "available_shares": 2800, "cost_price": 20.802, "last_price": 20.5}],
        },
    )

    replies: list[str] = []

    def fake_reply(_cfg, _mid, text, **_kw):
        replies.append(text)

    def make_msg(open_id: str, text: str, chat_type: str = "p2p") -> dict:
        return {
            "event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": open_id}},
                "message": {"message_id": "om_1", "chat_type": chat_type, "message_type": "text", "content": json.dumps({"text": text})},
            }
        }

    with patch("app.services.feishu_portfolio_bot._send_bot_reply", side_effect=fake_reply):
        # 0. 群聊消息无论是否授权一律静默忽略，绝不发任何回复！
        r_group = handle_feishu_message_event(cfg, make_msg("ou_colleague", "重置了吗", chat_type="group"))
        assert r_group["handled"] is False
        assert len(replies) == 0

        # 1. 未绑定时单聊普通消息也静默拒绝，不骚扰陌生人
        r1 = handle_feishu_message_event(cfg, make_msg("ou_owner_01", "持仓"))
        assert r1["handled"] is False
        assert len(replies) == 0

        # 2. 用正确密钥完成本人绑定
        r2 = handle_feishu_message_event(cfg, make_msg("ou_owner_01", "绑定 secret-token-999"))
        assert r2["handled"] is True
        assert r2["action"] == "bind_success"

        # 3. 陌生人单聊与本人群聊均被静默拦截
        before_cnt = len(replies)
        r_stranger = handle_feishu_message_event(cfg, make_msg("ou_stranger_99", "持仓"))
        assert r_stranger["handled"] is False
        r_owner_group = handle_feishu_message_event(cfg, make_msg("ou_owner_01", "持仓", chat_type="group"))
        assert r_owner_group["handled"] is False
        assert len(replies) == before_cnt

        # 4. 本人发文字卖单 -> 账本实时扣减 1000 股
        r3 = handle_feishu_message_event(cfg, make_msg("ou_owner_01", "卖出 众生药业 1000股 20.80"))
        assert r3["handled"] is True
        assert r3["action"] == "text_trade"
        state = load_live_portfolio(cfg)
        assert state is not None
        assert state["positions"][0]["shares"] == 1800
        assert "1800 股" in replies[-1]

        # 5. 本人发图片消息 -> 已停用大模型截图识别，直接返回文字报单引导且不触发外部调用
        img_msg = {
            "event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_owner_01"}},
                "message": {
                    "message_id": "om_img_1",
                    "chat_type": "p2p",
                    "message_type": "image",
                    "content": json.dumps({"image_key": "img_v2_test"}),
                },
            }
        }
        r_img = handle_feishu_message_event(cfg, img_msg)
        assert r_img["handled"] is False
        assert r_img["action"] == "image_disabled"
        assert "已停用大模型截图识别" in replies[-1]


def test_apply_vision_trade_and_snapshot_results(tmp_path: Path) -> None:
    """验证视觉模型输出单笔成交图（trade）与全量持仓总览图（snapshot）均可精准更新云端账本。"""
    cfg = _temp_config(tmp_path)

    # 1. 全量持仓截图校准
    snap_res = apply_vision_result_to_portfolio(
        cfg,
        {
            "kind": "snapshot",
            "broker": "中信建投证券",
            "total_assets": 186000.0,
            "available_cash": 128000.0,
            "market_value": 58000.0,
            "positions": [
                {"code": "002317", "name": "众生药业", "shares": 2800, "available_shares": 2800, "cost_price": 20.802, "last_price": 20.71, "market_value": 57988.0}
            ],
        },
    )
    assert snap_res["ok"] is True
    assert snap_res["kind"] == "snapshot"

    # 2. 成交卡片截图增量买入
    trade_res = apply_vision_result_to_portfolio(
        cfg,
        {
            "kind": "trade",
            "trades": [
                {"side": "buy", "code": "000400", "name": "许继电气", "price": 27.15, "shares": 500, "trade_time": "2026-12-11 14:47"}
            ],
        },
    )
    assert trade_res["ok"] is True
    state = load_live_portfolio(cfg)
    assert state is not None
    codes = {p["code"]: p["shares"] for p in state["positions"]}
    assert codes == {"002317": 2800, "000400": 500}

    # 3. 无关图片不污染账本
    unk_res = apply_vision_result_to_portfolio(cfg, {"kind": "unknown", "reason": "风景照"})
    assert unk_res["ok"] is False
    assert "风景照" in unk_res["reply"]


def test_wan_unit_odd_lot_guard_and_empty_snapshot(tmp_path: Path) -> None:
    """验证‘万’字金额换算、行情逐笔4股卖单拦截、超15%红线标注及空仓截图清空功能。"""
    cfg = _temp_config(tmp_path)

    # 1. ‘万’字金额 + 超过 15% 仓位红线标注
    snap = apply_vision_result_to_portfolio(
        cfg,
        {
            "kind": "snapshot",
            "total_assets": "18.61万",
            "available_cash": "12.69万",
            "market_value": "5.92万",
            "positions": [
                {"code": "002317", "name": "众生药业", "shares": 2800, "cost_price": "20.802元", "last_price": "21.15", "market_value": "5.92万"}
            ],
        },
    )
    assert snap["ok"] is True
    assert snap["portfolio"]["available_cash"] == 126900.0
    assert snap["portfolio"]["total_assets"] == 186120.0
    assert "⚠️超15%红线" in snap["reply"]

    # 2. 行情逐笔盘口“卖出 4 股舍得酒业”与当前持仓不符 -> 必须拦截！
    fake_tick = apply_vision_result_to_portfolio(
        cfg,
        {
            "kind": "trade",
            "trades": [
                {"side": "sell", "code": "600702", "name": "舍得酒业", "price": 31.32, "shares": 4, "trade_time": "14:56"},
                {"side": "buy", "code": "600702", "name": "舍得酒业", "price": 31.32, "shares": 38, "trade_time": "14:56"},
            ],
        },
    )
    assert fake_tick["ok"] is False
    assert "已拦截" in fake_tick["reply"]
    state = load_live_portfolio(cfg)
    assert state is not None and len(state["positions"]) == 1

    # 3. 空仓持仓页截图正确清空旧持仓
    empty_snap = apply_vision_result_to_portfolio(
        cfg,
        {"kind": "snapshot", "total_assets": "18.70万", "available_cash": "18.70万", "market_value": 0, "positions": []},
    )
    assert empty_snap["ok"] is True
    assert "空仓" in empty_snap["reply"]
    state_after = load_live_portfolio(cfg)
    assert state_after is not None and state_after["positions"] == []


def test_feishu_aes_encrypted_challenge_roundtrip(tmp_path: Path, monkeypatch) -> None:
    """验证飞书开启 Encrypt Key 时的 AES-256-CBC 加密回调自动解密与 url_verification 握手。"""
    import base64
    import hashlib
    import subprocess

    cfg = _temp_config(tmp_path)
    enc_key = "test-feishu-encrypt-key-2026"
    monkeypatch.setenv("STOCK_LAB_FEISHU_ENCRYPT_KEY", enc_key)

    plain_bytes = json.dumps({"type": "url_verification", "challenge": "enc-ok-777"}).encode("utf-8")
    key_bytes = hashlib.sha256(enc_key.encode("utf-8")).digest()
    iv = b"0123456789abcdef"
    proc = subprocess.run(
        ["openssl", "enc", "-e", "-aes-256-cbc", "-K", key_bytes.hex(), "-iv", iv.hex()],
        input=plain_bytes,
        capture_output=True,
        check=True,
    )
    enc_b64 = base64.b64encode(iv + proc.stdout).decode("ascii")

    resp = dispatch_feishu_event_async(cfg, {"encrypt": enc_b64})
    assert resp == {"challenge": "enc-ok-777"}


def test_vision_hallucinated_codes_are_corrected_by_authoritative_name_lookup(tmp_path: Path) -> None:
    """回归验证：视觉模型在无代码持仓页幻觉编造 002025/300379 时，强制按中文简称纠偏回 002317/002270。"""
    cfg = _temp_config(tmp_path)
    fake_map = {
        "众生药业": ("002317", "众生药业"),
        "华明装备": ("002270", "华明装备"),
    }

    def fake_lookup(name: str, **_kwargs):
        return fake_map.get(name)

    with patch("app.services.feishu_portfolio_bot.lookup_stock_code_by_name", side_effect=fake_lookup):
        res = apply_vision_result_to_portfolio(
            cfg,
            {
                "kind": "snapshot",
                "total_assets": 185758.28,
                "available_cash": 120612.28,
                "market_value": 65146.0,
                "positions": [
                    {"code": "002025", "name": "众生药业", "shares": 2800, "available_shares": 2800, "cost_price": 20.802, "last_price": 21.01, "market_value": 58828.0},
                    {"code": "300379", "name": "华明装备", "shares": 300, "available_shares": 300, "cost_price": 20.707, "last_price": 21.06, "market_value": 6318.0},
                ],
            },
        )
    assert res["ok"] is True
    positions = {p["name"]: p["code"] for p in res["portfolio"]["positions"]}
    assert positions == {"众生药业": "002317", "华明装备": "002270"}
