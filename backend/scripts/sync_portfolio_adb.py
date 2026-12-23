#!/usr/bin/env python3
"""通过只读 ADB XML 节点解析，将手机同花顺（中信建投）最新持仓与挂单全量同步至本地账本与可选后端接口。"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import AppConfig
from app.services.live_portfolio import (
    DEFAULT_PORTFOLIO_OWNER,
    PORTFOLIO_WEBHOOK_TOKEN_ENV,
    apply_portfolio_snapshot,
    load_live_portfolio,
)
from app.services.stock_quotes import SHANGHAI_TZ

THS_PACKAGE = "com.hexin.plat.android"
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_NUM_RE = re.compile(r"^-?[\d,]+(?:\.\d+)?%?$")


def _run_adb(args: list[str], device: str | None = None, timeout: float = 15.0) -> str:
    """执行只读 ADB 命令并返回标准输出。"""
    cmd = ["adb"]
    if device:
        cmd.extend(["-s", device])
    cmd.extend(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ADB 命令失败 ({' '.join(cmd)}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def detect_adb_device(preferred: str | None = None) -> str:
    """自动检测已连接的可用 USB 或无线 ADB 设备序列号。"""
    if preferred:
        return preferred
    out = _run_adb(["devices"])
    for line in out.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            return parts[0]
    raise RuntimeError("未检测到已授权的 ADB 设备，请连接数据线或先通过 adb connect 连接无线调试。")


def enable_wireless_adb(device: str) -> str:
    """为已通过 USB 连接的安卓设备开启 TCP 5555 无线调试并返回手机局域网 IP。"""
    _run_adb(["tcpip", "5555"], device=device)
    route = _run_adb(["shell", "ip", "route"], device=device)
    match = re.search(r"src\s+(\d+\.\d+\.\d+\.\d+)", route)
    ip_addr = match.group(1) if match else ""
    return ip_addr


def _parse_bounds(raw: str | None) -> tuple[int, int, int, int] | None:
    """解析 uiautomator bounds 字符串 [x1,y1][x2,y2] 为整型四元组。"""
    if not raw:
        return None
    m = _BOUNDS_RE.match(raw.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def _dump_ui_nodes(device: str) -> list[dict[str, Any]]:
    """导出当前屏幕 UIAutomator 节点树并提取所有带文本或描述的可视元素。"""
    remote_path = "/sdcard/stock_lab_ui_sync.xml"
    _run_adb(["shell", "uiautomator", "dump", remote_path], device=device)
    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
        local_path = Path(tmp.name)
    try:
        _run_adb(["pull", remote_path, str(local_path)], device=device)
        tree = ET.parse(local_path)
    finally:
        local_path.unlink(missing_ok=True)

    nodes: list[dict[str, Any]] = []
    for elem in tree.iter("node"):
        text = (elem.attrib.get("text") or "").strip()
        desc = (elem.attrib.get("content-desc") or "").strip()
        bounds = _parse_bounds(elem.attrib.get("bounds"))
        if not bounds or (not text and not desc):
            continue
        x1, y1, x2, y2 = bounds
        nodes.append({
            "text": text,
            "desc": desc,
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "cx": (x1 + x2) // 2,
            "cy": (y1 + y2) // 2,
        })
    return nodes


def _tap_node(device: str, node: dict[str, Any], wait_seconds: float = 1.5) -> None:
    """点击指定安全导航节点并等待页面渲染完成。"""
    _run_adb(["shell", "input", "tap", str(node["cx"]), str(node["cy"])], device=device)
    time.sleep(wait_seconds)


def _find_node(nodes: list[dict[str, Any]], text: str, *, min_y: int = 0, max_y: int = 10000) -> dict[str, Any] | None:
    """按精确文本与纵坐标范围查找单个 UI 节点。"""
    for node in nodes:
        if node["text"] == text and min_y <= node["cy"] <= max_y:
            return node
    return None


def _parse_float(raw: str | None) -> float | None:
    """将带逗号或百分号的数字文本转为浮点数。"""
    if not raw:
        return None
    cleaned = raw.replace(",", "").replace("%", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _resolve_stock_code(name: str, known_map: dict[str, str]) -> str:
    """根据股票中文简称解析 6 位 A 股代码（优先命中已有持仓映射，其次查腾讯证券搜索）。"""
    normalized_name = re.sub(r"\s+", "", name).strip()
    if normalized_name in known_map:
        return known_map[normalized_name]
    try:
        query = urllib.parse.quote(normalized_name)
        url = f"https://smartbox.gtimg.cn/s3/?v=2&q={query}&t=gp"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        # 返回形如 v_hint="sz~001309~德明利~dml~GP-A^..."
        match = re.search(r'"([^"]+)"', raw)
        if match:
            for item in match.group(1).split("^"):
                parts = item.split("~")
                if len(parts) >= 3 and parts[0] in {"sh", "sz", "bj"} and re.fullmatch(r"\d{6}", parts[1]):
                    candidate_name = re.sub(r"\s+", "", parts[2])
                    if candidate_name == normalized_name:
                        return parts[1]
            # 若未精确重名，取第一条合法 A 股代码。
            for item in match.group(1).split("^"):
                parts = item.split("~")
                if len(parts) >= 3 and parts[0] in {"sh", "sz", "bj"} and re.fullmatch(r"\d{6}", parts[1]):
                    return parts[1]
    except Exception:
        pass
    return ""


def parse_ths_holdings_xml(nodes: list[dict[str, Any]], known_map: dict[str, str]) -> dict[str, Any]:
    """从同花顺「交易 -> 持仓」页面的 UIAutomator 节点中精确解析总资产、可用资金与每只持仓股。"""
    def value_below(label_text: str) -> float | None:
        label = _find_node(nodes, label_text, min_y=400, max_y=950)
        if not label:
            return None
        candidates = [
            n for n in nodes
            if n["y1"] >= label["y2"] - 5
            and n["y1"] <= label["y2"] + 120
            and abs(n["x1"] - label["x1"]) <= 60
            and _NUM_RE.match(n["text"])
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda item: item["y1"])
        return _parse_float(candidates[0]["text"])

    broker = "中信建投证券"
    for n in nodes:
        if n["cy"] < 260 and ("证券" in n["text"]):
            broker = n["text"]
            break

    pos_ratio = None
    for n in nodes:
        m = re.search(r"仓位\s*([\d.]+)%", n["text"])
        if m:
            pos_ratio = float(m.group(1))
            break

    total_assets = value_below("总资产")
    market_value = value_below("总市值")
    available_cash = value_below("可用")

    header_node = _find_node(nodes, "持仓/可用", min_y=900, max_y=1400)
    footer_candidates = [
        n["y1"] for n in nodes
        if n["text"] in {"查看已清仓股票", "持仓管理", "批量买入", "持仓资讯"}
    ]
    start_y = (header_node["y2"] + 5) if header_node else 1205
    end_y = min(footer_candidates) if footer_candidates else 1950

    row_nodes = [
        n for n in nodes
        if start_y <= n["y1"] < end_y and n["text"]
    ]
    # 按行分组：同花顺每只持仓股由上下两小行（共约 120px）组成，按左侧股票名称节点作为每行锚点。
    name_anchors = [
        n for n in row_nodes
        if n["x1"] < 200 and not _NUM_RE.match(n["text"]) and any("\u4e00" <= ch <= "\u9fff" for ch in n["text"])
    ]
    name_anchors.sort(key=lambda item: item["y1"])

    positions: list[dict[str, Any]] = []
    for idx, anchor in enumerate(name_anchors):
        row_top = anchor["y1"] - 12
        row_bottom = name_anchors[idx + 1]["y1"] - 12 if idx + 1 < len(name_anchors) else min(end_y, anchor["y1"] + 165)
        cells = [n for n in row_nodes if row_top <= n["y1"] < row_bottom]
        col1 = sorted([n for n in cells if n["x1"] < 250], key=lambda item: item["y1"])
        col3 = sorted([n for n in cells if 500 <= n["x1"] < 775 and _NUM_RE.match(n["text"])], key=lambda item: item["y1"])
        col4 = sorted([n for n in cells if n["x1"] >= 775 and _NUM_RE.match(n["text"])], key=lambda item: item["y1"])

        name = anchor["text"].strip()
        mv = _parse_float(col1[1]["text"]) if len(col1) >= 2 else None
        shares = int(round(_parse_float(col3[0]["text"]) or 0)) if len(col3) >= 1 else 0
        avail = int(round(_parse_float(col3[1]["text"]) or 0)) if len(col3) >= 2 else 0
        cost = _parse_float(col4[0]["text"]) if len(col4) >= 1 else None
        last_px = _parse_float(col4[1]["text"]) if len(col4) >= 2 else None
        if shares <= 0:
            continue
        code = _resolve_stock_code(name, known_map)
        positions.append({
            "code": code,
            "name": name,
            "shares": shares,
            "available_shares": avail,
            "cost_price": cost,
            "last_price": last_px,
            "market_value": mv,
        })

    return {
        "broker": broker,
        "source": "adb_snapshot",
        "updated_at": datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds"),
        "total_assets": total_assets,
        "available_cash": available_cash,
        "market_value": market_value,
        "position_ratio_pct": pos_ratio,
        "positions": positions,
    }


def parse_ths_pending_orders_xml(nodes: list[dict[str, Any]], known_map: dict[str, str]) -> list[dict[str, Any]]:
    """从同花顺「查询 -> 当日委托」页面解析当前仍在排队（已报/部成）的挂单。"""
    header = _find_node(nodes, "状态", min_y=350, max_y=750)
    start_y = (header["y2"] + 5) if header else 560
    end_candidates = [n["y1"] for n in nodes if n["text"] in {"添加笔记", "首页", "交易"}]
    end_y = min(end_candidates) if end_candidates else 2100

    body = [n for n in nodes if start_y <= n["y1"] < end_y and n["text"]]
    status_nodes = [n for n in body if n["x1"] >= 750 and n["text"] in {"已报", "部成"}]
    pending: list[dict[str, Any]] = []
    for st in status_nodes:
        row_top = st["y1"] - 100
        row_bottom = st["y2"] + 40
        row = [n for n in body if row_top <= n["y1"] <= row_bottom]
        left_texts = sorted([n for n in row if n["x1"] < 320], key=lambda item: item["y1"])
        mid_left = sorted([n for n in row if 320 <= n["x1"] < 620 and _NUM_RE.match(n["text"])], key=lambda item: item["y1"])
        mid_right = sorted([n for n in row if 620 <= n["x1"] < 800 and _NUM_RE.match(n["text"])], key=lambda item: item["y1"])
        right_texts = [n["text"] for n in row if n["x1"] >= 750]

        name = next((n["text"] for n in left_texts if any("\u4e00" <= ch <= "\u9fff" for ch in n["text"]) and n["text"] not in {"买", "卖"}), "")
        order_time = next((n["text"] for n in left_texts if re.match(r"\d{2}:\d{2}:\d{2}", n["text"])), "")
        side = "sell" if ("卖出" in right_texts or any(n["text"] == "卖" for n in left_texts)) else "buy"
        price = _parse_float(mid_left[0]["text"]) if mid_left else None
        shares = int(round(_parse_float(mid_right[0]["text"]) or 0)) if mid_right else 0
        if not name or shares <= 0:
            continue
        pending.append({
            "code": _resolve_stock_code(name, known_map),
            "name": name,
            "side": side,
            "price": price,
            "shares": shares,
            "status": st["text"],
            "order_time": order_time,
        })
    return pending


def is_device_locked(device: str) -> bool:
    """检测安卓设备当前是否处于锁屏状态，锁屏时直接拒绝执行避免误覆盖持仓账本。"""
    try:
        out = _run_adb(["shell", "dumpsys", "window"], device=device, timeout=8.0)
        if re.search(r"mDreamingLockscreen=true|isStatusBarKeyguard=true|mShowingLockscreen=true", out):
            return True
    except Exception:
        pass
    return False


def navigate_and_sync_ths(
    device: str,
    config: AppConfig,
    *,
    owner_email: str,
    with_orders: bool = True,
) -> dict[str, Any]:
    """只读导航至同花顺持仓与当日委托页，提取全量持仓快照并写入本地实时持仓账本。"""
    if is_device_locked(device):
        raise RuntimeError("手机当前处于锁屏状态，已跳过 ADB 同步（保留原有实时持仓账本不被覆盖）。")

    prev = load_live_portfolio(config, owner_email=owner_email) or {}
    known_map = {
        re.sub(r"\s+", "", str(pos.get("name") or "")): str(pos.get("code") or "").zfill(6)
        for pos in (prev.get("positions") or [])
        if isinstance(pos, dict) and pos.get("name") and pos.get("code")
    }

    _run_adb(["shell", "monkey", "-p", THS_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1"], device=device)
    time.sleep(2.2)
    nodes = _dump_ui_nodes(device)

    # 若尚未处于持仓页，先安全点击底部「交易」与顶部「持仓」标签（绝不触碰买入/卖出/撤单按钮）。
    if _find_node(nodes, "持仓股", min_y=900, max_y=1200) is None:
        trade_tab = _find_node(nodes, "交易", min_y=2100, max_y=2400)
        if trade_tab:
            _tap_node(device, trade_tab, wait_seconds=1.8)
            nodes = _dump_ui_nodes(device)
        hold_tab = _find_node(nodes, "持仓", min_y=240, max_y=420) or _find_node(nodes, "持仓", min_y=900, max_y=1200)
        if hold_tab and _find_node(nodes, "持仓股", min_y=900, max_y=1200) is None:
            _tap_node(device, hold_tab, wait_seconds=1.6)
            nodes = _dump_ui_nodes(device)

    if _find_node(nodes, "持仓股", min_y=900, max_y=1200) is None:
        raise RuntimeError("未能进入同花顺已登录「持仓」页（可能已锁屏或交易登录超时），已跳过写入以保护现有账本。")

    snapshot = parse_ths_holdings_xml(nodes, known_map)
    if snapshot.get("total_assets") is None and snapshot.get("available_cash") is None:
        raise RuntimeError("未解析到有效总资产或可用资金字段，已跳过写入以保护现有账本。")
    for pos in snapshot["positions"]:
        if pos.get("name") and pos.get("code"):
            known_map[re.sub(r"\s+", "", pos["name"])] = pos["code"]

    pending_orders: list[dict[str, Any]] = []
    if with_orders:
        query_tab = _find_node(nodes, "查询", min_y=240, max_y=420)
        if query_tab:
            _tap_node(device, query_tab, wait_seconds=1.3)
            q_nodes = _dump_ui_nodes(device)
            orders_btn = _find_node(q_nodes, "当日委托", min_y=350, max_y=800)
            if orders_btn:
                _tap_node(device, orders_btn, wait_seconds=1.4)
                o_nodes = _dump_ui_nodes(device)
                pending_orders = parse_ths_pending_orders_xml(o_nodes, known_map)
                _run_adb(["shell", "input", "keyevent", "4"], device=device)
                time.sleep(0.8)
            # 切回持仓页，保持手机界面整洁。
            hold_tab = _find_node(nodes, "持仓", min_y=240, max_y=420)
            if hold_tab:
                _tap_node(device, hold_tab, wait_seconds=0.8)

    snapshot["pending_orders"] = pending_orders
    return apply_portfolio_snapshot(config, snapshot, owner_email=owner_email)


def push_snapshot_to_api(api_url: str, snapshot: dict[str, Any], token: str, owner_email: str) -> dict[str, Any]:
    """将全量持仓快照通过私有密钥同步到远端或本地 stock-opportunity-lab 后端接口。"""
    endpoint = api_url.rstrip("/") + "/api/portfolio/snapshot"
    payload = {**snapshot, "owner_email": owner_email}
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Portfolio-Token": token,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    """CLI 入口：支持开启无线 ADB、执行同花顺全量只读持仓同步及可选远端 API 上报。"""
    parser = argparse.ArgumentParser(description="只读 ADB XML 持仓全量同步工具（中信建投 / 同花顺）")
    parser.add_argument("--device", default=None, help="指定 ADB 设备序列号或无线 IP:5555")
    parser.add_argument("--owner", default=DEFAULT_PORTFOLIO_OWNER, help="持仓归属白名单标识")
    parser.add_argument("--no-orders", action="store_true", help="跳过当日委托挂单抓取，仅同步持仓")
    parser.add_argument("--enable-wifi", action="store_true", help="为当前 USB 设备开启 5555 端口无线 ADB")
    parser.add_argument("--api-url", default=None, help="可选：同步推送至后端服务根地址（如 https://your-host）")
    args = parser.parse_args()

    device = detect_adb_device(args.device)
    if args.enable_wifi:
        ip_addr = enable_wireless_adb(device)
        print(json.dumps({"wireless_adb_enabled": True, "device": device, "connect_hint": f"adb connect {ip_addr}:5555" if ip_addr else "请在手机 WLAN 详情查看 IP 后执行 adb connect <IP>:5555"}, ensure_ascii=False, indent=2))
        return

    config = AppConfig()
    state = navigate_and_sync_ths(
        device,
        config,
        owner_email=args.owner,
        with_orders=not args.no_orders,
    )
    if args.api_url:
        token = os.getenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "").strip()
        if not token:
            raise RuntimeError(f"推送到远端 API 需先设置环境变量 {PORTFOLIO_WEBHOOK_TOKEN_ENV}")
        push_snapshot_to_api(args.api_url, state, token, args.owner)

    print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
