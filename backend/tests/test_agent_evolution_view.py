from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.agent_evolution_view import (
    build_agent_evolution_overview,
    parse_skill_knowledge,
)


def test_agent_evolution_overview_aggregates_and_redacts_emails(tmp_path: Path) -> None:
    """验证本地聚合服务正确整合三轨台账、知识规则、决策解剖与归档，并对邮箱严格脱敏。"""
    data_dir = tmp_path / "data"
    portfolio_dir = data_dir / "portfolio"
    events_dir = portfolio_dir / "radar_events"
    archive_dir = portfolio_dir / "archive" / "2026-12-21"
    skill_dir = tmp_path / ".agents" / "skills" / "a-share-trading-discipline"
    events_dir.mkdir(parents=True)
    archive_dir.mkdir(parents=True)
    skill_dir.mkdir(parents=True)

    (skill_dir / "SKILL.md").write_text(
        "---\nname: test\n---\n\n## 2. 选股纪律\n\n"
        "1. **防地量铁底错杀 (lesson: 2026-12-17 002317 众生药业)**:\n"
        "   - 缩量守底时不喊地板清仓。\n",
        encoding="utf-8",
    )
    (portfolio_dir / "agent_evolution_memory.json").write_text(
        json.dumps({
            "updated_at": "2026-12-21T15:11:00+08:00",
            "window_days": 30,
            "sample_counts": {"buy_total": 2, "buy_filled": 2},
            "top_winning_strategies": [{"strategy": "题材批量涨停潮", "met_rate_pct": 100.0, "avg_ret_pct": 6.5, "n": 2}],
            "weak_strategies_caution": [],
            "top_failure_reasons": [],
            "concise_lessons": ["联系 user@example.com 核查"],
            "sell_timing_summary": {"good_exit_count": 0, "sold_too_early_count": 1, "recent_sold_early": []},
            "veto_accuracy_summary": {"good_veto_count": 1, "false_veto_count": 0, "recent_false_vetos": []},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (portfolio_dir / "prediction_ledger.json").write_text(
        json.dumps({
            "predictions": [
                {
                    "id": "p1",
                    "date": "2026-12-18",
                    "session": "09:26早盘",
                    "code": "002368",
                    "name": "太极股份",
                    "strategy_label": "涨停强股次日接力",
                    "entry_trigger_desc": "平开站稳均线",
                    "entry_ref_price": 13.18,
                    "stop_loss_price": 12.60,
                    "plan_if_met": "封板锁仓",
                    "plan_if_miss": "反抽离场",
                    "plan_if_stop": "破止损即走",
                    "entry_filled": True,
                    "outcome_status": "MET_EXPECTATION",
                    "outcome_label": "达预期",
                    "t1_return_pct": 9.99,
                }
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (portfolio_dir / "sell_audit_ledger.json").write_text(
        json.dumps({
            "sell_advices": [
                {
                    "id": "s1",
                    "sell_date": "2026-12-17",
                    "session": "14:16盘中预警",
                    "code": "002317",
                    "name": "众生药业",
                    "sell_price": 20.3,
                    "reason": "微破5日线",
                    "outcome_status": "SOLD_TOO_EARLY",
                    "outcome_label": "卖飞预警",
                    "max_up_5d_pct": 9.61,
                }
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (portfolio_dir / "veto_audit_ledger.json").write_text(json.dumps({"veto_records": []}), encoding="utf-8")
    (portfolio_dir / "radar_alert_history.jsonl").write_text(
        json.dumps({
            "sent_at": "2026-12-18 09:35:00",
            "level": "A",
            "title": "太极股份买点",
            "codes": ["002368"],
            "recipient": "secret@example.com",
            "conversation_id": "conv-abc-123",
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (events_dir / "trigger_20261218_093400.json").write_text(
        json.dumps({
            "trade_date": "20261218",
            "generated_at": "2026-12-18 09:34:00",
            "triggers": [
                {
                    "code": "002368",
                    "price": 13.18,
                    "pct_change": 2.4,
                    "amount_yi": 2.6,
                    "vwap": 13.05,
                    "trigger_label": "主线核心点火",
                    "sector_resonance": {
                        "sector_regime_label": "🔥 板块高潮/强共振",
                        "top_themes": [{"board_name": "网络安全"}],
                    },
                }
            ],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (archive_dir / "postclose.md").write_text("# 收盘复盘\n发送给 secret@example.com", encoding="utf-8")

    fake_cfg = SimpleNamespace(data_dir=data_dir)
    overview = build_agent_evolution_overview(fake_cfg)
    raw_text = json.dumps(overview, ensure_ascii=False)

    assert "@example.com" not in raw_text
    assert overview["summary_stats"]["knowledge_rule_count"] == 1
    assert overview["summary_stats"]["archive_day_count"] == 1
    assert overview["daily_curve"][0]["win_rate_pct"] == 100.0
    buy_item = next(d for d in overview["decisions"] if d["decision_type"] == "BUY")
    assert buy_item["market_snapshot"]["top_theme"] == "网络安全"
    assert buy_item["trace"]["conversation_id"] == "conv-abc-123"


def test_agent_evolution_overview_gracefully_handles_missing_files(tmp_path: Path) -> None:
    """验证本地无记忆/无 SKILL 文件时仍返回完整空结构，不抛异常。"""
    fake_cfg = SimpleNamespace(data_dir=tmp_path / "empty_data")
    overview = build_agent_evolution_overview(fake_cfg)
    assert overview["summary_stats"]["buy_total"] == 0
    assert overview["knowledge"]["source_available"] is False
    assert overview["decisions"] == []
    assert overview["archives"] == []
    assert parse_skill_knowledge(tmp_path / "missing.md")["sections"] == []


def test_parse_skill_knowledge_no_truncation_dedups_and_cleans_lessons(tmp_path: Path) -> None:
    """验证超长规则不被硬截断、summary 不与 details[0] 重复，且案例标签无残留反引号。"""
    long_text = "A" * 520 + " END_MARKER"
    skill_md = tmp_path / "SKILL.md"
    skill_md.write_text(
        "## 1. 测试章节\n\n"
        "1. **超长规则 (lesson: `2026-12-14/15 000559 万向钱潮`)**:\n"
        f"   - {long_text}\n"
        "   - 第二条补充细则 FULL_DETAIL\n",
        encoding="utf-8",
    )
    parsed = parse_skill_knowledge(skill_md)
    rule = parsed["sections"][0]["rules"][0]
    assert "END_MARKER" in rule["summary"]
    assert rule["details"] == ["第二条补充细则 FULL_DETAIL"]
    assert rule["lessons"] == ["2026-12-14/15 000559 万向钱潮"]
    assert "`" not in rule["lessons"][0]


def test_overview_merges_strategies_strips_prefixes_and_adds_neutral_count(tmp_path: Path) -> None:
    """验证同名分裂战法加权合并、英文枚举清洗、剧本前缀剥离以及每日曲线中性计数完整。"""
    data_dir = tmp_path / "data"
    portfolio_dir = data_dir / "portfolio"
    portfolio_dir.mkdir(parents=True)

    (portfolio_dir / "agent_evolution_memory.json").write_text(
        json.dumps({
            "top_winning_strategies": [
                {"strategy": "题材批量涨停潮·核心趋势补涨", "met_rate_pct": 100.0, "avg_ret_pct": 6.0, "n": 2},
                {"strategy": "题材批量涨停潮核心趋势补涨", "met_rate_pct": 80.0, "avg_ret_pct": 2.0, "n": 4},
            ],
            "weak_strategies_caution": [
                {"strategy": "主线浪潮核心中军点火(THEME_WAVE_CORE_IGNITION)", "met_rate_pct": 0.0, "avg_ret_pct": -0.5, "n": 2},
            ],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (portfolio_dir / "prediction_ledger.json").write_text(
        json.dumps({
            "predictions": [
                {
                    "id": "p1",
                    "date": "2026-12-21",
                    "code": "000001",
                    "name": "平安银行",
                    "strategy_label": "主线浪潮核心中军点火(THEME_WAVE_CORE_IGNITION)",
                    "plan_if_met": "达预期：次日冲高兑现",
                    "plan_if_miss": "不及预期：微亏离场",
                    "plan_if_stop": "破位证伪：无条件止损",
                    "entry_filled": True,
                    "outcome_status": "MET_EXPECTATION",
                },
                {
                    "id": "p2",
                    "date": "2026-12-21",
                    "code": "000002",
                    "name": "万科A",
                    "entry_filled": True,
                    "outcome_status": "NEUTRAL_HOLD",
                },
            ]
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    overview = build_agent_evolution_overview(SimpleNamespace(data_dir=data_dir))
    winners = overview["memory"]["top_winning_strategies"]
    assert len(winners) == 1
    assert winners[0]["strategy"] == "题材批量涨停潮·核心趋势补涨"
    assert winners[0]["n"] == 6
    assert winners[0]["met_rate_pct"] == 86.7
    assert winners[0]["avg_ret_pct"] == 3.33

    weak = overview["memory"]["weak_strategies_caution"]
    assert weak[0]["strategy"] == "主线浪潮核心中军点火"

    pt = overview["daily_curve"][0]
    assert pt["total_count"] == 2
    assert pt["met_count"] == 1
    assert pt["missed_count"] == 0
    assert pt["neutral_count"] == 1

    p1 = next(d for d in overview["decisions"] if d["id"] == "p1")
    assert p1["strategy_label"] == "主线浪潮核心中军点火"
    assert p1["plan_if_met"] == "次日冲高兑现"
    assert p1["plan_if_miss"] == "微亏离场"
    assert p1["plan_if_stop"] == "无条件止损"


def test_overview_portfolio_enrichment_redaction_and_trade_linking(tmp_path: Path) -> None:
    """验证实盘持仓聚合的浮盈亏、权重、无日期旧成交诚实归类、脱敏与 AI 决策联动关联。"""
    data_dir = tmp_path / "data"
    portfolio_dir = data_dir / "portfolio"
    portfolio_dir.mkdir(parents=True)

    (portfolio_dir / "prediction_ledger.json").write_text(
        json.dumps(
            {
                "predictions": [
                    {
                        "id": "pred-buy-1",
                        "date": "2026-12-11",
                        "session": "09:26早盘",
                        "code": "000426",
                        "name": "兴业银锡",
                        "entry_filled": True,
                        "outcome_status": "MET_EXPECTATION",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "sell_audit_ledger.json").write_text(
        json.dumps(
            {
                "sell_advices": [
                    {
                        "id": "sell-adv-1",
                        "sell_date": "2026-12-11",
                        "session": "10:30盘中",
                        "code": "000426",
                        "name": "兴业银锡",
                        "sell_price": 20.6,
                        "outcome_status": "GOOD_EXIT",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "live_portfolio_demo.trader.json").write_text(
        json.dumps(
            {
                "owner_id": "demo.trader",
                "broker": "国金证券QMT 联系 test@example.com",
                "updated_at": "2026-12-22T10:30:00+08:00",
                "last_sync_source": "qmt_builtin_python",
                "total_assets": 100000.0,
                "available_cash": 60000.0,
                "market_value": 40000.0,
                "position_ratio_pct": 40.0,
                "positions": [
                    {
                        "code": "2368",
                        "name": "太极股份",
                        "shares": 1000,
                        "available_shares": 1000,
                        "cost_price": 10.0,
                        "last_price": 12.0,
                    },
                    {
                        "code": "600036",
                        "name": "招商银行",
                        "shares": 1000,
                        "available_shares": 0,
                        "cost_price": 30.0,
                        "last_price": 28.0,
                        "market_value": 28000.0,
                    },
                ],
                "pending_orders": [
                    {
                        "code": "600036",
                        "name": "招商银行",
                        "side": "SELL",
                        "price": 29.0,
                        "shares": 500,
                        "status": "已报",
                        "order_time": "10:12:00",
                        "owner_id": "secret-owner",
                        "raw_text": "原始委托报文 test@example.com",
                        "source_package": "com.secret.pkg",
                    }
                ],
                "recent_trades": [
                    {
                        "event_id": "qmt-undated",
                        "side": "sell",
                        "code": "002368",
                        "name": "太极股份",
                        "price": 17.33,
                        "shares": 600,
                        "trade_time": "93811",
                        "owner_id": "secret-owner",
                        "raw_text": "敏感原文",
                        "source_package": "com.secret.pkg",
                    },
                    {
                        "event_id": "qmt-first-seen",
                        "side": "buy",
                        "code": "002368",
                        "name": "太极股份",
                        "price": 13.18,
                        "shares": 1000,
                        "trade_time": "93628",
                        "first_seen_at": "2026-12-20T09:37:00+08:00",
                    },
                    {
                        "event_id": "dated-sell",
                        "side": "sell",
                        "code": "000426",
                        "name": "兴业银锡",
                        "price": 20.63,
                        "shares": 900,
                        "trade_time": "2026-12-11 10:34",
                        "fill_type": "全部",
                        "applied_at": "2026-12-11T10:34:12+08:00",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "portfolio_daily_snapshots_demo.trader.json").write_text(
        json.dumps(
            [
                {
                    "date": "2026-12-11",
                    "updated_at": "2026-12-11T15:00:00+08:00",
                    "broker": "国金证券QMT",
                    "source": "qmt_builtin_python",
                    "total_assets": 98000.0,
                    "available_cash": 70000.0,
                    "market_value": 28000.0,
                    "position_ratio_pct": 28.57,
                    "positions": [
                        {
                            "code": "600036",
                            "name": "招商银行",
                            "shares": 1000,
                            "available_shares": 1000,
                            "cost_price": 30.0,
                            "last_price": 28.0,
                        }
                    ],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    overview = build_agent_evolution_overview(SimpleNamespace(data_dir=data_dir))
    serialized = json.dumps(overview, ensure_ascii=False)
    for forbidden in ("owner_id", "raw_text", "source_package", "secret-owner", "com.secret.pkg", "@example.com"):
        assert forbidden not in serialized

    stats = overview["summary_stats"]
    assert stats["holding_count"] == 2
    assert stats["position_ratio_pct"] == 40.0
    assert stats["live_trade_count"] == 3

    pf = overview["portfolio"]
    assert pf["available"] is True
    # 按市值降序排列：招商银行(28000) 在 太极股份(12000) 之前。
    assert [p["code"] for p in pf["positions"]] == ["600036", "002368"]
    cmb, tj = pf["positions"]
    assert cmb["weight_pct"] == 28.0
    assert cmb["unrealized_pnl"] == -2000.0
    assert cmb["unrealized_pnl_pct"] == -6.67
    assert tj["market_value"] == 12000.0
    assert tj["weight_pct"] == 12.0
    assert tj["unrealized_pnl"] == 2000.0
    assert tj["unrealized_pnl_pct"] == 20.0
    assert pf["total_unrealized_pnl"] == 0.0
    assert pf["total_unrealized_pnl_pct"] == 0.0

    # 挂单不含敏感字段。
    assert len(pf["pending_orders"]) == 1
    assert pf["pending_orders"][0]["side"] == "sell"

    # 成交排序：有日期降序在先，空日期诚实排最后且不乱关联。
    assert [t["event_id"] for t in pf["trades"]] == ["qmt-first-seen", "dated-sell", "qmt-undated"]
    t_first_seen, t_dated, t_undated = pf["trades"]
    assert t_first_seen["trade_date"] == "2026-12-20"
    assert t_first_seen["trade_clock"] == "09:36:28"
    assert t_first_seen["trade_time_display"] == "2026-12-20 09:36:28"
    assert t_dated["linked_decision_id"] == "sell-adv-1"
    assert t_dated["linked_decision_type"] == "SELL"
    assert t_dated["amount"] == round(20.63 * 900, 2)
    assert t_undated["trade_date"] == ""
    assert t_undated["trade_clock"] == "09:38:11"
    assert t_undated["trade_time_display"] == "09:38:11"
    assert t_undated["linked_decision_id"] is None
    assert t_undated["linked_decision_type"] is None

    # 每日快照升序返回，并合并当前最新一日且附带当日成交统计。
    snaps = pf["daily_snapshots"]
    assert [s["date"] for s in snaps] == ["2026-12-11", "2026-12-22"]
    assert snaps[0]["day_sell_count"] == 1
    assert snaps[0]["day_buy_count"] == 0
    assert snaps[0]["day_trade_amount"] == round(20.63 * 900, 2)
    assert snaps[0]["position_count"] == 1
    assert snaps[1]["total_assets"] == 100000.0
    assert snaps[1]["position_count"] == 2


def test_overview_portfolio_missing_file_returns_empty_shape(tmp_path: Path) -> None:
    """验证缺失实盘持仓文件时返回完整空态结构且汇总统计归零。"""
    overview = build_agent_evolution_overview(SimpleNamespace(data_dir=tmp_path / "no_data"))
    assert overview["portfolio"] == {
        "available": False,
        "broker": "",
        "updated_at": "",
        "last_sync_source": "",
        "total_assets": None,
        "available_cash": None,
        "market_value": None,
        "position_ratio_pct": None,
        "total_unrealized_pnl": None,
        "total_unrealized_pnl_pct": None,
        "daily_pnl": None,
        "daily_pnl_pct": None,
        "cumulative_pnl": None,
        "cumulative_pnl_pct": None,
        "baseline_assets": None,
        "baseline_date": "",
        "benchmark_name": "上证指数",
        "positions": [],
        "pending_orders": [],
        "trades": [],
        "daily_snapshots": [],
    }
    assert overview["summary_stats"]["holding_count"] == 0
    assert overview["summary_stats"]["position_ratio_pct"] is None
    assert overview["summary_stats"]["live_trade_count"] == 0


def test_overview_redacts_paths_domains_and_fixes_edge_cases(tmp_path: Path) -> None:
    """验证脱敏覆盖本地路径与内部域名、last_price=0 不算假 -100% 浮亏、空 code 不误关联、VETO 0.0 不被覆盖及历史快照统计回退。"""
    data_dir = tmp_path / "data"
    portfolio_dir = data_dir / "portfolio"
    skill_dir = tmp_path / ".agents" / "skills" / "a-share-trading-discipline"
    portfolio_dir.mkdir(parents=True)
    skill_dir.mkdir(parents=True)

    (skill_dir / "SKILL.md").write_text(
        "## 1. 接口说明 https://secret-fn.fn.internal/api/x\n\n"
        "1. **规则含路径 file:///Users/alice/repo/secret.json**:\n"
        "   - 参考 /home/bob/data.csv 与 internal.corp.internal/wiki 联系 owner@example.com。\n",
        encoding="utf-8",
    )
    (portfolio_dir / "agent_evolution_memory.json").write_text(
        json.dumps(
            {
                "top_failure_reasons": [{"reason": "见 file:///Users/alice/a.md"}],
                "sell_timing_summary": {
                    "recent_sold_early": [{"note": "https://ova.corp.internal/x"}],
                },
                "veto_accuracy_summary": {
                    "recent_false_vetos": [{"note": "alice@example.com"}],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "sell_audit_ledger.json").write_text(
        json.dumps(
            {
                "sell_advices": [
                    {
                        "id": "s-ctx",
                        "sell_date": "2026-12-11",
                        "code": "000001",
                        "name": "平安银行",
                        "sector_context": {"key_lesson": "参考 /Users/alice/note.md"},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "veto_audit_ledger.json").write_text(
        json.dumps(
            {
                "veto_records": [
                    {
                        "id": "v-zero",
                        "veto_date": "2026-12-12",
                        "code": "",
                        "name": "缺代码测试",
                        "t1_return_pct": 0.0,
                        "max_up_5d_pct": 12.5,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "live_portfolio_demo.json").write_text(
        json.dumps(
            {
                "broker": "国金证券QMT",
                "updated_at": "2026-12-22T10:30:00+08:00",
                "total_assets": 50000.0,
                "available_cash": 40000.0,
                "positions": [
                    {
                        "code": "002368",
                        "name": "太极股份",
                        "shares": 1000,
                        "available_shares": 1000,
                        "cost_price": 10.0,
                        "last_price": 0.0,
                    }
                ],
                "recent_trades": [
                    {
                        "event_id": "no-code-trade",
                        "side": "buy",
                        "code": "",
                        "name": "缺代码成交",
                        "price": 10.0,
                        "shares": 100,
                        "trade_time": "2026-12-12 09:35",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "portfolio_daily_snapshots_demo.json").write_text(
        json.dumps(
            [
                {
                    "date": "2026-12-01",
                    "updated_at": "2026-12-01T15:00:00+08:00",
                    "broker": "国金证券QMT",
                    "total_assets": 50000.0,
                    "available_cash": 50000.0,
                    "positions": [],
                    "day_buy_count": 2,
                    "day_sell_count": 1,
                    "day_trade_amount": 32100.5,
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    overview = build_agent_evolution_overview(SimpleNamespace(data_dir=data_dir))
    assert overview["updated_at"].endswith("+08:00")

    serialized = json.dumps(overview, ensure_ascii=False)
    for forbidden in ("file:///Users/", "/Users/", "/home/", "corp.internal", "example.com", "@"):
        assert forbidden not in serialized

    # last_price=0 视为无有效现价，不算出虚假 -100% 浮亏，市值缺失回退成本价。
    pos = overview["portfolio"]["positions"][0]
    assert pos["last_price"] is None
    assert pos["market_value"] == 10000.0
    assert pos["unrealized_pnl"] is None
    assert pos["unrealized_pnl_pct"] is None
    assert overview["portfolio"]["total_unrealized_pnl"] is None

    # 空 code 成交不应与同样空 code 的 VETO 决策在 000000 误关联。
    trade = overview["portfolio"]["trades"][0]
    assert trade["code"] == ""
    assert trade["linked_decision_id"] is None
    assert trade["linked_decision_type"] is None

    # VETO 的 t1_return_pct == 0.0 不应被 max_up_5d_pct 覆盖。
    veto_item = next(d for d in overview["decisions"] if d["id"] == "v-zero")
    assert veto_item["actual_ret_pct"] == 0.0

    # 超出 recent_trades 窗口的历史快照回退持久化统计。
    old_snap = next(s for s in overview["portfolio"]["daily_snapshots"] if s["date"] == "2026-12-01")
    assert old_snap["day_buy_count"] == 2
    assert old_snap["day_sell_count"] == 1
    assert old_snap["day_trade_amount"] == 32100.5


def test_overview_portfolio_pnl_timeline_and_benchmark_fallback(tmp_path: Path, monkeypatch) -> None:
    """验证多日快照的当日盈亏、累积盈亏、上证基准对比计算与基准缺失降级。"""
    import app.services.agent_evolution_view as view_mod

    data_dir = tmp_path / "data"
    portfolio_dir = data_dir / "portfolio"
    portfolio_dir.mkdir(parents=True)

    (portfolio_dir / "live_portfolio_demo.json").write_text(
        json.dumps(
            {
                "broker": "国金证券QMT",
                "updated_at": "2026-12-22T14:00:00+08:00",
                "total_assets": 107000.0,
                "available_cash": 87000.0,
                "market_value": 20000.0,
                "position_ratio_pct": 18.69,
                "positions": [],
                "recent_trades": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (portfolio_dir / "portfolio_daily_snapshots_demo.json").write_text(
        json.dumps(
            [
                {
                    "date": "2026-12-17",
                    "updated_at": "2026-12-17T15:00:00+08:00",
                    "broker": "国金证券QMT",
                    "total_assets": 100000.0,
                    "available_cash": 100000.0,
                    "positions": [],
                },
                {
                    "date": "2026-12-18",
                    "updated_at": "2026-12-18T15:00:00+08:00",
                    "broker": "国金证券QMT",
                    "total_assets": 105000.0,
                    "available_cash": 85000.0,
                    "positions": [],
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        view_mod,
        "_load_shanghai_index_closes",
        lambda _pdir, _start, _end: {
            "2026-12-17": 4000.0,
            "2026-12-18": 4040.0,
            "2026-12-22": 3960.0,
        },
    )
    overview = build_agent_evolution_overview(SimpleNamespace(data_dir=data_dir))
    pf = overview["portfolio"]
    assert pf["benchmark_name"] == "上证指数"
    assert pf["baseline_date"] == "2026-12-17"
    assert pf["baseline_assets"] == 100000.0
    assert pf["daily_pnl"] == 2000.0
    assert pf["daily_pnl_pct"] == 1.9
    assert pf["cumulative_pnl"] == 7000.0
    assert pf["cumulative_pnl_pct"] == 7.0

    snaps = pf["daily_snapshots"]
    assert [s["date"] for s in snaps] == ["2026-12-17", "2026-12-18", "2026-12-22"]
    assert snaps[0]["daily_pnl"] == 0.0
    assert snaps[0]["daily_pnl_pct"] == 0.0
    assert snaps[0]["cumulative_pnl"] == 0.0
    assert snaps[0]["cumulative_pnl_pct"] == 0.0
    assert snaps[0]["benchmark_return_pct"] == 0.0
    assert snaps[1]["daily_pnl"] == 5000.0
    assert snaps[1]["daily_pnl_pct"] == 5.0
    assert snaps[1]["benchmark_return_pct"] == 1.0
    assert snaps[2]["cumulative_pnl"] == 7000.0
    assert snaps[2]["cumulative_pnl_pct"] == 7.0
    assert snaps[2]["benchmark_return_pct"] == -1.0

    # 基准数据缺失时应优雅降级为 None，不抛异常。
    monkeypatch.setattr(view_mod, "_load_shanghai_index_closes", lambda _pdir, _start, _end: {})
    overview_no_bench = build_agent_evolution_overview(SimpleNamespace(data_dir=data_dir))
    assert all(s["benchmark_return_pct"] is None for s in overview_no_bench["portfolio"]["daily_snapshots"])
    assert overview_no_bench["portfolio"]["cumulative_pnl"] == 7000.0
