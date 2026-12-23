from datetime import datetime
import threading

from app.config import AppConfig
from app.services import watchlist_schedule as schedule
from test_regulatory_card import report as sample_report


def targets():
    return [schedule.CommentaryTarget("one", "one@example.com", "chat1", "https://stock.example.com", [{"code": "002242", "name": "九阳股份"}]),
            schedule.CommentaryTarget("two", "two@example.com", "chat2", "https://stock.example.com", [{"code": "600519", "name": "贵州茅台"}])]


def test_only_1430_slot_loads_one_shared_report_for_all_subscribers_without_commentary(tmp_path, monkeypatch):
    """Verify regulatory alerts broadcast at 14:30 (not 14:00 or 15:01) without triggering commentary."""
    calls, delivered = [], []
    intraday_report = {**sample_report(), "phase": "intraday", "generated_at": "2026-11-13T14:30:10+08:00"}
    monkeypatch.setattr(schedule, "commentary_targets", lambda config: targets())
    monkeypatch.setattr(schedule, "closing_regulatory_report", lambda config, date, stocks, **kw: calls.append((date, stocks)) or intraday_report)
    monkeypatch.setattr(schedule, "run_target_commentary", lambda config, target, slot, now, **kw: delivered.append((slot.label, kw)) or {"status": "sent"})
    monkeypatch.setattr(schedule, "send_feishu_card", lambda card, chat_id, **kw: delivered.append((chat_id, card)) or True)
    config = AppConfig(data_dir=tmp_path, database_url=None)
    schedule.run_watchlist_timer(config, now=datetime.fromisoformat("2026-11-13T14:00:10+08:00"))
    schedule.run_watchlist_timer(config, now=datetime.fromisoformat("2026-11-13T15:01:10+08:00"))
    assert calls == []
    assert not any(label in {"chat1", "chat2"} for label, _ in delivered)
    delivered.clear()
    result = schedule.run_watchlist_timer(config, now=datetime.fromisoformat("2026-11-13T14:30:10+08:00"))
    assert len(calls) == 1
    assert {stock["code"] for stock in calls[0][1]} == {"002242", "600519"}
    assert result["results"] == []
    assert result["status"] == "sent"
    cards = [payload for label, payload in delivered if label in {"chat1", "chat2"}]
    assert len(cards) == 2
    assert all(card["header"]["title"]["content"] == "异动预警" for card in cards)
    assert all("14:30 盘中" in card["header"]["subtitle"]["content"] for card in cards)


def test_1430_regulatory_task_deduplicates_one_card_per_chat(tmp_path, monkeypatch):
    """Verify explicit regulatory_alerts task sends one card per chat and deduplicates repeats."""
    group = targets()[0]
    intraday_report = {**sample_report(), "phase": "intraday", "generated_at": "2026-11-13T14:30:10+08:00"}
    monkeypatch.setattr(schedule, "commentary_targets", lambda config: [group, schedule.CommentaryTarget("three", "three@example.com", group.chat_id, group.platform_url, group.stocks)])
    monkeypatch.setattr(schedule, "run_target_commentary", lambda *args, **kw: (_ for _ in ()).throw(AssertionError("14:30 must not run commentary")))
    monkeypatch.setattr(schedule, "closing_regulatory_report", lambda *args, **kw: intraday_report)
    delivered = []
    monkeypatch.setattr(schedule, "send_feishu_card", lambda card, chat_id, **kw: delivered.append((card, chat_id)) or True)
    config = AppConfig(data_dir=tmp_path, database_url=None)
    now = datetime.fromisoformat("2026-11-13T14:30:10+08:00")
    first = schedule.run_watchlist_timer(config, now=now, task=schedule.REGULATORY_ALERT_TASK)
    second = schedule.run_watchlist_timer(config, now=now, task=schedule.REGULATORY_ALERT_TASK)
    assert len(delivered) == 1
    assert first["regulatory_results"][0]["status"] == "sent"
    assert second["regulatory_results"][0]["status"] == "deduplicated"
    assert first["results"] == []


def test_regulatory_report_accepts_intraday_phase_and_rejects_historical(tmp_path, monkeypatch):
    """Verify closing_regulatory_report accepts 14:30 intraday reports and rejects historical ones."""
    config = AppConfig(data_dir=tmp_path, database_url=None)
    intraday = {**sample_report(), "trade_date": "20261124", "phase": "intraday"}
    monkeypatch.setattr(schedule, "load_regulatory_alerts", lambda *args, **kw: intraday)
    assert schedule.closing_regulatory_report(config, "20261124", [], timeout=2)["phase"] == "intraday"
    historical = {**sample_report(), "trade_date": "20261124", "phase": "historical"}
    monkeypatch.setattr(schedule, "load_regulatory_alerts", lambda *args, **kw: historical)
    assert schedule.closing_regulatory_report(config, "20261124", [], timeout=2)["data_status"] == "unavailable"


def test_blocked_data_source_returns_missing_report_within_overall_budget(tmp_path, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(schedule, "load_regulatory_alerts", lambda *args, **kw: release.wait(5))
    try:
        report = schedule.closing_regulatory_report(AppConfig(data_dir=tmp_path, database_url=None), "20261113", [], timeout=0.02)
        assert report["data_status"] == "unavailable"
        assert not report["disclosures_complete"]
    finally:
        release.set()


def test_zero_evaluated_candidates_skips_false_negative_delivery(tmp_path, monkeypatch):
    """Ensure closing broadcast does not send a 'no movements' card when zero candidates were evaluated."""
    group = targets()[0]
    empty_eval_report = {
        "trade_date": "20261124",
        "phase": "closing",
        "data_status": "partial",
        "disclosures_complete": True,
        "candidate_count": 407,
        "evaluated_count": 0,
        "failed_count": 407,
        "items": [],
        "disclosures": [
            {"code": "002148", "name": "北纬科技", "trade_date": "20261120", "kind": "ordinary", "asset_type": "stock", "reason": "3日异动"},
        ],
    }
    monkeypatch.setattr(schedule, "closing_regulatory_report", lambda *args, **kw: empty_eval_report)
    sent = []
    monkeypatch.setattr(schedule, "send_feishu_card", lambda card, chat_id, **kw: sent.append(chat_id) or True)
    config = AppConfig(data_dir=tmp_path, database_url=None)
    slot = schedule.ScheduledSlot("20261124", "15:01", "20261124-1501", datetime.fromisoformat("2026-11-24T15:01:00+08:00"))
    results = schedule.deliver_closing_regulatory_cards(config, [group], slot)
    assert sent == []
    assert results == [{"target": group.chat_id, "status": "snapshot_not_current"}]
