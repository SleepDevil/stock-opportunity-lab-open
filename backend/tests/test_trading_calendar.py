from datetime import date

from app.config import AppConfig
from app.services import trading_calendar


def test_calendar_excludes_closed_and_future_days(tmp_path, monkeypatch):
    monkeypatch.setattr(trading_calendar, "fetch_calendar_dates", lambda: [
        "2026-09-30", "2026-10-08", "2026-11-06", "2026-11-08", "2026-11-09", "2026-12-31",
    ])
    result = trading_calendar.load_trading_calendar(AppConfig(data_dir=tmp_path), today=date(2026, 11, 8))
    assert result["today"] == "2026-11-08"
    assert result["dates"] == ["2026-09-30", "2026-10-08", "2026-11-06"]
    assert "2026-10-01" not in result["dates"]


def test_calendar_reuses_verified_cache_when_source_is_unavailable(tmp_path, monkeypatch):
    config = AppConfig(data_dir=tmp_path)
    monkeypatch.setattr(trading_calendar, "fetch_calendar_dates", lambda: ["2026-11-06", "2026-12-31"])
    trading_calendar.load_trading_calendar(config, today=date(2026, 11, 7))
    def unavailable():
        raise RuntimeError("source unavailable")
    monkeypatch.setattr(trading_calendar, "fetch_calendar_dates", unavailable)
    result = trading_calendar.load_trading_calendar(config, today=date(2026, 11, 8))
    assert result["dates"] == ["2026-11-06"]
