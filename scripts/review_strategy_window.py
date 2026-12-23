"""Replay archived recommendations without updating reports, settings or databases."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.recommendation_performance import build_optimizer_samples, normalize_daily_frame
from app.services.recommendation_strategy_optimizer import optimize_strategy, simulate_samples
from app.services.recommendation_trade_execution import ExecutionStrategy, summarize_outcomes
from app.utils import normalize_trade_date


def review_window(data_dirs: list[Path], start: str, end: str) -> dict:
    start, end = normalize_trade_date(start), normalize_trade_date(end)
    if start > end:
        raise ValueError("start must not follow end")
    reports: dict[str, pd.DataFrame] = {}
    available_dates: set[str] = set()
    inputs: list[str] = []
    for root in data_dirs:
        if not root.is_dir():
            raise ValueError(f"Data directory does not exist: {root}")
        for path in sorted((root / "reports").glob("screen_*.json")):
            match = re.fullmatch(r"screen_(\d{8})", path.stem)
            if not match:
                continue
            day = match[1]
            available_dates.add(day)
            if start <= day <= end and day not in reports:
                rows = json.loads(path.read_text())
                if not isinstance(rows, list):
                    raise ValueError(f"Expected recommendation array: {path}")
                reports[day] = pd.DataFrame(rows)
                inputs.append(str(path))
    symbols = {str(code).zfill(6) for frame in reports.values() if "代码" in frame
               for code in frame["代码"]}
    histories = {}
    for symbol in sorted(symbols):
        frames = []
        for root in data_dirs:
            for path in sorted((root / "history").glob(f"{symbol}_*_none.csv")):
                frames.append(pd.read_csv(path))
                inputs.append(str(path))
        histories[symbol] = normalize_daily_frame(pd.concat(frames, ignore_index=True) if frames else pd.DataFrame())
    index_frames = []
    for root in data_dirs:
        for path in sorted((root / "history").glob("index_sh000001_*.csv")):
            index_frames.append(pd.read_csv(path))
            inputs.append(str(path))
    index = normalize_daily_frame(pd.concat(index_frames, ignore_index=True) if index_frames else pd.DataFrame())
    calendar = sorted({day for day in index["date_key"] if start <= day <= end})
    samples = build_optimizer_samples(reports=reports, histories=histories, trading_dates=calendar, requested_end=end)
    baseline = ExecutionStrategy()
    metrics = summarize_outcomes(simulate_samples(samples, baseline, end))
    optimization = optimize_strategy(samples, baseline, end)
    return {
        "period_start": start, "period_end": end,
        "status": "no_recommendations" if not reports else "archived_replay",
        "report_dates": sorted(reports), "available_report_dates": sorted(available_dates),
        "recommendation_count": sum(len(frame) for frame in reports.values()),
        "sample_count": len(samples), "calendar_sessions": len(calendar),
        "latest_calendar_date": calendar[-1] if calendar else None,
        "baseline_parameters": asdict(baseline), "baseline_metrics": metrics,
        "optimization": optimization, "input_files": sorted(set(inputs)),
        "limitations": [
            "仅读取现存推荐和未复权日线；没有历史推荐的日期不补造推荐，也不算作零收益。",
            "名称联动仅使用当时报告已记录的信号；旧报告缺失时不事后补标。",
            "按次日开盘、T+1、封板保守不成交、费用和滑点回放；不是实盘成交记录。",
            "重复股票与同日推荐可能相关，Wilson 下界是独立试验假设下的参考，不是未来保证。",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, action="append", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = review_window(args.data_dir, args.start, args.end)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print(json.dumps({key: result[key] for key in ("status", "report_dates", "sample_count", "baseline_metrics")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
