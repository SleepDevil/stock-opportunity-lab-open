from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.services.regulatory_rules import is_trigger_reachable, positive
from app.services.watchlist_commentary_card import escape_lark_markdown, format_pct, stock_analysis_url


RULE_LABELS = {"ordinary": "普通价格异动", "severe_10": "10日严重异动", "severe_30": "30日严重异动", "repeated": "多次同向异动", "turnover": "换手异动", "severe": "严重异动"}
SEVERE_RULES = {"severe_10", "severe_30", "repeated"}


def append_triggered_section(
    elements: list[dict[str, Any]],
    triggered: dict[str, dict[str, Any]],
    platform_url: str,
    *,
    is_intraday: bool = False,
) -> None:
    """Append a compact red-accented alert block for triggered severe movements."""
    elements.append({"tag": "markdown", "content": f"<font color='red'>**今日已触发严重异动 · {len(triggered)} 只**</font>"})
    price_label = "现价" if is_intraday else "收盘"
    calc_label = "盘中测算达线" if is_intraday else "收盘测算达线"
    rows = []
    for code, entry in sorted(triggered.items()):
        stock, disclosures, signals = entry["stock"], entry["disclosures"], entry["signals"]
        name = escape_lark_markdown(stock["name"])
        url = stock_analysis_url(platform_url, code)
        label = "已披露" if disclosures else calc_label
        primary_signal = sorted(signals, key=lambda s: s["rule"] in {"ordinary", "turnover"})[0] if signals else None
        rule_text = RULE_LABELS[primary_signal["rule"]] if primary_signal else (
            " / ".join(dict.fromkeys(RULE_LABELS[row["kind"]] for row in disclosures)) if disclosures else "严重异动"
        )
        header_line = f"**[{name}]({url})** <font color='grey'>{code}</font> · <font color='red'>**{rule_text} · {label}**</font>"
        detail_parts = []
        if primary_signal and primary_signal["rule"] == "repeated":
            detail_parts.append(f"<font color='red'>**10日同向{primary_signal['count']}次/{primary_signal['threshold']}次**</font>")
        if primary_signal and positive(primary_signal.get("trigger_price")) and positive(stock.get("price")):
            detail_parts.append(f"{price_label} <font color='red'>**{stock['price']:.2f} 元**</font>")
            detail_parts.append(f"触发 **{primary_signal['trigger_price']:.2f} 元**")
            if stock.get("pct_change") is not None:
                detail_parts.append(f"当日 {format_pct(stock.get('pct_change'))}")
            detail_parts.append(f"偏离 <font color='red'>**{primary_signal['deviation']:.4f}%**</font> / {primary_signal['threshold']:g}%")
        elif positive(stock.get("price")):
            pct_suffix = f"（{format_pct(stock.get('pct_change'))}）" if stock.get("pct_change") is not None else ""
            detail_parts.append(f"{price_label} <font color='red'>**{stock['price']:.2f} 元**</font>{pct_suffix}")
        if disclosures:
            detail_parts.append(f"[查看披露]({disclosures[0]['source_url']})")
        rows.append({"tag": "markdown", "content": header_line})
        if detail_parts:
            rows.append({"tag": "markdown", "content": f"<font color='grey'>{' · '.join(detail_parts)}</font>", "text_size": "notation"})
    elements.append({
        "tag": "column_set",
        "flex_mode": "none",
        "horizontal_spacing": "small",
        "columns": [{
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "padding": "8px 10px",
            "vertical_spacing": "2px",
            "background_style": "red-50",
            "elements": rows,
        }],
    })


def append_reachable_section(elements: list[dict[str, Any]], reachable: list[tuple[dict[str, Any], dict[str, Any]]], platform_url: str) -> None:
    """Append a compact list of same-day reachable severe warnings."""
    elements.append({"tag": "markdown", "content": f"<font color='orange'>**未触发 · 当日可触发严重异动 {len(reachable)} 只**</font>"})
    lines: list[str] = []
    for stock, signal in reachable:
        gap = abs(Decimal(str(signal["trigger_price"])) - Decimal(str(stock["price"])))
        name = escape_lark_markdown(stock["name"])
        url = stock_analysis_url(platform_url, stock["code"])
        headline = (
            f"• **[{name}]({url})** <font color='grey'>{stock['code']} · {RULE_LABELS[signal['rule']]}</font> · "
            f"现价 **{stock['price']:.2f} 元** → 触发 **{signal['trigger_price']:.2f} 元** · "
            f"<font color='orange'>**还差 {gap:.2f} 元**</font>"
        )
        meta_parts = []
        if signal.get("required_today_pct") is not None:
            meta_parts.append(f"当日 {format_pct(stock.get('pct_change'))} / 需 {format_pct(signal['required_today_pct'])}")
        if signal.get("space_today_pct") is not None:
            meta_parts.append(f"当日{'涨幅' if signal['direction'] == 'up' else '跌幅'}空间 **{abs(signal['space_today_pct']):.2f}%**")
        meta_parts.append(f"偏离 **{signal['deviation']:.4f}%** / {signal['threshold']:g}%")
        lines.append(f"{headline}\n<font color='grey'>{' · '.join(meta_parts)}</font>")
    elements.append({"tag": "markdown", "content": "\n".join(lines), "text_size": "notation"})


def build_regulatory_card(report: dict[str, Any], platform_url: str) -> dict[str, Any]:
    """Build the standalone Feishu Schema 2.0 closing regulatory alert card."""
    trade_date = str(report["trade_date"])
    date_label = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}"
    current = {row["code"]: row for row in report.get("items", [])
               if str(row.get("updated_at") or "")[:10].replace("-", "") == trade_date and positive(row.get("price"))}
    triggered: dict[str, dict[str, Any]] = {}
    for row in report.get("disclosures", []):
        if row.get("trade_date") == trade_date and row.get("asset_type") == "stock" and row.get("kind") == "severe":
            entry = triggered.setdefault(row["code"], {"stock": current.get(row["code"], row), "disclosures": [], "signals": []})
            if row.get("reason") not in {d.get("reason") for d in entry["disclosures"]}:
                entry["disclosures"].append(row)
    reachable = []
    for stock in current.values():
        if stock.get("data_status") not in {"complete", "partial"}:
            continue
        warnings = []
        for signal in stock.get("signals", []):
            if signal.get("rule") not in SEVERE_RULES:
                continue
            if signal.get("status") == "triggered":
                triggered.setdefault(stock["code"], {"stock": stock, "disclosures": [], "signals": []})["signals"].append(signal)
            elif signal.get("status") == "warning" and is_trigger_reachable(stock["price"], signal.get("trigger_price"), signal.get("limit_price"), signal.get("direction")):
                warnings.append(signal)
        if warnings:
            signal = min(warnings, key=lambda s: abs(s["trigger_price"] - stock["price"]))
            reachable.append((stock, signal))
    reachable.sort(key=lambda pair: (abs(pair[1]["trigger_price"] / pair[0]["price"] - 1), pair[0]["code"]))
    price_unverified = (report.get("candidate_count") or 0) > 0 and report.get("evaluated_count") == 0
    pending = not reachable and not triggered and (not report.get("disclosures_complete") or price_unverified)
    is_intraday = report.get("phase") == "intraday"
    generated_at = str(report.get("generated_at") or "")
    clock_label = generated_at[11:16] if len(generated_at) >= 16 and generated_at[10:11] in {"T", " "} else ""
    phase_label = f"{clock_label} 盘中" if is_intraday and clock_label else ("盘中" if is_intraday else "收盘")
    elements = []
    if report.get("data_status") == "unavailable":
        elements.append({"tag": "markdown", "content": "今日异动数据正在更新，请稍后查看详情。"})
    else:
        if triggered:
            append_triggered_section(elements, triggered, platform_url, is_intraday=is_intraday)
        if reachable:
            if triggered:
                elements.append({"tag": "hr"})
            append_reachable_section(elements, reachable, platform_url)
        if not reachable and not triggered:
            elements.append({"tag": "markdown", "content": "今日异动记录正在更新，请稍后查看详情。" if pending else "当前已核验记录中暂无已触发或当日可触发严重异动标的。"})
    footer_note = (
        "未触发预警：触发价在当日涨跌停范围内。按当前基准指数盘中测算，距收盘仍有交易时间，最终是否触发以收盘价及交易所披露为准。"
        if is_intraday
        else "未触发预警：触发价在当日涨跌停范围内。触发价按收盘基准指数测算，测算达线与公开披露分别标记。"
    )
    elements.append({"tag": "markdown", "text_size": "notation", "content": f"<font color='grey'>{footer_note}</font>"})
    elements.append({
        "tag": "button",
        "text": {"tag": "plain_text", "content": "查看异动详情"},
        "type": "danger" if triggered else "primary",
        "url": f"{platform_url.rstrip('/')}/alerts",
        "width": "fill",
    })
    header_tags = []
    if triggered:
        header_tags.append({"tag": "text_tag", "text": {"tag": "plain_text", "content": f"已触发 {len(triggered)} 只"}, "color": "red"})
    if reachable:
        header_tags.append({"tag": "text_tag", "text": {"tag": "plain_text", "content": f"可触发 {len(reachable)} 只"}, "color": "orange"})
    header: dict[str, Any] = {
        "title": {"tag": "plain_text", "content": "异动预警"},
        "subtitle": {"tag": "plain_text", "content": f"{date_label} {phase_label} · 严重异动与当日可触发预警"},
        "template": "red" if triggered else "orange",
    }
    if header_tags:
        header["text_tag_list"] = header_tags
    return {"schema": "2.0", "config": {"update_multi": True, "width_mode": "default", "enable_forward": True,
            "summary": {"content": f"{date_label} 异动预警 · 数据更新中" if pending else " · ".join([f"{date_label} 异动预警"] + ([f"已触发严重 {len(triggered)} 只"] if triggered else []) + ([f"当日可触发严重 {len(reachable)} 只"] if reachable else []))}},
            "header": header,
            "body": {"direction": "vertical", "padding": "10px 12px 12px 12px", "vertical_spacing": "small", "elements": elements}}
