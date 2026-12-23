import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

from app.services.name_theme import annotate_name_themes, detect_name_themes
from app.services.news_theme import market_news_items, source_item, sources_as_of
from app.services.recommendation_strategy_optimizer import entry_filter_matches, evaluate_entry_filters
from app.services.recommendation_trade_execution import ExecutionStrategy, summarize_outcomes


def market(names: list[str], changes: list[float]) -> pd.DataFrame:
    return pd.DataFrame([
        {"代码": f"600{i:03d}", "名称": name, "涨跌幅": change, "成交额": 600_000_000}
        for i, (name, change) in enumerate(zip(names + [f"基准{i}" for i in range(10)], changes + [0] * 10))
    ])


def test_name_breadth_uses_entire_group_and_is_not_driven_by_one_winner():
    frame = market(["东方日升", "日出东方", "大东方", "东方海洋"], [10, -1, -1, -1])
    assert not detect_name_themes(frame, "20261106")
    frame.loc[:3, "涨跌幅"] = [9, 7, 5, -1]
    themes = detect_name_themes(frame, "20261106")
    theme = next(item for item in themes if item["name"] == "名称·东方")
    assert theme["member_count"] == 4
    assert theme["breadth_pct"] == 75
    assert {stock["name"] for stock in theme["stocks"]} == {"东方日升", "日出东方", "大东方", "东方海洋"}
    annotated = annotate_name_themes(frame, themes)
    assert annotated.loc[0, "名称联动确认"]
    assert not annotated.loc[4, "名称联动确认"]
    pd.testing.assert_frame_equal(annotated[frame.columns], frame)


def test_zodiac_homophones_require_catalyst_and_match_full_syllables():
    frame = market(["九阳股份", "澳洋健康", "红太阳", "洋河股份", "襄阳轴承"], [5, 6, 7, 0, 1])
    assert not any("生肖" in theme["name"] for theme in detect_name_themes(frame, "20261106"))
    item = source_item("羊年生肖话题", "市场讨论羊年谐音", "https://example.com/a", "测试", "2026-11-06", "news_search")
    theme = next(theme for theme in detect_name_themes(frame, "20261106", [item]) if "生肖" in theme["name"])
    assert len(theme["stocks"]) == 5
    assert item["id"] in theme["source_ids"]
    quiet = frame.assign(涨跌幅=0)
    assert detect_name_themes(quiet, "20261106", [item])[0]["signal_status"] == "watch"


def test_historical_zodiacs_in_current_article_do_not_become_current_themes():
    frame = market(["九阳股份", "澳洋健康", "红太阳", "金牛化工", "罗牛山", "公牛集团"], [0] * 6)
    item = source_item("羊年题材复盘", "2027羊年行情，回顾2021牛年金牛化工", "", "测试", "2026-11-06", "news_search")
    themes = detect_name_themes(frame, "20261106", [item])
    assert [t["name"] for t in themes] == ["生肖谐音·羊年·yang"]


def test_duplicate_rows_and_missing_prices_cannot_inflate_breadth():
    frame = market(["东方日升", "大东方", "东方海洋"], [9, 8, float("nan")])
    assert not detect_name_themes(pd.concat([frame, frame.iloc[:1]]), "20261106")
    assert not detect_name_themes(pd.DataFrame(), "20261106")


def test_reported_name_theme_remains_watch_without_confirmed_breadth_or_amount():
    frame = market(["东方日升", "大东方", "东方海洋", "东方电缆"], [9, 8, -1, -2])
    item = source_item('A股“东方”系，多股涨停', '名称带有“东方”字样的个股活跃',
                       "https://example.com/name-theme", "测试", "2026-11-06 13:33", "news_search")
    theme = next(t for t in detect_name_themes(frame, "20261106", [item]) if t["name"] == "名称·东方")
    assert theme["signal_status"] == "watch"
    assert theme["breadth_pct"] == 50
    assert item["id"] in theme["source_ids"]
    assert not annotate_name_themes(frame, [theme])["名称联动确认"].any()

    frame.loc[:3, "涨跌幅"] = [9, 8, 7, 6]
    frame = frame.drop(columns="成交额")
    theme = next(t for t in detect_name_themes(frame, "20261106", [item]) if t["name"] == "名称·东方")
    assert theme["breadth_pct"] == 100
    assert theme["signal_status"] == "watch"
    assert "量价覆盖 0.0%" in theme["catalyst"]
    json.dumps(theme, allow_nan=False)

    unrelated = dict(item, title="东方日升发布业绩公告", content="东方财富报道上市公司公告")
    assert not detect_name_themes(frame, "20261106", [unrelated])


def test_news_scan_keeps_name_watch_without_reusing_stale_prices(tmp_path, monkeypatch):
    from app.config import AppConfig
    from app.models import NewsThemeScanResponse
    from app.services.news_theme import run_news_theme_scan
    monkeypatch.delenv("STOCK_LAB_NEWS_AI_COMMAND", raising=False)
    config = AppConfig(data_dir=tmp_path)
    config.ensure_dirs()
    market(["东方日升", "日出东方", "大东方"], [9, 7, 5]).to_csv(
        config.raw_dir / "spot_20261105.csv", index=False)

    class Provider:
        def market_news(self, day):
            return pd.DataFrame([{"title": 'A股“东方”系，多股涨停', "published_at": "2026-11-06 13:33"}])

        def notices(self, day):
            return pd.DataFrame()

        def cctv_news(self, day):
            return pd.DataFrame()

        def news_search(self, keyword, page_size=20):
            return pd.DataFrame()

    result = run_news_theme_scan(config, "20261106", provider=Provider())
    theme = next(t for t in result["themes"] if t["name"] == "名称·东方")
    assert theme["signal_status"] == "watch"
    assert theme["breadth_pct"] is None
    assert "缺少同日行情" in theme["catalyst"]
    assert len(theme["stocks"]) == 3
    assert all(e["source"] != "全市场快照" for e in theme["evidence"])
    NewsThemeScanResponse(**result)
    json.dumps(result, allow_nan=False)


def test_name_theme_can_be_opened_for_fund_flow_without_future_snapshots(tmp_path):
    from app.config import AppConfig
    from app.models import ThemeFlowResponse
    from app.services.news_theme import save_news_theme_scan
    from app.services.theme_flow import load_spot_snapshot, run_theme_flow
    config = AppConfig(data_dir=tmp_path)
    config.ensure_dirs()
    frame = market(["东方日升", "日出东方", "大东方"], [9, 7, 5])
    frame.to_csv(config.raw_dir / "spot_20261106.csv", index=False)
    assert load_spot_snapshot(config, "20261105").empty
    themes = detect_name_themes(frame, "20261106")
    save_news_theme_scan(config, "20261106", {"evidence_version": 2, "themes": themes})
    result = run_theme_flow(config, "名称·东方", "20261106", include_fund_flow=False)
    assert result["theme"]["match_source"] == "news_scan"
    assert result["summary"]["stock_count"] == 3
    ThemeFlowResponse(**result)


def test_news_cutoff_rejects_future_undated_and_stale_items():
    dates = ["2026-11-06 23:59:59", "2026-11-06T16:00:00Z", "2026-10-01", "", "garbage"]
    items = [source_item(str(i), "羊年", "", "测试", day, "news_search") for i, day in enumerate(dates)]
    assert [item["title"] for item in sources_as_of(items, "20261106")] == ["0"]
    undated = market_news_items(pd.DataFrame([{"title": "最新消息", "summary": "羊年"}]), "20200101")
    assert undated[0]["published_at"] == ""
    assert not sources_as_of(undated, "20200101")


def test_five_wins_are_not_eighty_percent_confidence_and_open_trades_are_excluded():
    summary = summarize_outcomes([{"status": "closed", "net_return_pct": 2}] * 5 + [{"status": "open", "net_return_pct": 100}])
    assert summary["realized_win_rate_pct"] == 100
    assert summary["win_rate_lower_95_pct"] == pytest.approx(56.5518, abs=0.001)
    assert summary["closed_count"] == 5
    assert summary["payoff_ratio"] is None


def test_overlapping_history_caches_use_previous_session_close():
    from app.services.recommendation_performance import normalize_daily_frame
    frame = pd.DataFrame({"日期": ["2026-11-05", "2026-11-06", "2026-11-05", "2026-11-06"],
                          "收盘": [10, 11, 10, 11]})
    normalized = normalize_daily_frame(frame)
    assert normalized.iloc[1]["昨收"] == 10


def test_pool_timing_warning_is_idempotent_and_includes_same_day_selection():
    from app.services.quant_engine import annotate_pool_timing
    status = {"message": "vectorbt 可用"}
    annotate_pool_timing(status, "20260602", "20260602")
    annotate_pool_timing(status, "20260602", "20260602")
    assert status["message"].count("事后选股") == 1
    assert status["selection_bias_detected"]
    for screen_date in (None, "20260531"):
        status = {}
        annotate_pool_timing(status, screen_date, "20260601")
        assert not status["selection_bias_detected"]


def test_entry_filters_reject_missing_and_invalid_features():
    assert entry_filter_matches({}, "all")
    assert not entry_filter_matches({}, "liquid_cool")
    assert not entry_filter_matches({"features": {"名称联动确认": "false"}}, "name_confirmed")
    assert entry_filter_matches({"features": {"名称联动确认": True}}, "name_confirmed")
    features = {"成交额": 600_000_000, "涨跌幅": 4, "换手率": 5, "量比": 2, "60日涨跌幅": 20}
    assert entry_filter_matches({"features": features}, "liquid_cool")
    assert entry_filter_matches({"features": features}, "moderate_trend")
    assert not entry_filter_matches({"features": {**features, "涨跌幅": 9}}, "liquid_cool")


def test_optimizer_rejects_duplicate_and_same_day_recommendations():
    from app.services.recommendation_strategy_optimizer import normalize_samples
    sample = {"report_date": "20261105", "entry_date": "20261106", "symbol": "600000"}
    rows, invalid, future = normalize_samples([sample, sample, {**sample, "entry_date": "20261105"}], "20261106")
    assert len(rows) == 1
    assert invalid == 2
    assert future == 0


def test_training_selection_prefers_target_win_rate_when_payoff_is_eligible():
    from dataclasses import replace
    from app.services.recommendation_strategy_optimizer import select_candidate
    baseline = ExecutionStrategy()
    high_expectancy = {"strategy": baseline, "eligible": True, "distance": 0,
                       "metrics": {"expectancy_pct": 5, "realized_win_rate_pct": 60, "payoff_ratio": 3}}
    target = {"strategy": replace(baseline, stop_loss_pct=0.035), "eligible": True, "distance": 1,
              "metrics": {"expectancy_pct": 3, "realized_win_rate_pct": 85, "payoff_ratio": 1.5}}
    assert select_candidate([high_expectancy, target], baseline) is target


def test_oos_results_cannot_select_entry_filter(monkeypatch):
    from app.services import recommendation_strategy_optimizer as optimizer

    def simulate(samples, strategy, cutoff):
        return [{"status": "closed", "net_return_pct": sample["result"]} for sample in samples]

    monkeypatch.setattr(optimizer, "simulate_samples", simulate)
    train = [{"report_date": str(i // 10), "result": 3 if i % 4 else -1,
              "features": {"成交额": 600_000_000, "涨跌幅": 4, "换手率": 5, "量比": 2}}
             for i in range(40)]
    oos = [{**row, "result": 10} for row in train]
    first = evaluate_entry_filters(train, oos, ExecutionStrategy(), "20260101", "20260201")
    second = evaluate_entry_filters(train, [{**row, "result": -10} for row in oos], ExecutionStrategy(), "20260101", "20260201")
    assert first["selected_key"] == second["selected_key"]
    assert not first["target_passed"]  # No losses cannot establish a payoff ratio.
    assert not second["target_passed"]


def test_archive_review_does_not_invent_missing_recent_recommendations(tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts" / "review_strategy_window.py"
    spec = importlib.util.spec_from_file_location("review_strategy_window", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "screen_20260601.json").write_text("[]")
    result = module.review_window([tmp_path], "20260907", "20261107")
    assert result["status"] == "no_recommendations"
    assert result["baseline_metrics"]["realized_win_rate_pct"] is None
    assert not result["optimization"]["production_activated"]
    json.dumps(result, allow_nan=False)
    with pytest.raises(ValueError):
        module.review_window([tmp_path], "20261107", "20260907")
