from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.stock_quotes import SHANGHAI_TZ
from scripts.sync_portfolio_qmt import (
    QUOTE_PREFIX,
    SYNC_PREFIX,
    extract_latest_prefixed_json,
    load_fresh_qmt_quotes,
    save_qmt_live_quotes,
)


def test_extract_latest_prefixed_json_parses_both_channels() -> None:
    """验证倒序提取函数能准确从混合日志中分别提取最新持仓与五档盘口 JSON。"""
    log_text = "\n".join([
        '2026-12-21 09:30:01 output = ' + SYNC_PREFIX + json.dumps({"total_assets": 100000.0, "seq": 1}),
        '2026-12-21 09:30:02 output = ' + QUOTE_PREFIX + json.dumps({"updated_at": "2026-12-21T09:30:02+08:00", "quotes": {"002368": {"price": 15.60}}}),
        '2026-12-21 09:30:05 output = ' + SYNC_PREFIX + json.dumps({"total_assets": 102047.0, "seq": 2}),
        '2026-12-21 09:30:06 output = ' + QUOTE_PREFIX + "{invalid-json",
    ])
    sync_data = extract_latest_prefixed_json(log_text, SYNC_PREFIX)
    quote_data = extract_latest_prefixed_json(log_text, QUOTE_PREFIX)
    assert sync_data is not None and sync_data["seq"] == 2
    assert quote_data is not None and quote_data["quotes"]["002368"]["price"] == 15.60
    assert extract_latest_prefixed_json(log_text, "UNKNOWN_PREFIX:") is None


def test_save_and_load_fresh_qmt_quotes_respects_ttl(tmp_path: Path) -> None:
    """验证新鲜 QMT 快照返回完整五档与封单额，过期快照自动返回空字典以无感降级。"""
    fake_cfg = SimpleNamespace(data_dir=tmp_path)
    fresh_ts = datetime.now(SHANGHAI_TZ).isoformat()
    save_qmt_live_quotes(
        fake_cfg,
        {
            "source": "qmt_l1_tick",
            "updated_at": fresh_ts,
            "quotes": {
                "002368": {
                    "code": "002368",
                    "price": 15.75,
                    "open": 15.75,
                    "high": 15.75,
                    "low": 15.75,
                    "previous_close": 14.32,
                    "volume": 207000,
                    "amount": 3.26e8,
                    "bidPrice": [15.75, 15.74, 15.73, 15.72, 15.71],
                    "bidVol": [209000, 1200, 500, 300, 200],
                    "askPrice": [0, 0, 0, 0, 0],
                    "askVol": [0, 0, 0, 0, 0],
                }
            },
        },
    )

    loaded = load_fresh_qmt_quotes(max_age_seconds=45.0, config=fake_cfg)
    assert "002368" in loaded
    q = loaded["002368"]
    assert q["quote_source"] == "qmt_l1"
    assert q["pct_change"] == 9.99
    assert q["bid1_seal_yi"] == round((15.75 * 209000 * 100.0) / 1e8, 4)
    assert q["ask1_pressure_yi"] == 0.0
    assert len(q["bid_prices"]) == 5

    # 写入超过 45 秒的过期快照 -> 自动降级返回空字典
    stale_ts = (datetime.now(SHANGHAI_TZ) - timedelta(seconds=120)).isoformat()
    save_qmt_live_quotes(
        fake_cfg,
        {
            "source": "qmt_l1_tick",
            "updated_at": stale_ts,
            "quotes": {"002368": {"code": "002368", "price": 15.75}},
        },
    )
    assert load_fresh_qmt_quotes(max_age_seconds=45.0, config=fake_cfg) == {}
