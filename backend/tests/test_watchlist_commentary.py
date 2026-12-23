from __future__ import annotations

from io import BytesIO
import json
from urllib.error import HTTPError

from fastapi.testclient import TestClient
import pytest

from app import main
from app.config import AppConfig
from app.services.notification_settings import save_notification_settings
from app.services import watchlist_commentary
from app.services import zhipu_ai
from app.services.zhipu_ai import ZhipuAIError


TEST_ACCESS_KEY = "test-access-key-0123456789abcdef"


@pytest.fixture(autouse=True)
def disable_external_ai(monkeypatch) -> None:
    monkeypatch.delenv("STOCK_LAB_AI_COMMAND", raising=False)
    monkeypatch.delenv("STOCK_LAB_AI_PROVIDER", raising=False)
    monkeypatch.delenv("STOCK_LAB_ZHIPU_API_KEY", raising=False)
    monkeypatch.delenv("ZHIPUAI_API_KEY", raising=False)
    monkeypatch.delenv("STOCK_LAB_DATABASE_URL", raising=False)
    safe_config = AppConfig(
        database_url=None,
        access_key=TEST_ACCESS_KEY,
        ai_provider="auto",
        ai_command=None,
        zhipu_api_key=None,
    )
    monkeypatch.setattr(watchlist_commentary, "CONFIG", safe_config)
    monkeypatch.setattr(main, "CONFIG", safe_config)
    monkeypatch.setattr(
        watchlist_commentary,
        "load_stock_intraday_sparklines",
        lambda symbols, **_kwargs: {
            "trade_date": "20260730",
            "source": "test:intraday",
            "is_stale": True,
            "sparklines": [
                {"code": code, "trade_date": "20260730", "previous_close": None, "points": []}
                for code in symbols
            ],
        },
    )


def sample_request() -> dict[str, object]:
    return {
        "slot": "20260730-1030",
        "captured_at": "2026-07-30T10:41:03+08:00",
        "session": "trading",
        "quotes": [
            {
                "code": "002920",
                "name": "德赛西威",
                "price": 87.54,
                "pct_change": 1.97,
                "change": 1.69,
                "turnover": 1.09,
                "updated_at": "2026-07-30T10:41:03+08:00",
            },
            {
                "code": "001309",
                "name": "德明利",
                "price": 359.15,
                "pct_change": -1.29,
                "change": -4.57,
                "turnover": 8.64,
                "updated_at": "2026-07-30T10:41:02+08:00",
            },
        ],
        "market": {
            "code": "000001",
            "name": "上证指数",
            "price": 3806.79,
            "pct_change": 0.57,
            "updated_at": "2026-07-30T10:41:01+08:00",
        },
    }


def signed_post(client: TestClient, path: str, payload: dict[str, object]):
    return client.post(
        path,
        json=payload,
        headers={"Authorization": f"Bearer {TEST_ACCESS_KEY}"},
    )


def test_rule_commentary_summarizes_only_supplied_quotes() -> None:
    result = watchlist_commentary.generate_watchlist_commentary(sample_request())

    assert result["mode"] == "rules_fallback"
    assert result["trade_date"] == "20260730"
    assert result["summary"] == {
        "total": 2,
        "measured": 2,
        "rising": 1,
        "falling": 1,
        "flat": 0,
        "average_pct": 0.34,
        "leader": {"code": "002920", "name": "德赛西威", "pct_change": 1.97},
        "laggard": {"code": "001309", "name": "德明利", "pct_change": -1.29},
    }
    assert "德赛西威" in result["commentary"]
    assert "德明利" in result["commentary"]
    assert result["stocks"] == [
        {"code": "002920", "name": "德赛西威", "price": 87.54, "pct_change": 1.97},
        {"code": "001309", "name": "德明利", "price": 359.15, "pct_change": -1.29},
    ]
    assert result["source_updated_at"] == "2026-07-30T10:41:03+08:00"


def test_latest_pct_ranking_beats_watchlist_order_and_drives_rule_commentary() -> None:
    request = sample_request()
    request["quotes"] = [
        {"code": "002920", "name": "德赛西威", "price": 87.54, "pct_change": 1.04},
        {"code": "603986", "name": "兆易创新", "price": 188.10, "pct_change": -10.00},
        {"code": "600172", "name": "黄河旋风", "price": 5.90, "pct_change": -1.34},
        {"code": "603228", "name": "景旺电子", "price": 77.80, "pct_change": 2.45},
        {"code": "001309", "name": "德明利", "price": 321.20, "pct_change": -9.56},
        {"code": "002384", "name": "东山精密", "price": 43.70, "pct_change": -5.06},
    ]

    result = watchlist_commentary.generate_watchlist_commentary(request)

    assert result["summary"]["rising"] == 2
    assert result["summary"]["leader"] == {
        "code": "603228",
        "name": "景旺电子",
        "pct_change": 2.45,
    }
    assert "景旺电子以 +2.45% 领涨" in result["commentary"]
    assert "小德子" in result["commentary"]
    assert "小兆子" in result["commentary"]


def test_extreme_rule_persona_promotes_deye_and_roasts_xiaodezi() -> None:
    down_request = sample_request()
    down_request["quotes"] = [{"code": "001309", "name": "德明利", "pct_change": -9.10}]
    up_request = sample_request()
    up_request["quotes"] = [{"code": "001309", "name": "德明利", "pct_change": 10.00}]

    down = watchlist_commentary.generate_watchlist_commentary(down_request)
    up = watchlist_commentary.generate_watchlist_commentary(up_request)

    assert "德明利（小德子）" in down["commentary"]
    assert "挨两句骂一点都不冤" in down["commentary"]
    assert "德明利今天得叫德爷" in up["commentary"]


def test_intraday_limit_down_touch_uses_hard_roast_even_after_recovery() -> None:
    request = sample_request()
    request["quotes"] = [{"code": "001309", "name": "德明利", "pct_change": -2.00}]
    request["intraday_facts"] = {
        "status": "available",
        "stocks": [{
            "code": "001309",
            "name": "德明利",
            "available": True,
            "limit_down": {
                "touched": True,
                "state": "touched_then_opened",
                "evidence_zh": "盘中曾触及跌停价，但最新价已经离开。",
            },
            "limit_up": {"touched": False, "state": "not_touched"},
        }],
    }

    result = watchlist_commentary.generate_watchlist_commentary(request)

    assert "德明利（小德子）" in result["commentary"]
    assert "盘中都去跌停门口报过到了" in result["commentary"]


def test_external_ai_env_is_ignored_and_uses_rules_only(monkeypatch) -> None:
    """即使环境变量残留外部 AI 命令或智谱密钥，也绝不发起外部调用，固定使用行情规则代笔。"""
    called = False

    def fail_if_called(*_args, **_kwargs) -> str:
        nonlocal called
        called = True
        raise AssertionError("不应调用外部 AI 命令")

    monkeypatch.setenv("STOCK_LAB_AI_COMMAND", "fake-ai")
    monkeypatch.setenv("STOCK_LAB_AI_PROVIDER", "zhipu")
    monkeypatch.setenv("STOCK_LAB_ZHIPU_API_KEY", "residual-zhipu-key")
    monkeypatch.setattr(watchlist_commentary, "run_external_ai", fail_if_called)

    result = watchlist_commentary.generate_watchlist_commentary(sample_request())

    assert called is False
    assert result["mode"] == "rules_fallback"
    assert result["provider"] == "rules_fallback"
    assert result["model"] is None
    assert "行情规则代笔" in (result["note"] or "")


def test_ai_payload_includes_authoritative_ranking_and_extreme_personas() -> None:
    """验证结构化行情载荷依然保留权威排名与极端涨跌人设计算。"""
    request = sample_request()
    request["quotes"] = [
        {"code": "002920", "name": "德赛西威", "pct_change": 1.04},
        {"code": "603228", "name": "景旺电子", "pct_change": 2.45},
        {"code": "001309", "name": "德明利", "pct_change": -9.56},
    ]
    summary = watchlist_commentary.commentary_summary(request["quotes"])
    captured = watchlist_commentary.ai_payload(
        request,
        summary,
        watchlist_commentary.parse_captured_at(str(request["captured_at"])),
    )

    assert captured["latest_pct_ranking"] == [
        {"rank": 1, "code": "603228", "name": "景旺电子", "pct_change": 2.45},
        {"rank": 2, "code": "002920", "name": "德赛西威", "pct_change": 1.04},
        {"rank": 3, "code": "001309", "name": "德明利", "pct_change": -9.56},
    ]
    profiles = {profile["code"]: profile for profile in captured["tone_profiles"]}
    assert profiles["001309"]["intensity"] == "roast_hard"
    assert profiles["001309"]["suggested_nickname"] == "小德子"


def test_ai_wrong_leader_claim_is_rejected() -> None:
    """验证领涨事实校验器能够拒绝把非最高涨幅股票写成领涨的错误描述。"""
    quotes = [
        {"code": "002920", "name": "德赛西威", "pct_change": 1.04},
        {"code": "603228", "name": "景旺电子", "pct_change": 2.45},
        {"code": "001309", "name": "德明利", "pct_change": -9.56},
    ]
    summary = watchlist_commentary.commentary_summary(quotes)
    tone_profiles = watchlist_commentary.commentary_tone_profiles(quotes, None)

    with pytest.raises(ValueError, match="领涨"):
        watchlist_commentary.validate_generated_commentary(
            "德赛西威红盘领涨",
            "今天只有德赛西威跟得上节奏，景旺电子和德明利各忙各的。",
            summary,
            quotes,
            tone_profiles,
        )


def test_ai_wrong_direction_and_opposite_nickname_are_rejected() -> None:
    """验证涨跌方向与极端行情称呼校验器能够拦截反向错误描述。"""
    quotes = [
        {"code": "002920", "name": "德赛西威", "pct_change": 1.04},
        {"code": "603228", "name": "景旺电子", "pct_change": 2.45},
        {"code": "001309", "name": "德明利", "pct_change": -9.56},
    ]
    summary = watchlist_commentary.commentary_summary(quotes)
    tone_profiles = watchlist_commentary.commentary_tone_profiles(quotes, None)

    with pytest.raises(ValueError):
        watchlist_commentary.validate_generated_commentary(
            "德爷暴跌，小德子跳水",
            "景旺电子是全场唯一的光，德赛西威也跟着跌了；德明利（小德子）继续跳水。",
            summary,
            quotes,
            tone_profiles,
        )


def test_ai_bland_extreme_move_without_required_nickname_is_rejected() -> None:
    """验证极端行情必须包含全名与对应昵称的人设校验。"""
    quotes = [
        {"code": "603228", "name": "景旺电子", "pct_change": 2.45},
        {"code": "001309", "name": "德明利", "pct_change": -9.56},
    ]
    summary = watchlist_commentary.commentary_summary(quotes)
    tone_profiles = watchlist_commentary.commentary_tone_profiles(quotes, None)

    with pytest.raises(ValueError, match="小德子"):
        watchlist_commentary.validate_generated_commentary(
            "分化行情",
            "景旺电子领涨，德明利承压明显，整体表现分化。",
            summary,
            quotes,
            tone_profiles,
        )


def test_ai_markdown_is_normalized_to_plain_commentary() -> None:
    assert zhipu_ai.normalize_commentary("## **德明利** [今日走势](https://example.com)") == "德明利 今日走势"


def test_intraday_enrichment_distinguishes_closing_limit_from_all_day_limit() -> None:
    request = {
        "slot": "20260730-manual",
        "captured_at": "2026-07-30T17:11:00+08:00",
        "session": "closed",
        "manual": True,
        "quotes": [
            {
                "code": "001309",
                "name": "德明利",
                "price": 110.0,
                "pct_change": 10.0,
                "open": 102.0,
                "high": 110.0,
                "low": 101.0,
                "previous_close": 100.0,
            }
        ],
    }

    enriched = watchlist_commentary.enrich_watchlist_commentary_request(
        request,
        refresh=True,
        loader=lambda _symbols, **_kwargs: {
            "trade_date": "20260730",
            "source": "test:full-minute-series",
            "is_stale": False,
            "sparklines": [
                {
                    "code": "001309",
                    "trade_date": "20260730",
                    "previous_close": 100.0,
                    "points": [
                        {"time": "2026-07-30 09:30", "price": 102.0},
                        {"time": "2026-07-30 10:30", "price": 104.0},
                        {"time": "2026-07-30 11:30", "price": 106.0},
                        {"time": "2026-07-30 13:30", "price": 108.0},
                        {"time": "2026-07-30 14:30", "price": 110.0},
                        {"time": "2026-07-30 15:00", "price": 110.0},
                    ],
                }
            ],
        },
    )

    context = enriched["intraday_facts"]
    fact = context["stocks"][0]
    assert context["status"] == "available"
    assert context["scope"] == "full_available_minute_series"
    assert fact["minute_point_count"] == 6
    assert fact["pct_from_previous_close"] == {
        "open": 2.0,
        "high": 10.0,
        "low": 1.0,
        "latest": 10.0,
        "intraday_range": 9.0,
    }
    assert fact["limit_up"]["at_latest"] is True
    assert fact["limit_up"]["first_touch_time"] == "14:30"
    assert fact["limit_up"]["all_observed_session_at_limit"] is False
    assert fact["limit_up"]["state"] == "at_limit_but_not_all_session"
    assert "不能描述为全天封死涨停" in fact["limit_up"]["evidence_zh"]


def test_unsupported_all_day_limit_claim_is_rejected_and_rules_preserve_intraday_evidence() -> None:
    """验证绝对化封板描述会被校验拦截，且规则代笔准确复述分时证据。"""
    request = sample_request()
    request["quotes"] = [{
        "code": "001309",
        "name": "德明利",
        "price": 110.0,
        "pct_change": 10.0,
        "open": 102.0,
        "high": 110.0,
        "low": 101.0,
        "previous_close": 100.0,
    }]
    request["intraday_facts"] = {
        "status": "available",
        "stocks": [{
            "code": "001309",
            "name": "德明利",
            "available": True,
            "limit_up": {
                "state": "at_limit_but_not_all_session",
                "evidence_zh": "收盘价处于涨停价，但盘中并非全程封板。",
            },
            "limit_down": {"state": "not_touched", "evidence_zh": "未触及跌停价。"},
        }],
    }
    with pytest.raises(ValueError, match="全天封死涨停"):
        watchlist_commentary.validate_intraday_claims("德明利今天全天封死涨停，从开盘到收盘都没给机会。")

    result = watchlist_commentary.generate_watchlist_commentary(request)

    assert result["mode"] == "rules_fallback"
    assert result["provider"] == "rules_fallback"
    assert "盘中并非全程封板" in result["commentary"]


def test_zhipu_direct_connection_is_permanently_disabled() -> None:
    """验证三方大模型直连已被彻底阻断，即使显式传入配置也不会发起任何网络请求。"""
    config = AppConfig(
        database_url=None,
        ai_provider="zhipu",
        zhipu_api_key="zhipu-test-secret",
        zhipu_model="glm-4.7-flash",
        zhipu_base_url="",
        ai_timeout_seconds=12,
    )

    result = watchlist_commentary.generate_watchlist_commentary(sample_request(), config=config)

    assert result["mode"] == "rules_fallback"
    assert result["provider"] == "rules_fallback"
    assert result["model"] is None
    assert "德赛西威" in result["commentary"]
    assert "德明利" in result["commentary"]

    with pytest.raises(ZhipuAIError, match="已停用"):
        zhipu_ai.generate_zhipu_watchlist_commentary(
            config,
            {"watchlist_quotes": sample_request()["quotes"]},
            fallback_title="规则标题",
        )
    with pytest.raises(ZhipuAIError, match="已停用"):
        zhipu_ai.chat_completions_url("https://example.com/v4")
    with pytest.raises(ZhipuAIError, match="已停用"):
        zhipu_ai.post_zhipu_json("https://example.com/v4/chat/completions", {}, api_key="k", timeout=5)


def test_rule_fallback_mentions_every_stock_for_linkification() -> None:
    request = sample_request()
    request["quotes"].append(
        {"code": "600519", "name": "贵州茅台", "price": 1500, "pct_change": 0.12}
    )

    result = watchlist_commentary.generate_watchlist_commentary(request)

    assert "贵州茅台" in result["commentary"]
    assert result["provider"] == "rules_fallback"


def test_watchlist_commentary_api_validates_and_returns_response() -> None:
    response = signed_post(TestClient(main.app), "/api/watchlist-commentary", sample_request())

    assert response.status_code == 200
    body = response.json()
    assert body["slot"] == "20260730-1030"
    assert body["trigger"] == "scheduled"
    assert body["summary"]["rising"] == 1
    assert body["delivery"]["status"] == "unconfigured"
    assert "不构成投资建议" in body["disclaimer"]


def test_watchlist_commentary_api_accepts_more_than_eight_stocks() -> None:
    request = sample_request()
    request["quotes"] = [
        {"code": f"{index:06d}", "name": f"股票{index}", "pct_change": 0}
        for index in range(9)
    ]

    response = signed_post(TestClient(main.app), "/api/watchlist-commentary", request)

    assert response.status_code == 200
    assert response.json()["summary"]["total"] == 9


def test_watchlist_commentary_api_does_not_require_report_auth() -> None:
    response = TestClient(main.app).post("/api/watchlist-commentary", json=sample_request())

    assert response.status_code == 200


def test_watchlist_commentary_sends_configured_feishu_card(tmp_path, monkeypatch) -> None:
    config = AppConfig(data_dir=tmp_path, database_url=None, access_key=TEST_ACCESS_KEY)
    save_notification_settings(
        config,
        "trader@example.com",
        watchlist_commentary_feishu_enabled=True,
        watchlist_commentary_feishu_chat_id="oc_abcdefgh12345678",
        watchlist_commentary_platform_url="https://stock.example.com/lab/",
    )
    sent: dict[str, object] = {}

    def fake_send(card, chat_id, *, config):
        sent["card"] = card
        sent["chat_id"] = chat_id
        sent["config"] = config
        return True

    monkeypatch.setattr(main, "CONFIG", config)
    monkeypatch.setattr(main, "send_feishu_card", fake_send)
    request = sample_request()
    request["user_email"] = "trader@example.com"

    response = signed_post(TestClient(main.app), "/api/watchlist-commentary", request)

    assert response.status_code == 200
    assert response.json()["delivery"] == {
        "status": "sent",
        "message": "飞书卡片已发送到订阅群",
    }
    assert sent["chat_id"] == "oc_abcdefgh12345678"
    assert sent["config"] is config
    card_text = str(sent["card"])
    assert "https://stock.example.com/lab/stock?symbol=002920" in card_text
    assert "https://stock.example.com/lab/stock?symbol=001309" in card_text


def test_watchlist_commentary_does_not_send_outside_trading_session(tmp_path, monkeypatch) -> None:
    config = AppConfig(data_dir=tmp_path, database_url=None, access_key=TEST_ACCESS_KEY)
    save_notification_settings(
        config,
        "trader@example.com",
        watchlist_commentary_feishu_enabled=True,
        watchlist_commentary_feishu_chat_id="oc_abcdefgh12345678",
        watchlist_commentary_platform_url="https://stock.example.com",
    )
    monkeypatch.setattr(main, "CONFIG", config)
    monkeypatch.setattr(
        main,
        "send_feishu_card",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("card should not be sent")),
    )
    request = sample_request()
    request["user_email"] = "trader@example.com"
    request["session"] = "break"

    response = signed_post(TestClient(main.app), "/api/watchlist-commentary", request)

    assert response.status_code == 200
    assert response.json()["delivery"]["status"] == "outside_session"


def test_manual_watchlist_commentary_sends_latest_snapshot_outside_trading_session(tmp_path, monkeypatch) -> None:
    config = AppConfig(data_dir=tmp_path, database_url=None, access_key=TEST_ACCESS_KEY)
    save_notification_settings(
        config,
        "trader@example.com",
        watchlist_commentary_feishu_enabled=True,
        watchlist_commentary_feishu_chat_id="oc_abcdefgh12345678",
        watchlist_commentary_platform_url="https://stock.example.com",
    )
    sent: dict[str, object] = {}

    def fake_send(card, chat_id, *, config):
        sent["card"] = card
        sent["chat_id"] = chat_id
        sent["config"] = config
        return True

    intraday_call: dict[str, object] = {}

    def fake_intraday_loader(symbols, **kwargs):
        intraday_call["symbols"] = symbols
        intraday_call.update(kwargs)
        return {
            "trade_date": "20260730",
            "source": "test:intraday",
            "is_stale": False,
            "sparklines": [
                {"code": code, "trade_date": "20260730", "previous_close": None, "points": []}
                for code in symbols
            ],
        }

    monkeypatch.setattr(main, "CONFIG", config)
    monkeypatch.setattr(main, "send_feishu_card", fake_send)
    monkeypatch.setattr(watchlist_commentary, "load_stock_intraday_sparklines", fake_intraday_loader)
    request = sample_request()
    request.update({
        "user_email": "trader@example.com",
        "session": "closed",
        "manual": True,
    })

    response = signed_post(TestClient(main.app), "/api/watchlist-commentary", request)

    assert response.status_code == 200
    assert response.json()["trigger"] == "manual"
    assert response.json()["delivery"] == {
        "status": "sent",
        "message": "手动锐评已发送到订阅群",
    }
    assert intraday_call == {
        "symbols": ["002920", "001309"],
        "refresh": True,
        "point_limit": None,
    }
    assert sent["chat_id"] == "oc_abcdefgh12345678"
    assert "手动触发" in str(sent["card"])
