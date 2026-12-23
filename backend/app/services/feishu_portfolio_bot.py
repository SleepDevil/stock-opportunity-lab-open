from __future__ import annotations

import base64
from collections import deque
from datetime import datetime
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
from typing import Any

from app.config import AppConfig
from app.services.live_portfolio import (
    DEFAULT_PORTFOLIO_OWNER,
    ParsedTradeEvent,
    _build_trade_event_id,
    apply_portfolio_snapshot,
    apply_trade_event,
    load_live_portfolio,
    lookup_stock_code_by_name,
    parse_trade_notification,
    save_live_portfolio,
    verify_portfolio_webhook_token,
)
from app.services.notifications import (
    download_feishu_message_image,
    reply_feishu_text_message,
    send_feishu_tip,
    tenant_access_token,
)
from app.services.stock_quotes import SHANGHAI_TZ
from app.services.zhipu_ai import parse_generated_json

LOGGER = logging.getLogger("stock_lab.feishu_portfolio_bot")

FEISHU_BINDING_STORE_OWNER = "__feishu_portfolio_bindings__"
FEISHU_ALLOWED_OPEN_IDS_ENV = "STOCK_LAB_FEISHU_ALLOWED_OPEN_IDS"
FEISHU_VERIFICATION_TOKEN_ENV = "STOCK_LAB_FEISHU_VERIFICATION_TOKEN"
FEISHU_ENCRYPT_KEY_ENV = "STOCK_LAB_FEISHU_ENCRYPT_KEY"
ZHIPU_VISION_MODEL_ENV = "STOCK_LAB_ZHIPU_VISION_MODEL"
DEFAULT_ZHIPU_VISION_MODEL = "glm-4v-flash"

_EVENT_DEDUP_LOCK = threading.Lock()
_SEEN_EVENT_IDS: set[str] = set()
_SEEN_EVENT_ORDER: deque[str] = deque(maxlen=512)

PORTFOLIO_VISION_SYSTEM_PROMPT = """
你是 A 股券商成交回报与持仓截图结构化提取助手。请严格只提取图片中真实可见的数字与股票信息，绝不臆造。
请只返回一个合法 JSON 对象（不要输出任何额外说明或 Markdown 代码块之外的文字）：

情况 A：如果图片是【券商成交提醒 / 微信成交卡片 / 委托成交明细】（包含买入或卖出成交价格与数量）：
{
  "kind": "trade",
  "trades": [
    {
      "side": "buy 或 sell",
      "code": "6位股票或ETF代码，图中没有则填空字符串",
      "name": "股票或ETF中文简称",
      "price": 20.63,
      "shares": 900,
      "trade_time": "YYYY-MM-DD HH:MM，图中没有则填空字符串"
    }
  ]
}

情况 B：如果图片是【券商持仓总览 / 同花顺或蜻蜓点金持仓界面】（包含总资产/可用资金/持仓股列表）：
{
  "kind": "snapshot",
  "broker": "中信建投证券",
  "total_assets": 186067.52,
  "available_cash": 126847.52,
  "market_value": 59220.00,
  "positions": [
    {
      "code": "6位股票或ETF代码，图中没有则填空字符串",
      "name": "股票或ETF简称",
      "shares": 2800,
      "available_shares": 2800,
      "cost_price": 20.802,
      "last_price": 20.50,
      "market_value": 57400.00
    }
  ]
}

情况 C：如果图片不是本人账户成交或持仓页面（特别注意：股票行情分时图、K线图、五档盘口、右侧逐笔成交明细均属于行情界面而非本人交易回报，必须判为 unknown！）：
{
  "kind": "unknown",
  "reason": "简要说明图片内容"
}

严格要求：
1. 所有金额、价格、股数必须为纯数字（去掉逗号、元、股等单位；如看到“18.61万”请换算为 186100）；若某字段在图中完全不可见则填 null。若持仓页显示空仓，请返回 "kind": "snapshot" 且 "positions": []。
2. 买入方向统一填 "buy"，卖出方向统一填 "sell"；股票简称尽量保持准确中文，避免错别字。
3. 严禁把行情页里的“逐笔成交手数（如 4手、38手）”当成本人成交股数；A股账户成交回报通常带有“成交提醒/委托方向/成交价格/成交数量/已成”等字样且买入为 100 股整数倍。
4. 若截图中未清晰印出 6 位数字股票代码（如券商持仓总览页仅显示中文名称），`code` 字段必须填空字符串 ""，严禁凭记忆猜测或编造代码。
5. 只返回纯 JSON 对象。
""".strip()


def mark_feishu_event_seen(event_id: str) -> bool:
    """幂等去重飞书回调 event_id：首次见到返回 True，重复推送返回 False。"""
    eid = (event_id or "").strip()
    if not eid:
        return True
    with _EVENT_DEDUP_LOCK:
        if eid in _SEEN_EVENT_IDS:
            return False
        if len(_SEEN_EVENT_ORDER) == _SEEN_EVENT_ORDER.maxlen:
            oldest = _SEEN_EVENT_ORDER.popleft()
            _SEEN_EVENT_IDS.discard(oldest)
        _SEEN_EVENT_IDS.add(eid)
        _SEEN_EVENT_ORDER.append(eid)
        return True


def decrypt_feishu_encrypted_payload(encrypt_b64: str, encrypt_key: str) -> dict[str, Any]:
    """按飞书开放平台规范（SHA256(key) + AES-256-CBC + PKCS7）解密加密回调载荷。"""
    key_bytes = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    raw = base64.b64decode(encrypt_b64.strip())
    if len(raw) <= 16:
        raise ValueError("飞书加密消息长度非法")
    iv, ciphertext = raw[:16], raw[16:]

    plaintext_bytes: bytes | None = None
    try:
        from cryptography.hazmat.primitives import padding as sym_padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        decryptor = Cipher(algorithms.AES(key_bytes), modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        plaintext_bytes = unpadder.update(padded) + unpadder.finalize()
    except ImportError:
        # 零额外依赖兜底：使用系统内置 openssl 完成 AES-256-CBC 解密
        proc = subprocess.run(
            ["openssl", "enc", "-d", "-aes-256-cbc", "-K", key_bytes.hex(), "-iv", iv.hex()],
            input=ciphertext,
            capture_output=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"openssl 解密飞书事件失败: {proc.stderr.decode('utf-8', errors='ignore').strip()}")
        plaintext_bytes = proc.stdout

    parsed = json.loads(plaintext_bytes.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("解密后的飞书事件载荷不是 JSON 对象")
    return parsed


def unwrap_feishu_event_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """若飞书回调启用了加密模式（包含 encrypt 字段），自动解密还原明文事件字典。"""
    encrypted = payload.get("encrypt")
    if not encrypted or not isinstance(encrypted, str):
        return payload
    encrypt_key = os.getenv(FEISHU_ENCRYPT_KEY_ENV, "").strip()
    if not encrypt_key:
        raise PermissionError(
            "收到飞书加密回调（encrypt），但服务端未配置 STOCK_LAB_FEISHU_ENCRYPT_KEY；"
            "请在飞书开放平台清空 Encrypt Key 改用明文回调，或在 ByteFaaS 环境变量补充该密钥。"
        )
    return decrypt_feishu_encrypted_payload(encrypted, encrypt_key)


def verify_feishu_event_token(payload: dict[str, Any]) -> bool:
    """校验飞书事件回调 Verification Token（仅当环境变量配置了密钥时强制校验）。"""
    expected = os.getenv(FEISHU_VERIFICATION_TOKEN_ENV, "").strip()
    if not expected:
        return True
    header_token = str((payload.get("header") or {}).get("token") or "").strip()
    body_token = str(payload.get("token") or "").strip()
    return (header_token == expected) or (body_token == expected)


def _load_bound_open_ids(config: AppConfig) -> dict[str, str]:
    """读取已绑定的飞书 open_id -> owner_email 映射（复用持仓持久化表，重启不丢失）。"""
    mapping: dict[str, str] = {}
    env_raw = os.getenv(FEISHU_ALLOWED_OPEN_IDS_ENV, "").strip()
    for item in env_raw.split(","):
        oid = item.strip()
        if oid:
            mapping[oid] = DEFAULT_PORTFOLIO_OWNER
    stored = load_live_portfolio(config, owner_email=FEISHU_BINDING_STORE_OWNER)
    if isinstance(stored, dict):
        saved_map = stored.get("open_id_map")
        if isinstance(saved_map, dict):
            for k, v in saved_map.items():
                if isinstance(k, str) and k.strip():
                    mapping[k.strip()] = str(v or DEFAULT_PORTFOLIO_OWNER).strip()
    return mapping


def bind_feishu_open_id(config: AppConfig, open_id: str, owner_email: str = DEFAULT_PORTFOLIO_OWNER) -> None:
    """将通过私有密钥认证的飞书 open_id 永久绑定为实盘持仓账本主人。"""
    oid = (open_id or "").strip()
    if not oid:
        return
    stored = load_live_portfolio(config, owner_email=FEISHU_BINDING_STORE_OWNER) or {}
    open_id_map = dict(stored.get("open_id_map") or {})
    open_id_map[oid] = owner_email
    state = {
        "owner_id": FEISHU_BINDING_STORE_OWNER,
        "updated_at": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
        "open_id_map": open_id_map,
    }
    save_live_portfolio(config, state, owner_email=FEISHU_BINDING_STORE_OWNER)


def resolve_authorized_owner(config: AppConfig, open_id: str | None) -> str | None:
    """判断飞书发送者 open_id 是否已授权操作私人实盘持仓账本。"""
    oid = (open_id or "").strip()
    if not oid:
        return None
    mapping = _load_bound_open_ids(config)
    return mapping.get(oid)


def _detect_image_mime(image_bytes: bytes) -> str:
    """根据图片文件头魔数识别 MIME 类型，默认按 PNG 处理。"""
    if image_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _to_float_or_none(value: Any) -> float | None:
    """安全转换数字字符串为浮点数（支持“万/亿”单位换算与负成本），无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    multiplier = 1.0
    if "亿" in text:
        multiplier = 1e8
    elif "万" in text:
        multiplier = 1e4
    cleaned = re.sub(r"[,，元股万亿%￥¥\s]+", "", text)
    if not cleaned:
        return None
    try:
        return float(cleaned) * multiplier
    except ValueError:
        return None


def _to_int_or_none(value: Any) -> int | None:
    """安全转换股数字段为整数。"""
    num = _to_float_or_none(value)
    if num is None:
        return None
    return int(round(num))


def _parse_vision_json_payload(content: str) -> dict[str, Any]:
    """宽容解析视觉模型返回的 JSON：兼容 Markdown 代码块、对象外包单元素列表或直接返回成交数组。"""
    cleaned = (content or "").strip()
    m_fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if m_fence:
        cleaned = m_fence.group(1).strip()
    try:
        loaded = json.loads(cleaned)
    except json.JSONDecodeError:
        return parse_generated_json(content)

    if isinstance(loaded, dict):
        return loaded
    if isinstance(loaded, list) and loaded:
        # 情况 1：模型在最外层多套了一层 [{ "kind": ..., ... }]
        if isinstance(loaded[0], dict) and "kind" in loaded[0]:
            if len(loaded) == 1:
                return loaded[0]
            # 多段 trade 对象合并
            merged_trades: list[dict[str, Any]] = []
            for elem in loaded:
                if isinstance(elem, dict) and isinstance(elem.get("trades"), list):
                    merged_trades.extend(t for t in elem["trades"] if isinstance(t, dict))
            if merged_trades:
                return {"kind": "trade", "trades": merged_trades}
            return loaded[0]
        # 情况 2：模型直接返回成交条目数组 [{ "side": ..., "code": ... }]
        if isinstance(loaded[0], dict) and ("side" in loaded[0] or "shares" in loaded[0]):
            return {"kind": "trade", "trades": [x for x in loaded if isinstance(x, dict)]}
    raise RuntimeError(f"视觉模型返回的 JSON 结构无法识别: {cleaned[:200]}")


def analyze_portfolio_image_with_zhipu(
    image_bytes: bytes,
    config: AppConfig,
    *,
    model: str | None = None,
) -> dict[str, Any]:
    """调用智谱视觉模型（默认 glm-4v-flash）识别券商成交或持仓截图并返回结构化 JSON。已停用外部大模型直连。"""
    del image_bytes, config, model
    raise RuntimeError("已停用外部大模型截图识别，请直接发送文字报单（如：买入 许继电气 500股 27.1）。")


def format_portfolio_summary_text(state: dict[str, Any] | None) -> str:
    """将云端实盘持仓账本格式化为清晰易读的飞书回执摘要。"""
    if not state:
        return "当前云端尚未记录任何持仓。"
    total = state.get("total_assets")
    cash = state.get("available_cash")
    ratio = state.get("position_ratio_pct")
    positions = state.get("positions") or []

    header_parts: list[str] = []
    if total is not None:
        header_parts.append(f"总资产 {float(total):,.2f}")
    if cash is not None:
        header_parts.append(f"可用现金 {float(cash):,.2f}")
    if ratio is not None:
        header_parts.append(f"仓位 {float(ratio):.1f}%")
    lines = ["📊 当前云端持仓（" + (" | ".join(header_parts) if header_parts else "已更新") + "）："]
    if not positions:
        lines.append("- 空仓（0 只持仓）")
    else:
        for pos in positions:
            code = str(pos.get("code") or "").zfill(6)
            name = str(pos.get("name") or code)
            shares = int(pos.get("shares") or 0)
            cost = pos.get("cost_price")
            mv = pos.get("market_value")
            cost_str = f"成本 {float(cost):.3f}" if cost is not None else "成本待校准"
            pct_str = ""
            if mv is not None and total and float(total) > 0:
                p_ratio = float(mv) / float(total) * 100.0
                warn = " ⚠️超15%红线" if p_ratio > 15.5 else ""
                pct_str = f"｜占比 {p_ratio:.1f}%{warn}"
            lines.append(f"- {name}({code})：{shares} 股｜{cost_str}{pct_str}")
    lines.append(f"更新时间：{state.get('updated_at') or '-'}")
    return "\n".join(lines)


def _resolve_canonical_code_and_name(
    raw_code: str,
    raw_name: str,
    *,
    existing_positions: list[dict[str, Any]] | None = None,
) -> tuple[str, str] | None:
    """以权威中文简称反查结果优先纠偏 6 位股票代码，彻底防止视觉模型在无代码截图上凭记忆幻觉编造假代码。"""
    cleaned_code = re.sub(r"\D+", "", str(raw_code or ""))
    candidate_code = cleaned_code.zfill(6) if len(cleaned_code) == 6 else ""
    cleaned_name = str(raw_name or "").strip()

    # 只要视觉识别出了中文股票简称，始终优先按权威简称反查真实 6 位代码（自动纠偏如 众生药业->002317 / 华明装备->002270）
    if cleaned_name and not re.fullmatch(r"\d{6}", cleaned_name):
        resolved = lookup_stock_code_by_name(cleaned_name, existing_positions=existing_positions)
        if resolved:
            auth_code, auth_name = resolved
            return auth_code, (cleaned_name or auth_name)

    if candidate_code:
        return candidate_code, (cleaned_name or candidate_code)
    return None


def apply_vision_result_to_portfolio(
    config: AppConfig,
    parsed: dict[str, Any],
    *,
    owner_email: str = DEFAULT_PORTFOLIO_OWNER,
    now: datetime | None = None,
) -> dict[str, Any]:
    """将视觉模型解析出的成交或持仓快照结构落盘到云端实盘账本，并返回回执文案。"""
    kind = str(parsed.get("kind") or "unknown").strip().lower()
    existing_state = load_live_portfolio(config, owner_email=owner_email) or {}
    existing_positions = existing_state.get("positions") or []

    if kind == "trade":
        raw_trades = parsed.get("trades") or []
        if not isinstance(raw_trades, list) or not raw_trades:
            return {"ok": False, "reply": "⚠️ 识别为成交通知，但未提取到有效成交明细，请重新截图或发文字报单（如：买入 许继电气 500股 27.1）。"}

        applied_lines: list[str] = []
        skipped_lines: list[str] = []
        latest_portfolio = existing_state
        for item in raw_trades:
            if not isinstance(item, dict):
                continue
            side_raw = str(item.get("side") or "").strip().lower()
            side = "buy" if side_raw in ("buy", "买入", "买", "证券买入") else ("sell" if side_raw in ("sell", "卖出", "卖", "证券卖出") else "")
            price = _to_float_or_none(item.get("price"))
            shares = _to_int_or_none(item.get("shares"))
            raw_code = re.sub(r"\D+", "", str(item.get("code") or ""))
            raw_name = str(item.get("name") or "").strip()
            if not side or not price or price <= 0 or not shares or shares <= 0:
                continue
            # A 股买入必须至少 100 股且为 100 整数倍，防止行情逐笔“手数”被误当成本人成交
            if side == "buy" and (shares < 100 or shares % 100 != 0):
                skipped_lines.append(f"疑似非本人成交（A股买入股数异常：{shares} 股），已拦截")
                continue

            resolved_pair = _resolve_canonical_code_and_name(
                raw_code,
                raw_name,
                existing_positions=existing_positions,
            )
            if not resolved_pair:
                skipped_lines.append(f"无法确认股票代码：{raw_name or '未知'}")
                continue
            code, name = resolved_pair

            # A 股卖出若低于 100 股（碎股），仅在当前持仓确实持有该股且存在零股/等额持仓时放行，拦截盘口“4手”类噪音
            if side == "sell" and shares < 100:
                matched_pos = next(
                    (p for p in existing_positions if str(p.get("code") or "").zfill(6) == code),
                    None,
                )
                held_shares = int(matched_pos.get("shares") or 0) if isinstance(matched_pos, dict) else 0
                if held_shares <= 0 or (held_shares % 100 == 0 and held_shares != shares):
                    skipped_lines.append(f"疑似行情逐笔盘口（卖出 {shares} 股与当前持仓不符），已拦截")
                    continue

            current_dt = now or datetime.now(SHANGHAI_TZ)
            trade_time = str(item.get("trade_time") or "").strip() or current_dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
            event = ParsedTradeEvent(
                event_id=_build_trade_event_id(trade_time, side, code, price, shares),
                side=side,
                code=code,
                name=name or code,
                price=round(price, 4),
                shares=shares,
                trade_time=trade_time,
                fill_type="全部",
                source_package="feishu_image_bot",
                raw_text=f"飞书截图识别: {side} {name}({code}) {shares}股 @ {price}",
            )
            res = apply_trade_event(config, event, owner_email=owner_email, now=now)
            latest_portfolio = res["portfolio"]
            existing_positions = latest_portfolio.get("positions") or []
            side_cn = "买入" if side == "buy" else "卖出"
            if res["duplicate"]:
                skipped_lines.append(f"{side_cn} {name}({code}) {shares}股 @ {price:.3f}（重复已跳过）")
            else:
                applied_lines.append(f"{side_cn} {name}({code}) {shares}股 @ {price:.3f}")

        if not applied_lines and not skipped_lines:
            return {"ok": False, "reply": "⚠️ 截图未提取到完整的买卖方向/价格/股数，建议直接发一句文字：买入 股票名 股数 价格"}

        reply_parts: list[str] = []
        if applied_lines:
            reply_parts.append("✅ 飞书截图成交已同步上云：\n" + "\n".join(f"- {line}" for line in applied_lines))
        if skipped_lines:
            reply_parts.append("ℹ️ 跳过条目：\n" + "\n".join(f"- {line}" for line in skipped_lines))
        reply_parts.append("")
        reply_parts.append(format_portfolio_summary_text(latest_portfolio))
        return {"ok": bool(applied_lines), "kind": "trade", "portfolio": latest_portfolio, "reply": "\n".join(reply_parts)}

    if kind == "snapshot":
        raw_positions = parsed.get("positions") or []
        cleaned_positions: list[dict[str, Any]] = []
        for item in raw_positions:
            if not isinstance(item, dict):
                continue
            shares = _to_int_or_none(item.get("shares")) or 0
            if shares <= 0:
                continue
            raw_code = re.sub(r"\D+", "", str(item.get("code") or ""))
            raw_name = str(item.get("name") or "").strip()
            resolved_pair = _resolve_canonical_code_and_name(
                raw_code,
                raw_name,
                existing_positions=existing_positions,
            )
            if not resolved_pair:
                continue
            code, name = resolved_pair
            avail = _to_int_or_none(item.get("available_shares"))
            cleaned_positions.append(
                {
                    "code": code,
                    "name": name or code,
                    "shares": shares,
                    "available_shares": avail if avail is not None else shares,
                    "cost_price": _to_float_or_none(item.get("cost_price")),
                    "last_price": _to_float_or_none(item.get("last_price")),
                    "market_value": _to_float_or_none(item.get("market_value")),
                }
            )
        total_assets = _to_float_or_none(parsed.get("total_assets"))
        available_cash = _to_float_or_none(parsed.get("available_cash"))
        market_value = _to_float_or_none(parsed.get("market_value"))
        if not cleaned_positions and total_assets is None and available_cash is None:
            return {"ok": False, "reply": "⚠️ 识别为持仓页，但未提取到有效持仓股或资金数字，请确认截图清晰完整。"}

        snapshot_payload = {
            "broker": str(parsed.get("broker") or "中信建投证券"),
            "source": "feishu_image_snapshot",
            "total_assets": total_assets,
            "available_cash": available_cash,
            "market_value": market_value,
            "positions": cleaned_positions,
        }
        latest_portfolio = apply_portfolio_snapshot(config, snapshot_payload, owner_email=owner_email, now=now)
        reply = "✅ 飞书持仓总览截图已全量校准上云：\n\n" + format_portfolio_summary_text(latest_portfolio)
        return {"ok": True, "kind": "snapshot", "portfolio": latest_portfolio, "reply": reply}

    reason = str(parsed.get("reason") or "未检测到券商成交回报或持仓总览画面").strip()
    return {
        "ok": False,
        "kind": "unknown",
        "reply": f"⚠️ 这张图未识别为有效成交/持仓截图（{reason}）。\n你也可以直接发文字同步，例如：\n• 买入 许继电气 500股 27.1\n• 卖出 众生药业 1000股 20.68\n• 持仓（查看当前云端账本）",
    }


def _extract_image_keys_from_message(msg_type: str, content_dict: dict[str, Any]) -> list[str]:
    """从飞书 image 或富文本 post 消息中提取全部 image_key。"""
    keys: list[str] = []
    if msg_type == "image":
        k = str(content_dict.get("image_key") or "").strip()
        if k:
            keys.append(k)
        return keys
    if msg_type == "post":
        for block in content_dict.get("content") or []:
            if not isinstance(block, list):
                continue
            for node in block:
                if isinstance(node, dict) and node.get("tag") == "img":
                    k = str(node.get("image_key") or "").strip()
                    if k:
                        keys.append(k)
    return keys


def _extract_plain_text_from_message(msg_type: str, content_dict: dict[str, Any]) -> str:
    """从飞书 text 或富文本 post 消息中提取纯文本内容。"""
    if msg_type == "text":
        return str(content_dict.get("text") or "").strip()
    if msg_type == "post":
        lines: list[str] = []
        title = str(content_dict.get("title") or "").strip()
        if title:
            lines.append(title)
        for block in content_dict.get("content") or []:
            if not isinstance(block, list):
                continue
            parts = [str(node.get("text") or "") for node in block if isinstance(node, dict) and node.get("tag") == "text"]
            line = "".join(parts).strip()
            if line:
                lines.append(line)
        return "\n".join(lines).strip()
    return ""


def _send_bot_reply(config: AppConfig, message_id: str, reply_text: str, *, fallback_email: str | None = None) -> None:
    """优先使用飞书消息回复接口回执，失败时兜底按邮箱发私信。"""
    try:
        token = tenant_access_token(config.feishu_app_id, config.feishu_app_secret or "", timeout=8.0)
        ok = reply_feishu_text_message(message_id, reply_text, token, timeout=8.0)
        if not ok and fallback_email:
            send_feishu_tip(reply_text, fallback_email, config=config, timeout=8.0)
    except Exception as exc:
        LOGGER.warning("飞书持仓机器人回复失败: %s", exc)


def handle_feishu_message_event(config: AppConfig, payload: dict[str, Any]) -> dict[str, Any]:
    """处理飞书 im.message.receive_v1 回调：完成权限校验、文本/截图识别、云端持仓更新与即时回执。"""
    event = payload.get("event") or {}
    sender = event.get("sender") or {}
    if str(sender.get("sender_type") or "") == "app":
        return {"handled": False, "reason": "ignore_bot_self_message"}

    sender_id = sender.get("sender_id") or {}
    open_id = str(sender_id.get("open_id") or "").strip()
    message = event.get("message") or {}
    chat_type = str(message.get("chat_type") or "").strip().lower()
    # 严禁在任何群聊中响应或刷屏：仅处理用户与机器人的单聊（p2p）私信！
    if chat_type != "p2p":
        return {"handled": False, "reason": f"ignore_non_p2p_chat:{chat_type or 'unknown'}"}

    message_id = str(message.get("message_id") or "").strip()
    msg_type = str(message.get("message_type") or "").strip().lower()
    raw_content = str(message.get("content") or "{}")
    try:
        content_dict = json.loads(raw_content)
        if not isinstance(content_dict, dict):
            content_dict = {}
    except json.JSONDecodeError:
        content_dict = {}

    plain_text = _extract_plain_text_from_message(msg_type, content_dict)
    # 去掉飞书群/私聊里可能自动附带的 @_user_1 占位符
    plain_text = re.sub(r"@_user_\d+\s*", "", plain_text).strip()

    # 1. 支持本人通过私有密钥自助绑定 open_id（无需手动查 open_id 改环境变量）
    m_bind = re.match(r"^(?:绑定|bind)\s+(\S+)$", plain_text, re.IGNORECASE)
    if m_bind:
        provided_token = m_bind.group(1).strip()
        if verify_portfolio_webhook_token(provided_token) and open_id:
            bind_feishu_open_id(config, open_id, DEFAULT_PORTFOLIO_OWNER)
            reply = (
                "✅ 飞书持仓同步机器人绑定成功！\n\n"
                "以后你随时发下面任意一种文字消息给我，云端持仓都会秒同步：\n"
                "1️⃣ 发【文字报单】如：买入 许继电气 500股 27.1 / 卖出 众生药业 1000股 20.68\n"
                "2️⃣ 直接粘贴【微信成交提醒卡片文字】→ 自动增量记账\n"
                "3️⃣ 发「持仓」→ 立即查看当前云端实盘账本"
            )
            _send_bot_reply(config, message_id, reply)
            return {"handled": True, "action": "bind_success", "open_id": open_id}
        _send_bot_reply(config, message_id, "❌ 私有密钥校验失败，请核对 .env 中的 STOCK_LAB_PORTFOLIO_WEBHOOK_TOKEN 后重试。")
        return {"handled": False, "action": "bind_failed"}

    # 2. 严格白名单鉴权：仅允许已绑定的本人 open_id 修改账本；未授权普通私聊静默忽略，不乱回复打扰他人
    owner_email = resolve_authorized_owner(config, open_id)
    if not owner_email:
        return {"handled": False, "reason": "unauthorized_open_id_silent"}

    # 3. 查持仓 / 帮助快捷指令
    if plain_text in ("持仓", "查持仓", "账本", "我的持仓", "portfolio"):
        state = load_live_portfolio(config, owner_email=owner_email)
        reply = format_portfolio_summary_text(state)
        _send_bot_reply(config, message_id, reply)
        return {"handled": True, "action": "query_portfolio"}

    if plain_text.lower() in ("帮助", "help", "?", "？"):
        reply = (
            "📘 飞书持仓云同步用法（仅文字模式，已停用截图大模型识别）：\n"
            "• 直接发文字（或粘贴微信成交文字）：\n"
            "  例：买入 许继电气 500股 27.1\n"
            "  例：卖出 众生药业 1000股 20.68\n"
            "• 发「持仓」→ 查看当前云端实盘持仓"
        )
        _send_bot_reply(config, message_id, reply)
        return {"handled": True, "action": "help"}

    # 4. 图片消息（支持纯图片 image 或富文本内嵌多张图片 post）
    image_keys = _extract_image_keys_from_message(msg_type, content_dict)
    if image_keys:
        _send_bot_reply(
            config,
            message_id,
            "⚠️ 已停用大模型截图识别，请直接发送文字报单（或粘贴微信成交提醒文字）：\n"
            "• 买入 许继电气 500股 27.1\n"
            "• 卖出 众生药业 1000股 20.68\n"
            "• 持仓（查看当前云端账本）",
        )
        return {"handled": False, "action": "image_disabled", "image_count": len(image_keys)}

    # 5. 文字成交通知 / 口语报单
    if plain_text:
        existing_state = load_live_portfolio(config, owner_email=owner_email) or {}
        trade_event = parse_trade_notification(
            plain_text,
            package="feishu_text_bot",
            existing_positions=existing_state.get("positions") or [],
        )
        if trade_event is not None:
            res = apply_trade_event(config, trade_event, owner_email=owner_email)
            side_cn = "买入" if trade_event.side == "buy" else "卖出"
            prefix = (
                f"ℹ️ 重复成交通知已跳过：{side_cn} {trade_event.name}({trade_event.code}) {trade_event.shares}股 @ {trade_event.price:.3f}"
                if res["duplicate"]
                else f"✅ 文字成交已同步上云：{side_cn} {trade_event.name}({trade_event.code}) {trade_event.shares}股 @ {trade_event.price:.3f}"
            )
            reply = prefix + "\n\n" + format_portfolio_summary_text(res["portfolio"])
            _send_bot_reply(config, message_id, reply)
            return {"handled": True, "action": "text_trade", "duplicate": res["duplicate"]}

    _send_bot_reply(
        config,
        message_id,
        "未识别到成交/持仓指令。请直接发文字报单（或粘贴微信成交文字）：\n• 买入 许继电气 500股 27.1\n• 卖出 众生药业 1000股 20.68\n• 持仓",
    )
    return {"handled": False, "action": "unrecognized"}


def dispatch_feishu_event_async(config: AppConfig, payload: dict[str, Any]) -> dict[str, Any]:
    """飞书事件入口：支持明文与 AES 加密回调，同步处理 URL 挑战握手，异步后台线程处理消息事件确保 3 秒内返回 HTTP 200。"""
    unwrapped = unwrap_feishu_event_payload(payload)
    if not verify_feishu_event_token(unwrapped):
        raise PermissionError("飞书事件 Verification Token 校验失败。")

    # 飞书后台配置回调地址时的 url_verification 挑战握手
    if unwrapped.get("type") == "url_verification" or ("challenge" in unwrapped and "event" not in unwrapped):
        return {"challenge": str(unwrapped.get("challenge") or "")}

    header = unwrapped.get("header") or {}
    event_id = str(header.get("event_id") or unwrapped.get("uuid") or "").strip()
    event_type = str(header.get("event_type") or (unwrapped.get("event") or {}).get("type") or "").strip()

    if event_type != "im.message.receive_v1":
        return {"code": 0, "msg": "ignored_event_type"}

    if not mark_feishu_event_seen(event_id):
        return {"code": 0, "msg": "duplicate_event_ignored"}

    worker = threading.Thread(
        target=handle_feishu_message_event,
        args=(config, unwrapped),
        daemon=True,
        name=f"feishu-portfolio-{event_id[:8] or 'msg'}",
    )
    worker.start()
    return {"code": 0, "msg": "accepted"}
