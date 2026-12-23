from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import threading
from typing import Any
from urllib.parse import quote
import urllib.request

from app.config import AppConfig
from app.services.learning_store import configured_database_url, connect, execute, row_value
from app.services.stock_quotes import SHANGHAI_TZ

# 仅对白名单内用户开放实时持仓同步功能（支持邮箱前缀或完整邮箱，可通过环境变量扩展多人使用）。
PORTFOLIO_OWNER_ENV = "STOCK_LAB_PORTFOLIO_OWNER"
PORTFOLIO_WHITELIST_ENV = "STOCK_LAB_PORTFOLIO_WHITELIST"
PORTFOLIO_WEBHOOK_TOKEN_ENV = "STOCK_LAB_PORTFOLIO_WEBHOOK_TOKEN"
DEFAULT_PORTFOLIO_OWNER = (os.getenv(PORTFOLIO_OWNER_ENV) or "default_owner").strip() or "default_owner"
DEFAULT_PORTFOLIO_OWNER_WHITELIST: tuple[str, ...] = tuple(
    item.strip().lower()
    for item in (os.getenv(PORTFOLIO_WHITELIST_ENV) or os.getenv(PORTFOLIO_OWNER_ENV) or "").split(",")
    if item.strip()
)
MAX_RECENT_TRADES = 100
MAX_DAILY_PORTFOLIO_SNAPSHOTS = 180
_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_ISO_DATE_ANY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_PORTFOLIO_LOCK = threading.Lock()
_DB_SCHEMA_READY: set[str] = set()
_DB_SCHEMA_LOCK = threading.Lock()

PORTFOLIO_DB_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS live_portfolio_states (
        owner_id TEXT PRIMARY KEY,
        state_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)

# 匹配中信建投「蜻蜓点金」APP 实测成交通知模板：
# 【APP成交提醒】您委托的证券卖出已全部成交，证券名称：舍得酒业，证券代码：600702，成交价格：31.490，成交数量：700，成交时间：2026-12-08 14:05
_CSC_TRADE_RE = re.compile(
    r"证券(?P<side>买入|卖出)已?(?P<fill_type>全部|部分)?成交"
    r".*?证券名称[:：]\s*(?P<name>[^，,\s]+)"
    r".*?证券代码[:：]\s*(?P<code>\d{6})"
    r".*?成交价格[:：]\s*(?P<price>\d+(?:\.\d+)?)"
    r".*?成交数量[:：]\s*(?P<shares>\d+)"
    r"(?:.*?成交时间[:：]\s*(?P<trade_time>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?))?",
    re.DOTALL,
)

# 兼容其他常见券商短信/推送格式（如“卖出舍得酒业(600702)700股，成交价31.49”）。
_GENERIC_TRADE_RE = re.compile(
    r"(?P<side>买入|卖出)"
    r"\s*(?P<name>[\u4e00-\u9fa5A-Za-z0-9*]{1,16})?"
    r"\s*[（(]?(?P<code>\d{6})[）)]?"
    r".*?(?P<shares>\d+)\s*股"
    r".*?(?:成交价(?:格)?|均价|价格)[:：]?\s*(?P<price>\d+(?:\.\d+)?)",
    re.DOTALL,
)

_GENERIC_PRICE_FIRST_RE = re.compile(
    r"(?P<side>买入|卖出)"
    r"\s*(?P<name>[\u4e00-\u9fa5A-Za-z0-9*]{1,16})?"
    r"\s*[（(]?(?P<code>\d{6})[）)]?"
    r".*?(?:成交价(?:格)?|均价|价格)[:：]?\s*(?P<price>\d+(?:\.\d+)?)"
    r".*?(?P<shares>\d+)\s*股",
    re.DOTALL,
)

# 兼容中信建投微信服务号多行成交卡片格式（字段独立成行，方向可能写作“委托方向：证券卖出/买入”）。
_WECHAT_FIELD_SIDE_RE = re.compile(r"(?:委托方向|买卖方向|交易方向|业务名称|方向)[:：]\s*(?:证券)?(?P<side>买入|卖出|买|卖)")
_WECHAT_FIELD_NAME_RE = re.compile(r"(?:证券名称|股票名称|名称)[:：]\s*(?P<name>[^\n\r，,]+)")
_WECHAT_FIELD_CODE_RE = re.compile(r"(?:证券代码|股票代码|代码)[:：]\s*(?P<code>\d{6})")
_WECHAT_FIELD_PRICE_RE = re.compile(r"(?:成交价格|成交均价|均价|价格)[:：]\s*(?P<price>\d+(?:\.\d+)?)")
_WECHAT_FIELD_SHARES_RE = re.compile(r"(?:成交数量|数量)[:：]\s*(?P<shares>\d+)")
_WECHAT_FIELD_TIME_RE = re.compile(r"(?:成交时间|时间)[:：]\s*(?P<trade_time>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?)")

# 兼容飞书机器人简短口语报单（如“买 许继电气 500股 27.1”、“卖出 002317 1000股 20.68元”、“买入 000400 许继电气 27.1 500股”）。
_SHORT_TEXT_TRADE_RE = re.compile(
    r"^\s*(?P<side>买入|卖出|买|卖)\s+"
    r"(?P<target>[\u4e00-\u9fa5A-Za-z0-9*（）()]{2,24})\s+"
    r"(?P<rest>.+?)\s*$"
)


@dataclass(frozen=True)
class ParsedTradeEvent:
    """从券商成交通知文本中解析出的结构化成交事件。"""

    event_id: str
    side: str  # "buy" | "sell"
    code: str
    name: str
    price: float
    shares: int
    trade_time: str
    fill_type: str
    source_package: str | None = None
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        """将成交事件序列化为字典。"""
        return asdict(self)


def configured_portfolio_whitelist() -> set[str]:
    """返回合并默认常量与环境变量后的实时持仓白名单集合（全小写）。"""
    entries = {item.strip().lower() for item in DEFAULT_PORTFOLIO_OWNER_WHITELIST if item.strip()}
    for env_key in (PORTFOLIO_WHITELIST_ENV, PORTFOLIO_OWNER_ENV):
        env_raw = os.getenv(env_key, "")
        for item in env_raw.split(","):
            cleaned = item.strip().lower()
            if cleaned:
                entries.add(cleaned)
    return entries


def is_portfolio_owner_allowed(user_email: str | None) -> bool:
    """判断给定用户邮箱或标识是否命中实时持仓白名单（支持完整邮箱或 @ 前缀匹配）。"""
    cleaned = (user_email or "").strip().lower()
    if not cleaned:
        return False
    whitelist = configured_portfolio_whitelist()
    if cleaned in whitelist:
        return True
    prefix = cleaned.split("@", 1)[0].strip()
    return bool(prefix and prefix in whitelist)


def normalize_owner_key(user_email: str | None) -> str:
    """将用户邮箱规范化为稳定的单用户存储键（前缀小写，便于后续扩展多用户隔离存储）。"""
    fallback_owner = (os.getenv(PORTFOLIO_OWNER_ENV) or DEFAULT_PORTFOLIO_OWNER).strip() or "default_owner"
    cleaned = (user_email or fallback_owner).strip().lower()
    prefix = cleaned.split("@", 1)[0].strip() or fallback_owner
    safe = re.sub(r"[^a-z0-9._-]+", "_", prefix).strip("._-")
    return safe or fallback_owner


def verify_portfolio_webhook_token(provided_token: str | None) -> bool:
    """校验实时持仓 Webhook/同步密钥；未配置环境变量密钥时默认 fail-closed 拒绝访问。"""
    expected = os.getenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "").strip()
    provided = (provided_token or "").strip()
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided, expected)


def portfolio_state_path(config: AppConfig, owner_email: str | None = None) -> Path:
    """返回指定用户的实时持仓 JSON 账本路径（位于被 .gitignore 忽略的 data/portfolio/ 目录）。"""
    owner_key = normalize_owner_key(owner_email)
    return config.data_dir / "portfolio" / f"live_portfolio_{owner_key}.json"


def portfolio_daily_snapshots_path(config: AppConfig, owner_email: str | None = None) -> Path:
    """返回指定用户的每日持仓快照归档 JSON 路径（位于 data/portfolio/ 目录）。"""
    owner_key = normalize_owner_key(owner_email)
    return config.data_dir / "portfolio" / f"portfolio_daily_snapshots_{owner_key}.json"


def load_daily_portfolio_snapshots(config: AppConfig, owner_email: str | None = None) -> list[dict[str, Any]]:
    """容错读取本地每日持仓快照列表，并按日期升序返回。"""
    path = portfolio_daily_snapshots_path(config, owner_email)
    if not path.exists():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    rows = [item for item in parsed if isinstance(item, dict) and str(item.get("date") or "").strip()]
    rows.sort(key=lambda item: str(item.get("date") or ""))
    return rows


def _extract_iso_date_prefix(raw: Any) -> str:
    """从时间戳字符串中提取合法的 YYYY-MM-DD 日期前缀，非法时返回空字符串。"""
    text = str(raw or "").strip()
    match = _ISO_DATE_PREFIX_RE.match(text)
    if not match:
        return ""
    candidate = match.group(1)
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return candidate
    except ValueError:
        return ""


def _normalize_qmt_clock(raw: str) -> str | None:
    """将 5~6 位纯数字 QMT 成交时间（如 93811、140501）规范化为 HH:MM:SS。"""
    text = (raw or "").strip()
    if not re.fullmatch(r"\d{5,6}", text):
        return None
    padded = text.zfill(6)
    hour, minute, second = int(padded[0:2]), int(padded[2:4]), int(padded[4:6])
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return f"{hour:02d}:{minute:02d}:{second:02d}"


def _compute_day_trade_stats(trades: list[Any], day: str) -> tuple[int, int, float]:
    """从成交列表中统计指定交易日（须带明确日期）的买入笔数、卖出笔数与成交额。"""
    buy_count = 0
    sell_count = 0
    trade_amount = 0.0
    for item in trades:
        if not isinstance(item, dict):
            continue
        t_date = _extract_iso_date_prefix(item.get("trade_date")) or _extract_iso_date_prefix(item.get("trade_time"))
        if t_date != day:
            continue
        side = str(item.get("side") or "").strip().lower()
        if side in ("buy", "买入", "买"):
            buy_count += 1
        elif side in ("sell", "卖出", "卖"):
            sell_count += 1
        else:
            continue
        price_raw = item.get("price")
        shares_raw = item.get("shares")
        try:
            price = float(price_raw) if price_raw is not None else 0.0
            shares = int(shares_raw) if shares_raw is not None else 0
        except (TypeError, ValueError):
            continue
        if price > 0 and shares > 0:
            trade_amount += price * shares
    return buy_count, sell_count, round(trade_amount, 2)


def _upsert_daily_portfolio_snapshot(config: AppConfig, owner_key: str, state: dict[str, Any]) -> None:
    """按交易日将当前实盘持仓快照 upsert 归档到本地，保留最近 MAX_DAILY_PORTFOLIO_SNAPSHOTS 天并原子写盘。"""
    updated_at = str(state.get("updated_at") or _now_iso())
    day = _extract_iso_date_prefix(updated_at) or _now_iso()[:10]
    existing = load_daily_portfolio_snapshots(config, owner_key)
    by_date: dict[str, dict[str, Any]] = {
        str(item["date"]): item for item in existing if _extract_iso_date_prefix(item.get("date"))
    }
    buy_count, sell_count, trade_amount = _compute_day_trade_stats(list(state.get("recent_trades") or []), day)
    prev_snap = by_date.get(day)
    # 若本次 recent_trades 因截断无当日记录但旧快照已有非零统计，保留旧快照统计避免静默归零。
    if buy_count == 0 and sell_count == 0 and isinstance(prev_snap, dict):
        prev_buy = int(prev_snap.get("day_buy_count") or 0)
        prev_sell = int(prev_snap.get("day_sell_count") or 0)
        if prev_buy > 0 or prev_sell > 0:
            buy_count = prev_buy
            sell_count = prev_sell
            trade_amount = round(float(prev_snap.get("day_trade_amount") or 0.0), 2)
    by_date[day] = {
        "date": day,
        "updated_at": updated_at,
        "broker": str(state.get("broker") or ""),
        "source": str(state.get("last_sync_source") or ""),
        "total_assets": state.get("total_assets"),
        "available_cash": state.get("available_cash"),
        "market_value": state.get("market_value"),
        "position_ratio_pct": state.get("position_ratio_pct"),
        "positions": [dict(p) for p in (state.get("positions") or []) if isinstance(p, dict)],
        "day_buy_count": buy_count,
        "day_sell_count": sell_count,
        "day_trade_amount": trade_amount,
    }
    ordered = [by_date[k] for k in sorted(by_date.keys())][-MAX_DAILY_PORTFOLIO_SNAPSHOTS:]
    path = portfolio_daily_snapshots_path(config, owner_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _now_iso(now: datetime | None = None) -> str:
    """返回上海时区的 ISO-8601 时间戳字符串。"""
    current = now or datetime.now(SHANGHAI_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    return current.astimezone(SHANGHAI_TZ).isoformat(timespec="seconds")


def _empty_portfolio_state(owner_email: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """构造空持仓账本初始结构。"""
    return {
        "owner_id": normalize_owner_key(owner_email),
        "broker": "中信建投证券",
        "updated_at": _now_iso(now),
        "last_sync_source": "empty",
        "last_snapshot_at": None,
        "total_assets": None,
        "available_cash": None,
        "market_value": None,
        "position_ratio_pct": None,
        "positions": [],
        "pending_orders": [],
        "recent_trades": [],
    }


def _ensure_portfolio_db_schema(config: AppConfig) -> None:
    """确保持久化数据库（ByteFaaS Postgres 或本地 SQLite）中存在 live_portfolio_states 表。"""
    key = configured_database_url(config)
    with _DB_SCHEMA_LOCK:
        if key in _DB_SCHEMA_READY:
            return
        with connect(config) as conn:
            for statement in PORTFOLIO_DB_SCHEMA:
                execute(conn, statement)
        _DB_SCHEMA_READY.add(key)


def _should_use_db(config: AppConfig) -> bool:
    """判断当前运行环境是否可直接连接配置的持久化数据库（本地无 FaaS 令牌时跳过远端 AIDAP 以避免超时）。"""
    url = configured_database_url(config)
    if "${Token}" in url and not (
        os.getenv("SEC_TOKEN_PATH", "").strip()
        or os.getenv("STOCK_LAB_DATABASE_TOKEN", "").strip()
        or os.getenv("AIDAP_TOKEN", "").strip()
    ):
        return False
    return True


def _load_from_db(config: AppConfig, owner_key: str) -> dict[str, Any] | None:
    """从持久化数据库读取指定用户的实时持仓状态；数据库暂不可用时静默回退到本地文件。"""
    if not _should_use_db(config):
        return None
    try:
        _ensure_portfolio_db_schema(config)
        with connect(config) as conn:
            row = execute(
                conn,
                "SELECT state_json FROM live_portfolio_states WHERE owner_id = ?",
                (owner_key,),
            ).fetchone()
        if not row:
            return None
        parsed = json.loads(str(row_value(row, "state_json") or "{}"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _save_to_db(config: AppConfig, owner_key: str, state: dict[str, Any]) -> None:
    """将实时持仓状态持久化写入数据库（保证 ByteFaaS 跨实例与重启后不丢失）。"""
    if not _should_use_db(config):
        return
    try:
        _ensure_portfolio_db_schema(config)
        payload_json = json.dumps(state, ensure_ascii=False)
        updated_at = str(state.get("updated_at") or _now_iso())
        with connect(config) as conn:
            execute(
                conn,
                """
                INSERT INTO live_portfolio_states (owner_id, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (owner_key, payload_json, updated_at),
            )
    except Exception:
        # 本地离线环境或无 AIDAP 令牌时允许回退到本地 JSON 文件存储。
        pass


def load_live_portfolio(config: AppConfig, owner_email: str | None = None) -> dict[str, Any] | None:
    """读取指定用户的实时持仓账本：优先读取持久化数据库，若不存在则回退本地镜像 JSON。"""
    owner_key = normalize_owner_key(owner_email)
    db_state = _load_from_db(config, owner_key)
    path = portfolio_state_path(config, owner_email)
    file_state: dict[str, Any] | None = None
    if path.exists():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                file_state = parsed
        except (OSError, json.JSONDecodeError):
            file_state = None
    if db_state is not None and file_state is not None:
        return db_state if str(db_state.get("updated_at") or "") >= str(file_state.get("updated_at") or "") else file_state
    return db_state or file_state


def save_live_portfolio(config: AppConfig, state: dict[str, Any], owner_email: str | None = None) -> Path:
    """双写持久化数据库与本地原子 JSON 账本，保证云端多实例与本地脚本始终一致。"""
    owner_key = normalize_owner_key(owner_email or state.get("owner_id"))
    _save_to_db(config, owner_key, state)
    path = portfolio_state_path(config, owner_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)
    try:
        _upsert_daily_portfolio_snapshot(config, owner_key, state)
    except OSError:
        # 快照归档异常不影响主账本写入结果。
        pass
    return path


def _build_trade_event_id(trade_time: str, side: str, code: str, price: float, shares: int) -> str:
    """基于成交时间、方向、代码、价格与数量生成幂等去重指纹。"""
    raw = f"{trade_time.strip()}|{side}|{code}|{price:.4f}|{int(shares)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def lookup_stock_code_by_name(
    name: str,
    *,
    existing_positions: list[dict[str, Any]] | None = None,
    timeout: float = 4.0,
) -> tuple[str, str] | None:
    """根据中文股票/ETF 简称反查 6 位 A 股代码（优先匹配当前持仓，其次调用腾讯智能提示接口）。"""
    cleaned = re.sub(r"[\s（）()]+", "", (name or "").strip())
    if not cleaned:
        return None
    if re.fullmatch(r"\d{6}", cleaned):
        return cleaned, cleaned

    # 1. 优先从现有持仓精准匹配，避免无谓网络请求
    for pos in existing_positions or []:
        p_code = str(pos.get("code") or "").strip().zfill(6)
        p_name = str(pos.get("name") or "").strip()
        if p_code and p_name and (p_name == cleaned or cleaned in p_name or p_name in cleaned):
            return p_code, p_name

    # 2. 调用腾讯 smartbox 反查 A 股/ETF 代码
    try:
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={quote(cleaned)}&t=gp"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        m_val = re.search(r'"([^"]+)"', raw)
        if not m_val:
            return None
        candidates: list[tuple[int, str, str]] = []
        for entry in m_val.group(1).split("^"):
            parts = entry.split("~")
            if len(parts) < 3:
                continue
            market, code, raw_nm = parts[0].lower(), parts[1].strip(), parts[2].strip()
            if market not in ("sh", "sz") or not re.fullmatch(r"\d{6}", code):
                continue
            try:
                nm = raw_nm.encode("utf-8").decode("unicode_escape")
            except Exception:
                nm = raw_nm
            score = 2 if nm == cleaned else (1 if cleaned in nm else 0)
            candidates.append((score, code, nm))
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        _, best_code, best_name = candidates[0]
        return best_code, best_name
    except Exception:
        return None


def _parse_short_colloquial_trade(
    text: str,
    *,
    existing_positions: list[dict[str, Any]] | None = None,
) -> tuple[str, str, str, float, int] | None:
    """解析类似“买入 许继电气 500股 27.1”或“卖 002317 1000股 20.68元”的口语化飞书指令。"""
    m = _SHORT_TEXT_TRADE_RE.match(text.strip())
    if not m:
        return None
    side_cn = "买入" if m.group("side").startswith("买") else "卖出"
    target = m.group("target").strip()
    rest = m.group("rest").strip()

    # 提取股数（带“股”字）与价格（剩余数值）
    m_shares = re.search(r"(\d+)\s*股", rest)
    if not m_shares:
        return None
    shares = int(m_shares.group(1))
    rest_without_shares = (rest[: m_shares.start()] + " " + rest[m_shares.end() :]).strip()
    m_price = re.search(r"(\d+(?:\.\d+)?)", rest_without_shares)
    if not m_price:
        return None
    price = float(m_price.group(1))

    m_code = re.search(r"(\d{6})", target)
    if m_code:
        code = m_code.group(1)
        name = re.sub(r"[（(]?\d{6}[）)]?", "", target).strip() or code
        return side_cn, code, name, price, shares

    resolved = lookup_stock_code_by_name(target, existing_positions=existing_positions)
    if resolved is None:
        return None
    code, name = resolved
    return side_cn, code, name, price, shares


def parse_trade_notification(
    content: str,
    *,
    title: str = "",
    package: str | None = None,
    now: datetime | None = None,
    existing_positions: list[dict[str, Any]] | None = None,
) -> ParsedTradeEvent | None:
    """解析券商 App 推送、微信多行成交卡片、短信或飞书口语指令中的成交文本，不匹配时返回 None。"""
    combined = "\n".join(part.strip() for part in (title, content) if part and part.strip())
    if not combined:
        return None

    match = _CSC_TRADE_RE.search(combined)
    fill_type = "全部"
    trade_time_raw = ""
    if match is not None:
        side_cn = match.group("side")
        code = match.group("code")
        name = (match.group("name") or "").strip()
        price = float(match.group("price"))
        shares = int(match.group("shares"))
        fill_type = (match.group("fill_type") or "全部").strip()
        trade_time_raw = (match.group("trade_time") or "").strip()
    else:
        # 优先匹配微信多行卡片字段格式
        m_side = _WECHAT_FIELD_SIDE_RE.search(combined)
        m_code = _WECHAT_FIELD_CODE_RE.search(combined)
        m_name = _WECHAT_FIELD_NAME_RE.search(combined)
        m_price = _WECHAT_FIELD_PRICE_RE.search(combined)
        m_shares = _WECHAT_FIELD_SHARES_RE.search(combined)
        if m_side and m_price and m_shares and (m_code or m_name):
            side_cn = "买入" if m_side.group("side").startswith("买") else "卖出"
            name = (m_name.group("name") if m_name else "").strip()
            if m_code:
                code = m_code.group("code")
            else:
                resolved = lookup_stock_code_by_name(name, existing_positions=existing_positions)
                if resolved is None:
                    return None
                code, name = resolved
            price = float(m_price.group("price"))
            shares = int(m_shares.group("shares"))
            m_time = _WECHAT_FIELD_TIME_RE.search(combined)
            trade_time_raw = (m_time.group("trade_time") if m_time else "").strip()
        else:
            match = _GENERIC_TRADE_RE.search(combined) or _GENERIC_PRICE_FIRST_RE.search(combined)
            if match is not None:
                side_cn = match.group("side")
                code = match.group("code")
                name = (match.group("name") or "").strip()
                price = float(match.group("price"))
                shares = int(match.group("shares"))
            else:
                short_parsed = _parse_short_colloquial_trade(content or combined, existing_positions=existing_positions)
                if short_parsed is None:
                    return None
                side_cn, code, name, price, shares = short_parsed

    if shares <= 0 or price <= 0:
        return None

    side = "buy" if side_cn == "买入" else "sell"
    current = now or datetime.now(SHANGHAI_TZ)
    trade_time = trade_time_raw or current.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
    event_id = _build_trade_event_id(trade_time, side, code, price, shares)
    return ParsedTradeEvent(
        event_id=event_id,
        side=side,
        code=code.zfill(6),
        name=name or code.zfill(6),
        price=round(price, 4),
        shares=shares,
        trade_time=trade_time,
        fill_type=fill_type,
        source_package=(package or "").strip() or None,
        raw_text=combined[:500],
    )


def _recalculate_totals(state: dict[str, Any]) -> None:
    """根据当前持仓与可用资金重新计算总市值、总资产估算及仓位占比。"""
    positions = state.get("positions") or []
    mv_total = 0.0
    for pos in positions:
        shares = int(pos.get("shares") or 0)
        ref_price = pos.get("last_price") or pos.get("cost_price")
        if shares > 0 and ref_price is not None:
            pos_mv = round(shares * float(ref_price), 2)
            pos["market_value"] = pos_mv
            mv_total += pos_mv
    state["market_value"] = round(mv_total, 2)
    cash = state.get("available_cash")
    if cash is not None:
        total_assets = round(float(cash) + mv_total, 2)
        state["total_assets"] = total_assets
        state["position_ratio_pct"] = round((mv_total / total_assets) * 100.0, 2) if total_assets > 0 else 0.0
    elif state.get("total_assets"):
        total_assets = float(state["total_assets"])
        state["position_ratio_pct"] = round((mv_total / total_assets) * 100.0, 2) if total_assets > 0 else 0.0


def apply_trade_event(
    config: AppConfig,
    event: ParsedTradeEvent,
    *,
    owner_email: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """幂等地将单笔成交事件应用到实时持仓账本：卖出清零时自动移除持仓，买入按 A 股 T+1 更新。"""
    with _PORTFOLIO_LOCK:
        state = load_live_portfolio(config, owner_email) or _empty_portfolio_state(owner_email, now=now)
        recent_trades = list(state.get("recent_trades") or [])
        if any(item.get("event_id") == event.event_id for item in recent_trades if isinstance(item, dict)):
            return {
                "applied": False,
                "duplicate": True,
                "event": event.to_dict(),
                "portfolio": state,
            }

        timestamp = _now_iso(now)
        positions: list[dict[str, Any]] = [
            dict(pos) for pos in (state.get("positions") or []) if isinstance(pos, dict)
        ]
        existing_idx = next((idx for idx, pos in enumerate(positions) if str(pos.get("code") or "").zfill(6) == event.code), None)
        trade_amount = round(event.price * event.shares, 2)

        if event.side == "sell":
            if existing_idx is not None:
                pos = positions[existing_idx]
                prev_shares = int(pos.get("shares") or 0)
                prev_avail = int(pos.get("available_shares") or 0)
                new_shares = max(0, prev_shares - event.shares)
                if new_shares == 0:
                    positions.pop(existing_idx)
                else:
                    pos["shares"] = new_shares
                    pos["available_shares"] = min(new_shares, max(0, prev_avail - event.shares))
                    pos["last_price"] = event.price
                    pos["updated_at"] = timestamp
            if state.get("available_cash") is not None:
                state["available_cash"] = round(float(state["available_cash"]) + trade_amount, 2)
        else:
            if existing_idx is not None:
                pos = positions[existing_idx]
                prev_shares = int(pos.get("shares") or 0)
                prev_cost = float(pos.get("cost_price") or event.price)
                new_shares = prev_shares + event.shares
                weighted_cost = ((prev_shares * prev_cost) + trade_amount) / new_shares if new_shares > 0 else event.price
                pos["shares"] = new_shares
                # A 股 T+1 规则：当日买入股数不增加当日可用股数。
                pos["available_shares"] = int(pos.get("available_shares") or 0)
                pos["cost_price"] = round(weighted_cost, 3)
                pos["last_price"] = event.price
                if event.name and event.name != event.code:
                    pos["name"] = event.name
                pos["updated_at"] = timestamp
            else:
                positions.append(
                    {
                        "code": event.code,
                        "name": event.name,
                        "shares": event.shares,
                        "available_shares": 0,
                        "cost_price": round(event.price, 3),
                        "last_price": event.price,
                        "market_value": trade_amount,
                        "updated_at": timestamp,
                    }
                )
            if state.get("available_cash") is not None:
                state["available_cash"] = round(max(0.0, float(state["available_cash"]) - trade_amount), 2)

        # 清理已被成交消化掉的同股票同方向挂单（若存在且股数完全匹配）。
        pending_orders = [
            order for order in (state.get("pending_orders") or [])
            if not (
                isinstance(order, dict)
                and str(order.get("code") or "").zfill(6) == event.code
                and str(order.get("side") or "") == event.side
                and int(order.get("shares") or 0) == event.shares
            )
        ]

        recent_trades.insert(0, {**event.to_dict(), "applied_at": timestamp})
        state["positions"] = positions
        state["pending_orders"] = pending_orders
        state["recent_trades"] = recent_trades[:MAX_RECENT_TRADES]
        state["updated_at"] = timestamp
        state["last_sync_source"] = "trade_webhook"
        _recalculate_totals(state)
        save_live_portfolio(config, state, owner_email=owner_email)
        return {
            "applied": True,
            "duplicate": False,
            "event": event.to_dict(),
            "portfolio": state,
        }


def apply_portfolio_snapshot(
    config: AppConfig,
    snapshot: dict[str, Any],
    *,
    owner_email: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """使用全量对账快照（如 ADB XML 抓取结果）校准实时持仓、资金与挂单，同时保留近期成交记录。"""
    with _PORTFOLIO_LOCK:
        prev = load_live_portfolio(config, owner_email) or _empty_portfolio_state(owner_email, now=now)
        timestamp = str(snapshot.get("updated_at") or _now_iso(now))
        cleaned_positions: list[dict[str, Any]] = []
        for raw in snapshot.get("positions") or []:
            if not isinstance(raw, dict):
                continue
            shares = int(raw.get("shares") or 0)
            if shares <= 0:
                continue
            code = str(raw.get("code") or "").strip().zfill(6)
            cleaned_positions.append(
                {
                    "code": code,
                    "name": str(raw.get("name") or code).strip(),
                    "shares": shares,
                    "available_shares": max(0, int(raw.get("available_shares") or 0)),
                    "cost_price": round(float(raw["cost_price"]), 3) if raw.get("cost_price") is not None else None,
                    "last_price": round(float(raw["last_price"]), 3) if raw.get("last_price") is not None else None,
                    "market_value": round(float(raw["market_value"]), 2) if raw.get("market_value") is not None else None,
                    "updated_at": timestamp,
                }
            )

        # 合并已有成交历史与快照自带的当日成交，按 event_id 去重；仅对全新无日期 QMT 成交补写首见日期。
        prev_by_id: dict[str, dict[str, Any]] = {}
        prev_trades_normalized: list[dict[str, Any]] = []
        for raw_prev in prev.get("recent_trades") or []:
            if not isinstance(raw_prev, dict):
                continue
            prev_eid = str(raw_prev.get("event_id") or "").strip()
            if not prev_eid:
                prev_eid = _build_trade_event_id(
                    str(raw_prev.get("trade_time") or ""),
                    str(raw_prev.get("side") or ""),
                    str(raw_prev.get("code") or "").zfill(6),
                    float(raw_prev.get("price") or 0.0),
                    int(raw_prev.get("shares") or 0),
                )
                normalized_prev = {**raw_prev, "event_id": prev_eid}
            else:
                normalized_prev = raw_prev
            if prev_eid not in prev_by_id:
                prev_by_id[prev_eid] = normalized_prev
                prev_trades_normalized.append(normalized_prev)

        prev_ids = set(prev_by_id.keys())
        snapshot_date = _extract_iso_date_prefix(timestamp)
        merged_trades: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for item in snapshot.get("recent_trades") or []:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("event_id") or "").strip()
            if not eid:
                eid = _build_trade_event_id(
                    str(item.get("trade_time") or ""),
                    str(item.get("side") or ""),
                    str(item.get("code") or "").zfill(6),
                    float(item.get("price") or 0.0),
                    int(item.get("shares") or 0),
                )
            if eid in seen_ids:
                continue
            seen_ids.add(eid)
            if eid in prev_ids:
                # 已存在于旧账本的历史成交原样保留，不覆盖既有 trade_date/first_seen_at。
                merged_trades.append(prev_by_id[eid])
                continue
            new_item = {**item, "event_id": eid}
            raw_trade_time = str(item.get("trade_time") or "").strip()
            if snapshot_date and not _ISO_DATE_ANY_RE.search(raw_trade_time):
                clock = _normalize_qmt_clock(raw_trade_time)
                if clock is not None:
                    new_item["trade_date"] = snapshot_date
                    new_item["first_seen_at"] = timestamp
                    new_item["trade_time"] = f"{snapshot_date} {clock}"
            merged_trades.append(new_item)

        for prev_item in prev_trades_normalized:
            prev_eid = str(prev_item.get("event_id") or "")
            if prev_eid in seen_ids:
                continue
            seen_ids.add(prev_eid)
            merged_trades.append(prev_item)

        state: dict[str, Any] = {
            "owner_id": normalize_owner_key(owner_email or prev.get("owner_id")),
            "broker": str(snapshot.get("broker") or prev.get("broker") or "中信建投证券"),
            "updated_at": timestamp,
            "last_sync_source": str(snapshot.get("source") or "adb_snapshot"),
            "last_snapshot_at": timestamp,
            "total_assets": round(float(snapshot["total_assets"]), 2) if snapshot.get("total_assets") is not None else prev.get("total_assets"),
            "available_cash": round(float(snapshot["available_cash"]), 2) if snapshot.get("available_cash") is not None else prev.get("available_cash"),
            "market_value": round(float(snapshot["market_value"]), 2) if snapshot.get("market_value") is not None else None,
            "position_ratio_pct": round(float(snapshot["position_ratio_pct"]), 2) if snapshot.get("position_ratio_pct") is not None else None,
            "positions": cleaned_positions,
            "pending_orders": [dict(order) for order in (snapshot.get("pending_orders") or []) if isinstance(order, dict)],
            "recent_trades": merged_trades[:MAX_RECENT_TRADES],
        }
        if state["market_value"] is None or state["position_ratio_pct"] is None:
            _recalculate_totals(state)
        save_live_portfolio(config, state, owner_email=owner_email)
        return state


def get_active_holding_codes(config: AppConfig, user_email: str | None) -> set[str] | None:
    """返回指定白名单用户当前真实持仓的 6 位股票代码集合；若尚未启用持仓同步则返回 None（不过滤）。"""
    if not is_portfolio_owner_allowed(user_email):
        return None
    state = load_live_portfolio(config, owner_email=user_email)
    if state is None:
        return None
    return {
        str(pos.get("code") or "").strip().zfill(6)
        for pos in (state.get("positions") or [])
        if isinstance(pos, dict) and int(pos.get("shares") or 0) > 0 and str(pos.get("code") or "").strip()
    }


def fetch_remote_live_portfolio(
    config: AppConfig,
    *,
    api_base_url: str | None = None,
    owner_email: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """优先从线上 ByteFaaS 私有接口拉取最新实时持仓并镜像到本地，失败时自动回退本地账本。"""
    base = (
        api_base_url
        or os.getenv("STOCK_LAB_PORTFOLIO_API_BASE_URL")
        or os.getenv("STOCK_LAB_WATCHLIST_COMMENTARY_PLATFORM_URL")
        or ""
    ).strip().rstrip("/")
    token = os.getenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "").strip()
    remote_state: dict[str, Any] | None = None
    if base and token:
        try:
            req = urllib.request.Request(
                f"{base}/api/portfolio",
                headers={"X-Portfolio-Token": token},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("owner_id"):
                remote_state = parsed
        except Exception:
            remote_state = None

    local_state = load_live_portfolio(config, owner_email=owner_email)
    if remote_state is not None:
        if local_state is None or str(remote_state.get("updated_at") or "") >= str(local_state.get("updated_at") or ""):
            path = portfolio_state_path(config, owner_email or remote_state.get("owner_id"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(remote_state, ensure_ascii=False, indent=2), encoding="utf-8")
            return remote_state
    return local_state
