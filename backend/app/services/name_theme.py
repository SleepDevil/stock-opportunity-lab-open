from __future__ import annotations

from collections import defaultdict
from typing import Any
import re

import pandas as pd
from pypinyin import lazy_pinyin


def detect_name_themes(
    spot: pd.DataFrame, trade_date: str, source_items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Discover close-of-day associations; these are hypotheses, not win probabilities."""
    if spot.empty or not {"代码", "名称"}.issubset(spot.columns):
        return []
    frame = spot.copy()
    frame["代码"] = frame["代码"].astype(str).str.zfill(6)
    frame = frame[frame["代码"].str.fullmatch(r"\d{6}")]
    frame = frame.drop_duplicates("代码")
    frame = frame[~frame["名称"].astype(str).str.contains(r"ST|退|^[NC]", regex=True)]
    if frame.empty:
        return []
    for key in ("涨跌幅", "成交额"):
        frame[key] = pd.to_numeric(frame.get(key, float("nan")), errors="coerce")
        frame[key] = frame[key].replace([float("inf"), -float("inf")], float("nan"))
    groups: dict[str, set[str]] = defaultdict(set)
    # shortcut: two-character names and zodiac syllables only; expand after dated out-of-sample evidence.
    evidence: dict[str, list[dict[str, Any]]] = {}
    rows = {str(row["代码"]): row for row in frame.to_dict("records")}
    for code, row in rows.items():
        name = re.sub(r"[^\u4e00-\u9fff]", "", str(row["名称"]))
        for i in range(len(name) - 1):
            groups[f"名称·{name[i:i + 2]}"].add(code)

    # A company mention alone is not evidence that its name is a market theme.
    for key, codes in groups.items():
        if len(codes) < 3:
            continue
        token = re.escape(key.split("·")[-1])
        pattern = rf'[“"‘]{token}[”"’]\s*(?:系|类|股|字样|概念|题材)'
        evidence[key] = [item for item in source_items or []
                         if re.search(pattern, f"{item.get('title', '')} {item.get('content', '')}")]

    # Limit to the selected civil year and next year so historical zodiac recaps do not become catalysts.
    for year in (int(trade_date[:4]), int(trade_date[:4]) + 1):
        animal = "鼠牛虎兔龙蛇马羊猴鸡狗猪"[(year - 4) % 12]
        sources = [item for item in source_items or [] if f"{animal}年" in
                   f"{item.get('title', '')} {item.get('content', '')}"]
        if not sources:
            continue
        syllable = lazy_pinyin(animal)[0]
        key = f"生肖谐音·{animal}年·{syllable}"
        evidence[key] = sources
        groups[key] = {code for code, row in rows.items() if syllable in lazy_pinyin(str(row["名称"]))}

    market_median = frame["涨跌幅"].median() if frame["涨跌幅"].notna().any() else float("nan")
    results: list[dict[str, Any]] = []
    for name, codes in groups.items():
        if len(codes) < 3:
            continue
        members = frame[frame["代码"].isin(codes)]
        prices = members.dropna(subset=["涨跌幅"])
        valid = members.dropna(subset=["涨跌幅", "成交额"])
        coverage = len(valid) / len(members)
        breadth = float((prices["涨跌幅"] > 0).sum()) / len(members) if not prices.empty else None
        median = prices["涨跌幅"].median() if not prices.empty else float("nan")
        excess = median - market_median
        leaders = valid[(valid["涨跌幅"] >= 3) & (valid["成交额"] >= 200_000_000)]
        confirmed = bool(coverage >= 0.9 and breadth is not None and breadth >= 0.7 and median >= 2
                         and excess >= 1.5 and len(leaders) >= 3)
        sources = evidence.get(name, [])
        if not confirmed and not sources:
            continue
        source_id = f"name-breadth-{trade_date}-{name}"
        detail = (f"全组 {len(members)} 只，上涨 {breadth * 100:.1f}%（有涨幅 {len(prices)} 只），"
                  f"中位涨幅 {median:.2f}%，较全市场中位数 {excess:+.2f} 个百分点，"
                  f"量价覆盖 {coverage * 100:.1f}%，活跃领涨 {len(leaders)} 只。"
                  if breadth is not None else f"名称池 {len(members)} 只；缺少同日行情，无法确认上涨占比和量价联动。")
        results.append({
            "id": source_id, "name": name, "aliases": [name.split("·")[-1]],
            "industry_chain": [], "catalyst": ("联动确认。" if confirmed else "观察线索，尚未确认联动。") + detail,
            "risk": "名称或谐音只是情绪线索；联动可能已被交易，须按次日可成交价格做样本外验证。",
            "confidence": 0.7 if confirmed else 0.3,
            "signal_status": "confirmed" if confirmed else "watch",
            "trade_date": trade_date, "member_count": len(members),
            "breadth_pct": round(breadth * 100, 2) if breadth is not None else None,
            "stocks": [{"code": str(row["代码"]), "name": str(row["名称"]),
                        "reason": "同名/同音关联；" + detail, "confidence": 0.7 if confirmed else 0.3}
                       for row in members.to_dict("records")],
            "source_ids": [*([source_id] if breadth is not None else []), *[item["id"] for item in sources]],
            "evidence": [*([{"source_id": source_id, "title": f"{name} 同日全组行情",
                          "snippet": detail, "source": "全市场快照", "url": "",
                          "published_at": trade_date}] if breadth is not None else []),
                         *[{"source_id": item["id"], "title": item["title"],
                            "snippet": str(item.get("content", ""))[:240],
                            "source": item.get("source", ""), "url": item.get("url", ""),
                            "published_at": item.get("published_at", "")} for item in sources[:5]]],
        })
    return sorted(results, key=lambda item: (-item["confidence"], -(item["breadth_pct"] or 0), item["name"]))


def annotate_name_themes(candidates: pd.DataFrame, themes: list[dict[str, Any]]) -> pd.DataFrame:
    result = candidates.copy()
    by_code: dict[str, list[str]] = defaultdict(list)
    for theme in themes:
        if theme["signal_status"] == "confirmed":
            for stock in theme["stocks"]:
                by_code[stock["code"]].append(theme["name"])
    result["名称题材"] = result["代码"].astype(str).map(lambda code: " / ".join(by_code.get(code.zfill(6), [])))
    result["名称联动确认"] = result["名称题材"].ne("")
    return result
