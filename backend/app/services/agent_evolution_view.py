from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import threading
from typing import Any
import urllib.request

from app.config import AppConfig

SHANGHAI_TZ = timezone(timedelta(hours=8))
BENCHMARK_NAME = "上证指数"
BENCHMARK_CACHE_FILENAME = "benchmark_index_cache.json"
BENCHMARK_CACHE_TTL_SECONDS = 600.0
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
INTERNAL_URL_RE = re.compile(
    r"https?://[^\s)\]`\"'，。；：、（）]*\.(?:internal|corp|local|intranet|lan|cn-east-fn\.[^\s/.]+)[^\s)\]`\"'，。；：、（）]*",
    flags=re.IGNORECASE,
)
INTERNAL_DOMAIN_RE = re.compile(
    r"\b[A-Za-z0-9.-]+\.(?:internal|corp|local|intranet|lan|cn-east-fn\.[A-Za-z0-9.-]+)(?:/[^\s)\]`\"'，。；：、（）]*)?",
    flags=re.IGNORECASE,
)
INTERNAL_DOMAINS_ENV = "STOCK_LAB_INTERNAL_DOMAINS"
LOCAL_PATH_RE = re.compile(r"(?:file://)?/(?:Users|home)/[^\s)\]`\"'，。；：、（）]+")
LESSON_CASE_RE = re.compile(r"lesson:\s*([^)\n；]+)", flags=re.IGNORECASE)
RULE_HEAD_RE = re.compile(r"^(?:\d+\.\s+|- )\*\*([^*]+)\*\*[:：]?\s*(.*)$")
DATE_STOCK_RE = re.compile(r"(202\d-\d{2}-\d{2}(?:\s*->\s*\d{2}-\d{2})?)\s+([0-9A-Z]{5,6})\s*([\u4e00-\u9fa5A-Za-z0-9]+)?")
ENUM_SUFFIX_RE = re.compile(r"\s*\([A-Z0-9_]{4,}\)")
STRATEGY_KEY_STRIP_RE = re.compile(r"[\s·•・\-_/]+")
PLAN_PREFIX_RE = re.compile(r"^(?:达预期|不及预期|破位止损|破位证伪)[：:]\s*")
ISO_DATE_SEARCH_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
CLOCK_SEARCH_RE = re.compile(r"(\d{1,2}:\d{2}(?::\d{2})?)")
QMT_CLOCK_DIGITS_RE = re.compile(r"^\d{5,6}$")

BRIEF_SESSION_LABELS: dict[str, str] = {
    "morning": "09:25 早盘竞价",
    "tail_end": "14:40 尾盘决断",
    "postclose": "15:10 收盘复盘",
}


def _safe_read_json(path: Path) -> Any:
    """容错读取本地 JSON 文件，缺失或损坏时返回 None。"""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _safe_read_jsonl(path: Path, limit: int = 300) -> list[dict[str, Any]]:
    """容错读取本地 JSONL 文件的末尾记录，过滤空行与非法 JSON。"""
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    for line in lines[-limit:]:
        text = line.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                rows.append(obj)
        except Exception:
            continue
    return rows


def _configured_internal_domain_patterns() -> tuple[re.Pattern[str], re.Pattern[str]] | None:
    """根据环境变量 STOCK_LAB_INTERNAL_DOMAINS（逗号分隔域名后缀）动态构建脱敏正则。"""
    raw = os.getenv(INTERNAL_DOMAINS_ENV, "").strip()
    domains = [re.escape(item.strip().lstrip(".")) for item in raw.split(",") if item.strip().lstrip(".")]
    if not domains:
        return None
    joined = "|".join(domains)
    url_re = re.compile(
        rf"https?://[^\s)\]`\"'，。；：、（）]*(?:\.(?:{joined})|(?:{joined}))[^\s)\]`\"'，。；：、（）]*",
        flags=re.IGNORECASE,
    )
    domain_re = re.compile(
        rf"\b(?:[A-Za-z0-9.-]+\.)?(?:{joined})(?:/[^\s)\]`\"'，。；：、（）]*)?",
        flags=re.IGNORECASE,
    )
    return url_re, domain_re


def _sanitize_text(raw: Any) -> str:
    """对文本中的内部域名、本机绝对路径与邮箱地址进行脱敏处理，避免聚合接口泄露敏感信息。"""
    text = str(raw or "")
    text = INTERNAL_URL_RE.sub("[内部域名已脱敏]", text)
    text = INTERNAL_DOMAIN_RE.sub("[内部域名已脱敏]", text)
    custom_patterns = _configured_internal_domain_patterns()
    if custom_patterns is not None:
        custom_url_re, custom_domain_re = custom_patterns
        text = custom_url_re.sub("[内部域名已脱敏]", text)
        text = custom_domain_re.sub("[内部域名已脱敏]", text)
    text = LOCAL_PATH_RE.sub("[本地路径已脱敏]", text)
    return EMAIL_RE.sub("[已脱敏]", text)


def _sanitize_value(raw: Any) -> Any:
    """递归对字典、列表与字符串中的敏感信息进行脱敏，保留数字与布尔等原始类型。"""
    if isinstance(raw, str):
        return _sanitize_text(raw)
    if isinstance(raw, list):
        return [_sanitize_value(item) for item in raw]
    if isinstance(raw, dict):
        return {k: _sanitize_value(v) for k, v in raw.items()}
    return raw


def _normalize_stock_code(raw: Any) -> str:
    """规范化股票代码为 6 位数字串；空值或占位符 000000 统一返回空字符串。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    code = text.zfill(6) if text.isdigit() else text
    return "" if code == "000000" else code


def _clean_lesson_label(raw: str) -> str:
    """清理实战案例标签中的反引号、多余引号与外围括号，便于前端直接展示为胶囊。"""
    text = _sanitize_text(raw).strip()
    text = text.replace("`", "")
    text = text.strip(" \"'()（）[]【】")
    return re.sub(r"\s+", " ", text).strip()


def _normalize_strategy_display(name: Any) -> str:
    """剥离战法名末尾的内部英文枚举后缀（如 (THEME_WAVE_CORE_IGNITION)）。"""
    cleaned = ENUM_SUFFIX_RE.sub("", _sanitize_text(name)).strip()
    return cleaned or _sanitize_text(name).strip()


def _merge_strategy_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并因中点符号或空格差异而分裂的同名战法，按样本数加权计算达标率与均收益。"""
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        display = _normalize_strategy_display(row.get("strategy"))
        if not display:
            continue
        key = STRATEGY_KEY_STRIP_RE.sub("", display).lower()
        n = max(1, int(row.get("n") or 1))
        met_rate = float(row.get("met_rate_pct") or 0.0)
        avg_ret = float(row.get("avg_ret_pct") or 0.0)
        top_reason = _sanitize_text(row.get("top_reason") or "").strip()

        existing = buckets.get(key)
        if existing is None:
            buckets[key] = {
                "strategy": display,
                "n": n,
                "met_weighted": met_rate * n,
                "ret_weighted": avg_ret * n,
                "top_reason": top_reason,
            }
        else:
            # 优先保留带分隔中点「·」的更清晰展示名称
            if "·" in display and "·" not in existing["strategy"]:
                existing["strategy"] = display
            existing["n"] += n
            existing["met_weighted"] += met_rate * n
            existing["ret_weighted"] += avg_ret * n
            if not existing["top_reason"] and top_reason:
                existing["top_reason"] = top_reason

    merged: list[dict[str, Any]] = []
    for item in buckets.values():
        total_n = item["n"]
        entry: dict[str, Any] = {
            "strategy": item["strategy"],
            "met_rate_pct": round(item["met_weighted"] / total_n, 1),
            "avg_ret_pct": round(item["ret_weighted"] / total_n, 2),
            "n": total_n,
        }
        if item["top_reason"]:
            entry["top_reason"] = item["top_reason"]
        merged.append(entry)

    merged.sort(key=lambda x: (-x["met_rate_pct"], -x["n"], -x["avg_ret_pct"]))
    return merged


def _strip_plan_prefix(raw: Any) -> str:
    """剥离预设剧本中已自带的重复前缀（如「达预期：」「破位证伪：」）。"""
    text = _sanitize_text(raw).strip()
    while PLAN_PREFIX_RE.match(text):
        text = PLAN_PREFIX_RE.sub("", text, count=1).strip()
    return text


def _to_float(val: Any) -> float | None:
    """安全将值转换为 float，空值或异常时返回 None。"""
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return num if num == num else None
    except Exception:
        return None


def _normalize_iso_date(raw: Any) -> str:
    """将 YYYYMMDD 或 YYYY-MM-DD 规范化为 YYYY-MM-DD 字符串。"""
    text = str(raw or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _pick_prediction_return(item: dict[str, Any]) -> float | None:
    """按优先级提取单笔推荐的后验收益率（优先 T+1，其次 T+0 / actual）。"""
    for key in (
        "t1_return_pct",
        "t1_close_return_pct",
        "t1_pct",
        "actual_ret_pct",
        "t0_return_pct",
        "t0_close_return_pct",
        "t1_max_return_pct",
        "t1_high_pct",
    ):
        val = _to_float(item.get(key))
        if val is not None:
            return round(val, 2)
    return None


def parse_skill_knowledge(skill_path: Path) -> dict[str, Any]:
    """解析本地 SKILL.md 交易纪律为结构化知识章节、核心规则与实战起源案例。"""
    if not skill_path.exists():
        return {
            "source_available": False,
            "total_sections": 0,
            "total_rules": 0,
            "total_case_studies": 0,
            "sections": [],
        }

    try:
        content = skill_path.read_text(encoding="utf-8")
    except Exception:
        return {
            "source_available": False,
            "total_sections": 0,
            "total_rules": 0,
            "total_case_studies": 0,
            "sections": [],
        }

    # 剥离 YAML frontmatter
    if content.startswith("---"):
        end_idx = content.find("\n---", 3)
        if end_idx != -1:
            content = content[end_idx + 4:]

    sections: list[dict[str, Any]] = []
    current_section: dict[str, Any] | None = None
    rule_seq = 0
    all_lessons: set[str] = set()

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("## "):
            title = _sanitize_text(line[3:].strip())
            current_section = {
                "id": f"sec-{len(sections) + 1}",
                "title": title,
                "rules": [],
            }
            sections.append(current_section)
            continue

        if current_section is None:
            continue

        # 顶层编号规则或粗体条款
        match = RULE_HEAD_RE.match(line)
        if match and (raw_line.startswith(("1", "2", "3", "4", "5", "6", "7", "8", "9")) or raw_line.startswith("- **")):
            rule_seq += 1
            rule_title = _sanitize_text(match.group(1).strip())
            rule_body = _sanitize_text(match.group(2).strip())
            lessons: list[str] = []
            for m in LESSON_CASE_RE.finditer(line):
                cleaned_lesson = _clean_lesson_label(m.group(1))
                if cleaned_lesson and cleaned_lesson not in lessons:
                    lessons.append(cleaned_lesson)
            if not lessons:
                for dm in DATE_STOCK_RE.finditer(line):
                    label = _clean_lesson_label(f"{dm.group(1)} {dm.group(2)} {dm.group(3) or ''}")
                    if label and label not in lessons:
                        lessons.append(label)
            for lsn in lessons:
                all_lessons.add(lsn)
            current_section["rules"].append({
                "id": f"rule-{rule_seq}",
                "section_id": current_section["id"],
                "section_title": current_section["title"],
                "title": rule_title,
                "summary": rule_body,
                "details": [],
                "lessons": lessons[:8],
            })
        elif current_section["rules"] and (raw_line.startswith("  ") or raw_line.startswith("\t") or line.startswith(("- ", "* "))):
            target_rule = current_section["rules"][-1]
            cleaned_detail = _sanitize_text(re.sub(r"^[-*]\s+", "", line))
            for m in LESSON_CASE_RE.finditer(line):
                lsn = _clean_lesson_label(m.group(1))
                if lsn and lsn not in target_rule["lessons"] and len(target_rule["lessons"]) < 8:
                    target_rule["lessons"].append(lsn)
                    all_lessons.add(lsn)
            if not target_rule["summary"]:
                target_rule["summary"] = cleaned_detail
            elif cleaned_detail != target_rule["summary"] and cleaned_detail not in target_rule["details"]:
                if len(target_rule["details"]) < 20:
                    target_rule["details"].append(cleaned_detail)

    non_empty_sections = [s for s in sections if s["rules"]]
    total_rules = sum(len(s["rules"]) for s in non_empty_sections)
    return {
        "source_available": True,
        "total_sections": len(non_empty_sections),
        "total_rules": total_rules,
        "total_case_studies": len(all_lessons),
        "sections": non_empty_sections,
    }


def build_daily_evolution_curve(predictions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按交易日聚合已成交且完成结算的买入推荐胜率、均收益及累计胜率演进曲线。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in predictions:
        if not isinstance(item, dict):
            continue
        status = str(item.get("outcome_status") or "").upper()
        if status in ("", "PENDING", "OPEN", "UNFILLED", "UNTRIGGERED"):
            continue
        if item.get("entry_filled") is False:
            continue
        day = _normalize_iso_date(item.get("date"))
        if not day:
            continue
        grouped.setdefault(day, []).append(item)

    curve: list[dict[str, Any]] = []
    cum_total = 0
    cum_met = 0
    for day in sorted(grouped.keys()):
        rows = grouped[day]
        total = len(rows)
        met = sum(1 for r in rows if str(r.get("outcome_status") or "").upper() in ("MET_EXPECTATION", "T0_ON_TRACK"))
        missed = sum(1 for r in rows if str(r.get("outcome_status") or "").upper() in ("MISSED_EXPECTATION", "STOPPED_OUT"))
        neutral = max(0, total - met - missed)
        rets = [r_val for r in rows if (r_val := _pick_prediction_return(r)) is not None]
        avg_ret = round(sum(rets) / len(rets), 2) if rets else None
        cum_total += total
        cum_met += met
        curve.append({
            "date": day,
            "total_count": total,
            "met_count": met,
            "missed_count": missed,
            "neutral_count": neutral,
            "win_rate_pct": round((met / total) * 100.0, 1) if total > 0 else 0.0,
            "avg_ret_pct": avg_ret,
            "cumulative_total": cum_total,
            "cumulative_win_rate_pct": round((cum_met / cum_total) * 100.0, 1) if cum_total > 0 else 0.0,
        })
    return curve


def _index_radar_event_snapshots(radar_events_dir: Path, max_files: int = 80) -> dict[tuple[str, str], dict[str, Any]]:
    """索引最近盘中异动快照文件中各 (交易日, 股票代码) 对应的现场行情、板块共振与公告排雷数据。"""
    index: dict[tuple[str, str], dict[str, Any]] = {}
    if not radar_events_dir.exists():
        return index
    files = sorted(radar_events_dir.glob("trigger_*.json"), key=lambda p: p.name)[-max_files:]
    for fp in files:
        payload = _safe_read_json(fp)
        if not isinstance(payload, dict):
            continue
        trade_date = _normalize_iso_date(payload.get("trade_date") or payload.get("generated_at"))
        for trig in payload.get("triggers") or []:
            if not isinstance(trig, dict):
                continue
            code = str(trig.get("code") or "").strip().zfill(6)
            if not trade_date or not code or code == "000000":
                continue
            sec_res = trig.get("sector_resonance") if isinstance(trig.get("sector_resonance"), dict) else None
            res10 = trig.get("resonance_10d") if isinstance(trig.get("resonance_10d"), dict) else None
            notices_raw = trig.get("recent_notices_7d") or []
            notices = [
                _sanitize_text(n.get("title") if isinstance(n, dict) else n)[:64]
                for n in notices_raw[:3]
                if n
            ]
            top_theme = None
            if sec_res:
                tt = sec_res.get("top_theme")
                if isinstance(tt, dict):
                    top_theme = tt.get("board_name")
                elif isinstance(sec_res.get("top_themes"), list) and sec_res["top_themes"]:
                    top_theme = (sec_res["top_themes"][0] or {}).get("board_name")
            index[(trade_date, code)] = {
                "captured_at": str(payload.get("generated_at") or ""),
                "trigger_label": str(trig.get("trigger_label") or trig.get("trigger_type") or ""),
                "price": _to_float(trig.get("price")),
                "pct_change": _to_float(trig.get("pct_change")),
                "amount_yi": _to_float(trig.get("amount_yi")),
                "vwap": _to_float(trig.get("vwap")),
                "est_vol_ratio_5d": _to_float(trig.get("est_vol_ratio_5d")),
                "sector_regime_label": str(sec_res.get("sector_regime_label") or "") if sec_res else "",
                "top_theme": str(top_theme or "") if top_theme else "",
                "peers_verdict": str(res10.get("sector_divergence_verdict") or "") if res10 else "",
                "peers_avg_pct": _to_float(res10.get("peers_avg_pct")) if res10 else None,
                "peers_limit_up_count": int(res10.get("peers_limit_up_count") or 0) if res10 else 0,
                "notices": notices,
                "bid1_seal_yi": _to_float(trig.get("bid1_seal_yi")),
                "quote_source": str(trig.get("quote_source") or ""),
            }
    return index


def _index_alert_traces(alert_history: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """从推送流水中按 (日期, 股票代码) 索引最新一次发送标题、时间与 AGY 会话 ID（剔除接收人邮箱）。"""
    traces: dict[tuple[str, str], dict[str, Any]] = {}
    for row in alert_history:
        if not isinstance(row, dict):
            continue
        sent_at = str(row.get("sent_at") or "")
        day = _normalize_iso_date(sent_at)
        codes = row.get("codes") or []
        title = _sanitize_text(row.get("title") or "")
        conv_id = row.get("conversation_id")
        trace_obj = {
            "sent_at": sent_at,
            "title": title,
            "level": str(row.get("level") or ""),
            "conversation_id": str(conv_id) if conv_id else None,
        }
        for c in codes:
            norm_code = str(c).strip().zfill(6)
            if day and norm_code:
                traces[(day, norm_code)] = trace_obj
    return traces


def build_decision_timeline(
    predictions: list[dict[str, Any]],
    sell_advices: list[dict[str, Any]],
    veto_records: list[dict[str, Any]],
    alert_history: list[dict[str, Any]],
    radar_events_dir: Path,
) -> list[dict[str, Any]]:
    """将买入推荐、卖出复盘与风控否决统一归整为带 5 步思考解剖字段的决策时间线。"""
    snapshots = _index_radar_event_snapshots(radar_events_dir)
    traces = _index_alert_traces(alert_history)
    items: list[dict[str, Any]] = []

    for p in predictions:
        if not isinstance(p, dict):
            continue
        day = _normalize_iso_date(p.get("date"))
        code = str(p.get("code") or "").strip().zfill(6)
        snap = snapshots.get((day, code))
        trace = traces.get((day, code))
        items.append({
            "id": str(p.get("id") or f"buy:{day}:{code}"),
            "decision_type": "BUY",
            "date": day,
            "session": str(p.get("session") or ""),
            "code": code,
            "name": str(p.get("name") or code),
            "strategy_label": _normalize_strategy_display(p.get("strategy_label") or p.get("action_type") or ""),
            "trigger_basis": _sanitize_text(p.get("entry_trigger_desc") or p.get("expected_t0_desc") or ""),
            "entry_price": _to_float(p.get("entry_ref_price")),
            "stop_loss_price": _to_float(p.get("stop_loss_price")),
            "plan_if_met": _strip_plan_prefix(p.get("plan_if_met") or ""),
            "plan_if_miss": _strip_plan_prefix(p.get("plan_if_miss") or ""),
            "plan_if_stop": _strip_plan_prefix(p.get("plan_if_stop") or ""),
            "outcome_status": str(p.get("outcome_status") or "PENDING"),
            "outcome_label": _sanitize_text(p.get("outcome_label") or "待验证"),
            "actual_ret_pct": _pick_prediction_return(p),
            "failure_reason": _sanitize_text(p.get("failure_reason") or ""),
            "market_snapshot": snap,
            "sector_context": None,
            "trace": trace,
        })

    for s in sell_advices:
        if not isinstance(s, dict):
            continue
        day = _normalize_iso_date(s.get("sell_date") or s.get("date"))
        code = str(s.get("code") or "").strip().zfill(6)
        snap = snapshots.get((day, code))
        trace = traces.get((day, code))
        sec_ctx = s.get("sector_context") if isinstance(s.get("sector_context"), dict) else None
        items.append({
            "id": str(s.get("id") or f"sell:{day}:{code}"),
            "decision_type": "SELL",
            "date": day,
            "session": str(s.get("session") or ""),
            "code": code,
            "name": str(s.get("name") or code),
            "strategy_label": "卖出/减仓择时",
            "trigger_basis": _sanitize_text(s.get("reason") or ""),
            "entry_price": _to_float(s.get("sell_price")),
            "stop_loss_price": None,
            "plan_if_met": "卖后下跌回撤，验证成功逃顶/避险",
            "plan_if_miss": "卖后 5 日大幅拉升，记为卖飞复盘改进",
            "plan_if_stop": "结合同题材 20cm 先锋强弱与地量铁底复核",
            "outcome_status": str(s.get("outcome_status") or "PENDING"),
            "outcome_label": _sanitize_text(s.get("outcome_label") or "待验证"),
            "actual_ret_pct": _to_float(s.get("max_up_5d_pct")),
            "failure_reason": _sanitize_text((sec_ctx or {}).get("key_lesson") or ""),
            "market_snapshot": snap,
            "sector_context": _sanitize_value(sec_ctx) if sec_ctx is not None else None,
            "trace": trace,
        })

    for v in veto_records:
        if not isinstance(v, dict):
            continue
        day = _normalize_iso_date(v.get("veto_date") or v.get("date"))
        code = str(v.get("code") or "").strip().zfill(6)
        snap = snapshots.get((day, code))
        items.append({
            "id": str(v.get("id") or f"veto:{day}:{code}"),
            "decision_type": "VETO",
            "date": day,
            "session": str(v.get("session") or "风控否决"),
            "code": code,
            "name": str(v.get("name") or code),
            "strategy_label": "独立风控官否决",
            "trigger_basis": _sanitize_text(v.get("reason") or v.get("veto_reason") or ""),
            "entry_price": _to_float(v.get("ref_price")),
            "stop_loss_price": None,
            "plan_if_met": "否决后下跌，验证成功避雷",
            "plan_if_miss": "否决后大涨，记为疑似误杀复盘",
            "plan_if_stop": "遵守规则不主观放宽红线",
            "outcome_status": str(v.get("outcome_status") or "PENDING"),
            "outcome_label": _sanitize_text(v.get("outcome_label") or "待验证"),
            "actual_ret_pct": _to_float(
                v.get("t1_return_pct") if v.get("t1_return_pct") is not None else v.get("max_up_5d_pct")
            ),
            "failure_reason": _sanitize_text(v.get("review_note") or ""),
            "market_snapshot": snap,
            "sector_context": None,
            "trace": None,
        })

    items.sort(key=lambda x: (x["date"], x["session"], x["id"]), reverse=True)
    return items[:180]


def load_archived_briefs(portfolio_dir: Path) -> list[dict[str, Any]]:
    """扫描 data/portfolio/archive/YYYY-MM-DD/ 下的早/尾/收盘 Markdown 归档报告。"""
    archive_root = portfolio_dir / "archive"
    if not archive_root.exists():
        return []
    days: list[dict[str, Any]] = []
    for day_dir in sorted(archive_root.iterdir(), key=lambda p: p.name, reverse=True):
        if not day_dir.is_dir():
            continue
        entries: list[dict[str, Any]] = []
        for slot in ("morning", "tail_end", "postclose"):
            fp = day_dir / f"{slot}.md"
            if not fp.exists():
                continue
            try:
                content = _sanitize_text(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            entries.append({
                "slot": slot,
                "label": BRIEF_SESSION_LABELS.get(slot, slot),
                "content": content,
                "char_count": len(content),
            })
        if entries:
            days.append({
                "date": day_dir.name,
                "entries": entries,
            })
    return days[:30]


def _find_live_portfolio_file(portfolio_dir: Path) -> Path | None:
    """定位实盘持仓账本文件，按文件名排序选取首个非临时 JSON 文件。"""
    if not portfolio_dir.exists():
        return None
    candidates = [
        path for path in sorted(portfolio_dir.glob("live_portfolio_*.json")) if ".tmp" not in path.name
    ]
    return candidates[0] if candidates else None


def _find_daily_snapshots_file(portfolio_dir: Path, live_path: Path | None) -> Path | None:
    """按实盘账本 owner 后缀定位对应的每日持仓快照归档文件，缺失时回退首个匹配文件。"""
    if not portfolio_dir.exists():
        return None
    if (
        live_path is not None
        and live_path.name.startswith("live_portfolio_")
        and live_path.name.endswith(".json")
    ):
        owner_suffix = live_path.name[len("live_portfolio_") : -len(".json")]
        if owner_suffix:
            candidate = portfolio_dir / f"portfolio_daily_snapshots_{owner_suffix}.json"
            if candidate.exists():
                return candidate
    candidates = sorted(portfolio_dir.glob("portfolio_daily_snapshots_*.json"))
    return candidates[0] if candidates else None


def _extract_valid_date(raw: Any) -> str:
    """从任意字符串中提取并校验合法的 YYYY-MM-DD 日期，失败时返回空字符串。"""
    text = str(raw or "").strip()
    match = ISO_DATE_SEARCH_RE.search(text)
    if not match:
        return ""
    candidate = match.group(1)
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return candidate
    except ValueError:
        return ""


def _normalize_qmt_clock_str(raw: str) -> str | None:
    """将 5~6 位纯数字 QMT 成交时钟（如 93811、93628）规范化为 HH:MM:SS。"""
    text = (raw or "").strip()
    if not QMT_CLOCK_DIGITS_RE.match(text):
        return None
    padded = text.zfill(6)
    hour, minute, second = int(padded[0:2]), int(padded[2:4]), int(padded[4:6])
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return f"{hour:02d}:{minute:02d}:{second:02d}"


def _format_trade_time(trade: dict[str, Any]) -> tuple[str, str, str]:
    """解析实盘成交时间并返回 (trade_date, trade_clock, trade_time_display)，无日期记录诚实留空日期。"""
    explicit_date = _extract_valid_date(trade.get("trade_date"))
    raw_time = str(trade.get("trade_time") or "").strip()
    trade_date = explicit_date
    trade_clock = ""

    date_in_time = _extract_valid_date(raw_time)
    if date_in_time:
        if not trade_date:
            trade_date = date_in_time
        after_date = raw_time[raw_time.find(date_in_time) + len(date_in_time) :]
        m_clock = CLOCK_SEARCH_RE.search(after_date)
        if m_clock:
            parts = m_clock.group(1).split(":")
            parts[0] = parts[0].zfill(2)
            trade_clock = ":".join(parts)
    else:
        qmt_clock = _normalize_qmt_clock_str(raw_time)
        if qmt_clock is not None:
            trade_clock = qmt_clock
            if not trade_date:
                trade_date = (
                    _extract_valid_date(trade.get("applied_at"))
                    or _extract_valid_date(trade.get("first_seen_at"))
                )
        else:
            if not trade_date:
                trade_date = (
                    _extract_valid_date(trade.get("applied_at"))
                    or _extract_valid_date(trade.get("first_seen_at"))
                )
            m_clock = CLOCK_SEARCH_RE.search(raw_time)
            if m_clock:
                parts = m_clock.group(1).split(":")
                parts[0] = parts[0].zfill(2)
                trade_clock = ":".join(parts)

    if trade_date and trade_clock:
        display = f"{trade_date} {trade_clock}"
    elif trade_date:
        display = trade_date
    else:
        display = trade_clock
    return trade_date, trade_clock, display


def _enrich_positions(raw_positions: list[dict[str, Any]], total_assets: float | None) -> list[dict[str, Any]]:
    """补齐单只持仓市值、权重与浮盈亏指标，脱敏名称并按市值降序排列。"""
    enriched: list[dict[str, Any]] = []
    for raw in raw_positions:
        if not isinstance(raw, dict):
            continue
        shares_val = _to_float(raw.get("shares"))
        shares = int(shares_val) if shares_val is not None else 0
        if shares <= 0:
            continue
        code = _normalize_stock_code(raw.get("code"))
        name = _sanitize_text(raw.get("name") or code).strip()
        avail_val = _to_float(raw.get("available_shares"))
        available_shares = max(0, int(avail_val)) if avail_val is not None else 0
        cost_raw = _to_float(raw.get("cost_price"))
        last_raw = _to_float(raw.get("last_price"))
        # 盘前或停牌快照可能给出 0 元现价，视为无有效现价避免算出虚假 -100% 浮亏。
        if last_raw is not None and last_raw <= 0:
            last_raw = None
        cost_price = round(cost_raw, 3) if cost_raw is not None else None
        last_price = round(last_raw, 3) if last_raw is not None else None

        mv_raw = _to_float(raw.get("market_value"))
        if mv_raw is None:
            ref_price = last_raw if last_raw is not None else cost_raw
            mv_raw = shares * ref_price if ref_price is not None else None
        market_value = round(mv_raw, 2) if mv_raw is not None else None

        weight_pct = (
            round((market_value / total_assets) * 100.0, 2)
            if market_value is not None and total_assets is not None and total_assets > 0
            else None
        )
        unrealized_pnl = (
            round((last_raw - cost_raw) * shares, 2)
            if last_raw is not None and cost_raw is not None
            else None
        )
        unrealized_pnl_pct = (
            round(((last_raw / cost_raw) - 1.0) * 100.0, 2)
            if last_raw is not None and cost_raw is not None and cost_raw > 0
            else None
        )

        enriched.append({
            "code": code,
            "name": name,
            "shares": shares,
            "available_shares": available_shares,
            "cost_price": cost_price,
            "last_price": last_price,
            "market_value": market_value,
            "weight_pct": weight_pct,
            "unrealized_pnl": unrealized_pnl,
            "unrealized_pnl_pct": unrealized_pnl_pct,
        })

    enriched.sort(key=lambda p: (p["market_value"] is not None, p["market_value"] or 0.0), reverse=True)
    return enriched


def _sanitize_pending_orders(raw_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤挂单中的敏感或原始报文冗余字段，仅保留前端展示所需的安全字段。"""
    cleaned: list[dict[str, Any]] = []
    for raw in raw_orders:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("code") or "").strip().zfill(6)
        side = _sanitize_text(raw.get("side") or "").strip().lower()
        shares_val = _to_float(raw.get("shares"))
        cleaned.append({
            "code": code,
            "name": _sanitize_text(raw.get("name") or code).strip(),
            "side": side,
            "price": _to_float(raw.get("price")),
            "shares": int(shares_val) if shares_val is not None else 0,
            "status": _sanitize_text(raw.get("status") or "").strip(),
            "order_time": _sanitize_text(raw.get("order_time") or "").strip(),
        })
    return cleaned


def _lookup_latest_close_on_or_before(closes: dict[str, float], target_date: str) -> float | None:
    """在指数收盘价映射中查找目标日期当日或之前最近一个有效收盘价。"""
    if not closes or not target_date:
        return None
    candidates = [d for d in closes.keys() if d <= target_date]
    if not candidates:
        return None
    latest_day = max(candidates)
    val = _to_float(closes.get(latest_day))
    return val if (val is not None and val > 0) else None


def _load_shanghai_index_closes(portfolio_dir: Path, start_date: str, end_date: str) -> dict[str, float]:
    """读取并按需轻量更新上证指数日收盘价缓存（失败静默回退旧缓存或空字典，不阻塞接口）。"""
    cache_path = portfolio_dir / BENCHMARK_CACHE_FILENAME
    cached_closes: dict[str, float] = {}
    cache_age_sec: float | None = None

    raw_cache = _safe_read_json(cache_path)
    if isinstance(raw_cache, dict):
        raw_map = raw_cache.get("closes")
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                day = _extract_valid_date(k)
                price = _to_float(v)
                if day and price is not None and price > 0:
                    cached_closes[day] = round(price, 4)
        updated_str = str(raw_cache.get("updated_at") or "").strip()
        if updated_str:
            try:
                norm_ts = updated_str[:-1] + "+00:00" if updated_str.endswith("Z") else updated_str
                dt = datetime.fromisoformat(norm_ts)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=SHANGHAI_TZ)
                cache_age_sec = (datetime.now(SHANGHAI_TZ) - dt.astimezone(SHANGHAI_TZ)).total_seconds()
            except ValueError:
                cache_age_sec = None

    covers_end = bool(end_date and end_date in cached_closes)
    fresh_near_start = (
        cache_age_sec is not None
        and 0 <= cache_age_sec <= BENCHMARK_CACHE_TTL_SECONDS
        and bool(cached_closes)
        and (not start_date or _lookup_latest_close_on_or_before(cached_closes, start_date) is not None)
    )
    if covers_end or fresh_near_start:
        return cached_closes

    closes = dict(cached_closes)
    fetched_any = False
    try:
        req = urllib.request.Request(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh000001,day,,,120,qfq",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        sh_data = ((payload or {}).get("data") or {}).get("sh000001") or {}
        day_rows = sh_data.get("day") or sh_data.get("qfqday") or []
        for row in day_rows:
            if not isinstance(row, list) or len(row) < 3:
                continue
            day = _extract_valid_date(row[0])
            close_px = _to_float(row[2])
            if day and close_px is not None and close_px > 0:
                closes[day] = round(close_px, 4)
                fetched_any = True
    except Exception:
        pass

    if end_date and end_date not in closes:
        try:
            req_rt = urllib.request.Request(
                "https://qt.gtimg.cn/q=sh000001",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req_rt, timeout=2.0) as resp:
                raw_text = resp.read().decode("gb18030", errors="ignore")
            m_val = re.search(r'"([^"]+)"', raw_text)
            if m_val:
                parts = m_val.group(1).split("~")
                if len(parts) > 30:
                    rt_price = _to_float(parts[3])
                    rt_day_raw = parts[30][:8]
                    if rt_price is not None and rt_price > 0 and len(rt_day_raw) == 8 and rt_day_raw.isdigit():
                        rt_day = f"{rt_day_raw[:4]}-{rt_day_raw[4:6]}-{rt_day_raw[6:8]}"
                        closes[rt_day] = round(rt_price, 4)
                        fetched_any = True
        except Exception:
            pass

    if fetched_any:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            ordered_closes = {k: closes[k] for k in sorted(closes.keys())}
            payload_out = {
                "updated_at": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
                "closes": ordered_closes,
            }
            tmp_path = cache_path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
            tmp_path.write_text(json.dumps(payload_out, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, cache_path)
            return ordered_closes
        except OSError:
            return closes
    return closes


def _estimate_single_day_pnl_from_qmt_quotes(
    portfolio_dir: Path,
    positions: list[dict[str, Any]],
    total_assets: float | None,
) -> tuple[float | None, float | None]:
    """仅存在单日快照时，尝试使用 QMT 行情快照中的昨收价估算持仓当日盈亏与涨跌幅。"""
    if not positions:
        return 0.0, 0.0
    raw_quotes = _safe_read_json(portfolio_dir / "qmt_live_quotes.json")
    quotes_map = raw_quotes.get("quotes") if isinstance(raw_quotes, dict) else None
    if not isinstance(quotes_map, dict):
        return None, None
    total_pnl = 0.0
    for pos in positions:
        code = pos.get("code")
        shares = int(pos.get("shares") or 0)
        last_price = _to_float(pos.get("last_price"))
        if not code or shares <= 0 or last_price is None or last_price <= 0:
            return None, None
        q_item = quotes_map.get(code)
        if not isinstance(q_item, dict):
            return None, None
        prev_close = _to_float(q_item.get("previous_close"))
        if prev_close is None:
            prev_close = _to_float(q_item.get("lastClose"))
        if prev_close is None or prev_close <= 0:
            return None, None
        total_pnl += (last_price - prev_close) * shares
    daily_pnl = round(total_pnl, 2)
    daily_pnl_pct: float | None = None
    if total_assets is not None and (total_assets - daily_pnl) > 0:
        daily_pnl_pct = round((daily_pnl / (total_assets - daily_pnl)) * 100.0, 2)
    return daily_pnl, daily_pnl_pct


def _build_portfolio_overview(portfolio_dir: Path, decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合脱敏后的实盘持仓快照、未成交挂单、带 AI 决策关联的成交记录与每日持仓快照曲线。"""
    empty_result: dict[str, Any] = {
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
        "benchmark_name": BENCHMARK_NAME,
        "positions": [],
        "pending_orders": [],
        "trades": [],
        "daily_snapshots": [],
    }
    live_path = _find_live_portfolio_file(portfolio_dir)
    if live_path is None:
        return empty_result
    raw_live = _safe_read_json(live_path)
    if not isinstance(raw_live, dict):
        return empty_result

    updated_at = _sanitize_text(raw_live.get("updated_at") or "").strip()
    broker = _sanitize_text(raw_live.get("broker") or "").strip()
    last_sync_source = _sanitize_text(raw_live.get("last_sync_source") or "").strip()
    total_assets = _to_float(raw_live.get("total_assets"))
    available_cash = _to_float(raw_live.get("available_cash"))
    market_value = _to_float(raw_live.get("market_value"))
    position_ratio_pct = _to_float(raw_live.get("position_ratio_pct"))

    positions = _enrich_positions(list(raw_live.get("positions") or []), total_assets)
    if market_value is None and positions:
        mv_items = [p["market_value"] for p in positions if p["market_value"] is not None]
        if mv_items:
            market_value = round(sum(mv_items), 2)
    if position_ratio_pct is None and market_value is not None and total_assets is not None and total_assets > 0:
        position_ratio_pct = round((market_value / total_assets) * 100.0, 2)

    pnl_items = [p["unrealized_pnl"] for p in positions if p["unrealized_pnl"] is not None]
    total_unrealized_pnl = round(sum(pnl_items), 2) if pnl_items else None
    cost_basis = sum(
        p["cost_price"] * p["shares"]
        for p in positions
        if p["cost_price"] is not None and p["last_price"] is not None and p["shares"] > 0
    )
    total_unrealized_pnl_pct = (
        round((total_unrealized_pnl / cost_basis) * 100.0, 2)
        if total_unrealized_pnl is not None and cost_basis > 0
        else None
    )

    pending_orders = _sanitize_pending_orders(list(raw_live.get("pending_orders") or []))

    # 预处理 AI 决策索引以支持同日同股（优先同方向）快速关联。
    decisions_by_day_code: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for d in decisions:
        if not isinstance(d, dict):
            continue
        d_day = _normalize_iso_date(d.get("date"))
        d_code = _normalize_stock_code(d.get("code"))
        if d_day and d_code:
            decisions_by_day_code.setdefault((d_day, d_code), []).append(d)

    trades: list[dict[str, Any]] = []
    for raw_t in raw_live.get("recent_trades") or []:
        if not isinstance(raw_t, dict):
            continue
        side_raw = str(raw_t.get("side") or "").strip().lower()
        side = "buy" if side_raw in ("buy", "买入", "买") else ("sell" if side_raw in ("sell", "卖出", "卖") else side_raw)
        code = _normalize_stock_code(raw_t.get("code"))
        name = _sanitize_text(raw_t.get("name") or code).strip()
        price_raw = _to_float(raw_t.get("price"))
        price = round(price_raw, 4) if price_raw is not None else None
        shares_val = _to_float(raw_t.get("shares"))
        shares = int(shares_val) if shares_val is not None else 0
        amount = round(price_raw * shares, 2) if price_raw is not None and shares > 0 else None
        trade_date, trade_clock, trade_time_display = _format_trade_time(raw_t)

        linked_id: str | None = None
        linked_type: str | None = None
        if trade_date and code:
            candidates = decisions_by_day_code.get((trade_date, code), [])
            expected_type = "BUY" if side == "buy" else ("SELL" if side == "sell" else "")
            matched = next((c for c in candidates if c.get("decision_type") == expected_type), None)
            if matched is None and candidates:
                matched = candidates[0]
            if matched is not None:
                linked_id = str(matched.get("id") or "") or None
                linked_type = str(matched.get("decision_type") or "") or None

        trades.append({
            "event_id": _sanitize_text(raw_t.get("event_id") or "").strip(),
            "side": side,
            "code": code,
            "name": name,
            "price": price,
            "shares": shares,
            "amount": amount,
            "trade_date": trade_date,
            "trade_clock": trade_clock,
            "trade_time_display": trade_time_display,
            "fill_type": _sanitize_text(raw_t.get("fill_type") or "").strip(),
            "linked_decision_id": linked_id,
            "linked_decision_type": linked_type,
        })

    # 有日期的成交排在前面并按日期时钟降序，空日期旧成交诚实排在最后。
    trades.sort(
        key=lambda t: (1 if t["trade_date"] else 0, t["trade_date"], t["trade_clock"], t["event_id"]),
        reverse=True,
    )

    # 按日期聚合实盘成交统计，供每日快照展示买卖笔数与成交额。
    day_trade_stats: dict[str, dict[str, Any]] = {}
    for t in trades:
        t_day = t["trade_date"]
        if not t_day:
            continue
        bucket = day_trade_stats.setdefault(t_day, {"buy": 0, "sell": 0, "amount": 0.0})
        if t["side"] == "buy":
            bucket["buy"] += 1
        elif t["side"] == "sell":
            bucket["sell"] += 1
        if t["amount"] is not None:
            bucket["amount"] += float(t["amount"])

    # 读取每日持仓快照文件，并 upsert 当前实盘账本最新一日快照确保实时可见。
    snap_by_date: dict[str, dict[str, Any]] = {}
    snaps_path = _find_daily_snapshots_file(portfolio_dir, live_path)
    if snaps_path is not None:
        raw_snaps = _safe_read_json(snaps_path)
        if isinstance(raw_snaps, list):
            for s in raw_snaps:
                if not isinstance(s, dict):
                    continue
                s_day = _extract_valid_date(s.get("date"))
                if s_day:
                    snap_by_date[s_day] = s

    live_day = _extract_valid_date(updated_at)
    if live_day:
        prev_live_snap = snap_by_date.get(live_day) if isinstance(snap_by_date.get(live_day), dict) else {}
        snap_by_date[live_day] = {
            "date": live_day,
            "updated_at": updated_at,
            "broker": broker,
            "source": last_sync_source,
            "total_assets": total_assets,
            "available_cash": available_cash,
            "market_value": market_value,
            "position_ratio_pct": position_ratio_pct,
            "positions": list(raw_live.get("positions") or []),
            "day_buy_count": prev_live_snap.get("day_buy_count"),
            "day_sell_count": prev_live_snap.get("day_sell_count"),
            "day_trade_amount": prev_live_snap.get("day_trade_amount"),
        }

    daily_snapshots: list[dict[str, Any]] = []
    for s_day in sorted(snap_by_date.keys()):
        raw_s = snap_by_date[s_day]
        s_total = _to_float(raw_s.get("total_assets"))
        s_cash = _to_float(raw_s.get("available_cash"))
        s_positions = _enrich_positions(list(raw_s.get("positions") or []), s_total)
        s_mv = _to_float(raw_s.get("market_value"))
        if s_mv is None and s_positions:
            mv_vals = [p["market_value"] for p in s_positions if p["market_value"] is not None]
            if mv_vals:
                s_mv = round(sum(mv_vals), 2)
        s_ratio = _to_float(raw_s.get("position_ratio_pct"))
        if s_ratio is None and s_mv is not None and s_total is not None and s_total > 0:
            s_ratio = round((s_mv / s_total) * 100.0, 2)
        # 优先使用当前 recent_trades 汇总；超出 100 笔截断后回退快照持久化的当日统计。
        if s_day in day_trade_stats:
            t_stat = day_trade_stats[s_day]
            day_buy_count = int(t_stat["buy"])
            day_sell_count = int(t_stat["sell"])
            day_trade_amount = round(float(t_stat["amount"]), 2)
        else:
            day_buy_count = int(_to_float(raw_s.get("day_buy_count")) or 0)
            day_sell_count = int(_to_float(raw_s.get("day_sell_count")) or 0)
            day_trade_amount = round(float(_to_float(raw_s.get("day_trade_amount")) or 0.0), 2)
        daily_snapshots.append({
            "date": s_day,
            "updated_at": _sanitize_text(raw_s.get("updated_at") or "").strip(),
            "broker": _sanitize_text(raw_s.get("broker") or "").strip(),
            "source": _sanitize_text(raw_s.get("source") or "").strip(),
            "total_assets": round(s_total, 2) if s_total is not None else None,
            "available_cash": round(s_cash, 2) if s_cash is not None else None,
            "market_value": round(s_mv, 2) if s_mv is not None else None,
            "position_ratio_pct": round(s_ratio, 2) if s_ratio is not None else None,
            "position_count": len(s_positions),
            "positions": s_positions,
            "day_buy_count": day_buy_count,
            "day_sell_count": day_sell_count,
            "day_trade_amount": day_trade_amount,
        })

    # 计算多日快照的当日盈亏、相对基线累积盈亏与上证指数同期收益对比。
    baseline_assets: float | None = None
    baseline_date = ""
    for snap in daily_snapshots:
        s_total_val = snap.get("total_assets")
        if s_total_val is not None and s_total_val > 0:
            baseline_assets = float(s_total_val)
            baseline_date = str(snap.get("date") or "")
            break

    bench_closes: dict[str, float] = {}
    bench_base: float | None = None
    if daily_snapshots:
        bench_closes = _load_shanghai_index_closes(
            portfolio_dir,
            str(daily_snapshots[0]["date"]),
            str(daily_snapshots[-1]["date"]),
        )
        if baseline_date:
            bench_base = _lookup_latest_close_on_or_before(bench_closes, baseline_date)

    for idx, snap in enumerate(daily_snapshots):
        cur_assets = snap.get("total_assets")
        cum_pnl: float | None = None
        cum_pnl_pct: float | None = None
        if baseline_assets is not None and baseline_assets > 0 and cur_assets is not None:
            cum_pnl = round(float(cur_assets) - baseline_assets, 2)
            cum_pnl_pct = round(((float(cur_assets) / baseline_assets) - 1.0) * 100.0, 2)

        d_pnl: float | None = None
        d_pnl_pct: float | None = None
        if idx > 0:
            prev_assets = daily_snapshots[idx - 1].get("total_assets")
            if prev_assets is not None and prev_assets > 0 and cur_assets is not None:
                d_pnl = round(float(cur_assets) - float(prev_assets), 2)
                d_pnl_pct = round(((float(cur_assets) / float(prev_assets)) - 1.0) * 100.0, 2)
        elif len(daily_snapshots) == 1:
            d_pnl, d_pnl_pct = _estimate_single_day_pnl_from_qmt_quotes(
                portfolio_dir,
                list(snap.get("positions") or []),
                cur_assets,
            )
        else:
            d_pnl = 0.0
            d_pnl_pct = 0.0

        bench_ret_pct: float | None = None
        if bench_base is not None and bench_base > 0:
            bench_close = _lookup_latest_close_on_or_before(bench_closes, str(snap.get("date") or ""))
            if bench_close is not None and bench_close > 0:
                bench_ret_pct = round(((bench_close / bench_base) - 1.0) * 100.0, 2)

        snap["daily_pnl"] = d_pnl
        snap["daily_pnl_pct"] = d_pnl_pct
        snap["cumulative_pnl"] = cum_pnl
        snap["cumulative_pnl_pct"] = cum_pnl_pct
        snap["benchmark_return_pct"] = bench_ret_pct

    latest_snap = daily_snapshots[-1] if daily_snapshots else None

    return {
        "available": True,
        "broker": broker,
        "updated_at": updated_at,
        "last_sync_source": last_sync_source,
        "total_assets": round(total_assets, 2) if total_assets is not None else None,
        "available_cash": round(available_cash, 2) if available_cash is not None else None,
        "market_value": round(market_value, 2) if market_value is not None else None,
        "position_ratio_pct": round(position_ratio_pct, 2) if position_ratio_pct is not None else None,
        "total_unrealized_pnl": total_unrealized_pnl,
        "total_unrealized_pnl_pct": total_unrealized_pnl_pct,
        "daily_pnl": latest_snap["daily_pnl"] if latest_snap is not None else None,
        "daily_pnl_pct": latest_snap["daily_pnl_pct"] if latest_snap is not None else None,
        "cumulative_pnl": latest_snap["cumulative_pnl"] if latest_snap is not None else None,
        "cumulative_pnl_pct": latest_snap["cumulative_pnl_pct"] if latest_snap is not None else None,
        "baseline_assets": round(baseline_assets, 2) if baseline_assets is not None else None,
        "baseline_date": baseline_date,
        "benchmark_name": BENCHMARK_NAME,
        "positions": positions,
        "pending_orders": pending_orders,
        "trades": trades,
        "daily_snapshots": daily_snapshots,
    }


def build_agent_evolution_overview(config: AppConfig) -> dict[str, Any]:
    """聚合本地三轨记忆台账、长期进化摘要、SKILL 知识树、决策解剖时间线与每日归档报告。"""
    portfolio_dir = config.data_dir / "portfolio"
    project_root = config.data_dir.parent
    skill_path = project_root / ".agents" / "skills" / "a-share-trading-discipline" / "SKILL.md"

    memory_raw = _safe_read_json(portfolio_dir / "agent_evolution_memory.json")
    memory = memory_raw if isinstance(memory_raw, dict) else {}

    pred_raw = _safe_read_json(portfolio_dir / "prediction_ledger.json")
    predictions = (pred_raw.get("predictions") if isinstance(pred_raw, dict) else []) or []

    sell_raw = _safe_read_json(portfolio_dir / "sell_audit_ledger.json")
    sell_advices = (sell_raw.get("sell_advices") if isinstance(sell_raw, dict) else []) or []

    veto_raw = _safe_read_json(portfolio_dir / "veto_audit_ledger.json")
    veto_records = (veto_raw.get("veto_records") if isinstance(veto_raw, dict) else []) or []

    alert_history = _safe_read_jsonl(portfolio_dir / "radar_alert_history.jsonl", limit=260)
    missed_winners = _safe_read_jsonl(portfolio_dir / "missed_winner_audit_history.jsonl", limit=40)
    missed_winners.reverse()

    knowledge = parse_skill_knowledge(skill_path)
    daily_curve = build_daily_evolution_curve(predictions)
    decisions = build_decision_timeline(
        predictions=predictions,
        sell_advices=sell_advices,
        veto_records=veto_records,
        alert_history=alert_history,
        radar_events_dir=portfolio_dir / "radar_events",
    )
    archives = load_archived_briefs(portfolio_dir)
    portfolio = _build_portfolio_overview(portfolio_dir, decisions)

    latest_point = daily_curve[-1] if daily_curve else None
    sell_summary = memory.get("sell_timing_summary") if isinstance(memory.get("sell_timing_summary"), dict) else {}
    veto_summary = memory.get("veto_accuracy_summary") if isinstance(memory.get("veto_accuracy_summary"), dict) else {}
    sample_counts = memory.get("sample_counts") if isinstance(memory.get("sample_counts"), dict) else {}

    return {
        "updated_at": str(memory.get("updated_at") or datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")),
        "summary_stats": {
            "buy_total": int(sample_counts.get("buy_total") or len(predictions)),
            "buy_filled": int(sample_counts.get("buy_filled") or (latest_point["cumulative_total"] if latest_point else 0)),
            "cumulative_win_rate_pct": float(latest_point["cumulative_win_rate_pct"]) if latest_point else 0.0,
            "sell_good_count": int(sell_summary.get("good_exit_count") or 0),
            "sell_early_count": int(sell_summary.get("sold_too_early_count") or 0),
            "veto_good_count": int(veto_summary.get("good_veto_count") or 0),
            "veto_false_count": int(veto_summary.get("false_veto_count") or 0),
            "knowledge_rule_count": int(knowledge.get("total_rules") or 0),
            "knowledge_case_count": int(knowledge.get("total_case_studies") or 0),
            "archive_day_count": len(archives),
            "missed_winner_count": len(missed_winners),
            "holding_count": len(portfolio["positions"]),
            "position_ratio_pct": portfolio["position_ratio_pct"],
            "live_trade_count": len(portfolio["trades"]),
        },
        "portfolio": portfolio,
        "memory": {
            "window_days": int(memory.get("window_days") or 30),
            "top_winning_strategies": _merge_strategy_rows(list(memory.get("top_winning_strategies") or [])),
            "weak_strategies_caution": _merge_strategy_rows(list(memory.get("weak_strategies_caution") or [])),
            "top_failure_reasons": _sanitize_value(list(memory.get("top_failure_reasons") or [])),
            "concise_lessons": [_sanitize_text(x) for x in (memory.get("concise_lessons") or [])],
            "recent_sold_early": _sanitize_value(list(sell_summary.get("recent_sold_early") or [])),
            "recent_false_vetos": _sanitize_value(list(veto_summary.get("recent_false_vetos") or [])),
        },
        "daily_curve": daily_curve,
        "decisions": decisions,
        "knowledge": knowledge,
        "archives": archives,
        "missed_winners": [
            {
                "trade_date": _normalize_iso_date(m.get("trade_date")),
                "rule_miss_counts": m.get("rule_miss_counts") if isinstance(m.get("rule_miss_counts"), dict) else {},
            }
            for m in missed_winners
        ],
    }
