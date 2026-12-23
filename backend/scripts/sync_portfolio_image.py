from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import sys
import urllib.request

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import CONFIG
from app.services.feishu_portfolio_bot import analyze_portfolio_image_with_zhipu, apply_vision_result_to_portfolio
from app.services.live_portfolio import DEFAULT_PORTFOLIO_OWNER, PORTFOLIO_WEBHOOK_TOKEN_ENV

DEFAULT_API_BASE = (os.getenv("STOCK_LAB_PORTFOLIO_API_BASE_URL") or "").strip()


def sync_image_via_remote_api(
    image_path: Path,
    *,
    api_base: str = DEFAULT_API_BASE,
    owner_email: str = DEFAULT_PORTFOLIO_OWNER,
    timeout: float = 45.0,
) -> dict[str, object]:
    """将本地券商成交/持仓截图以 Base64 上传至线上私有接口 `/api/portfolio/sync-image` 完成识别并同步云端账本。"""
    if not api_base.strip():
        raise RuntimeError("缺少环境变量 STOCK_LAB_PORTFOLIO_API_BASE_URL，请检查项目 .env 文件。")
    token = os.getenv(PORTFOLIO_WEBHOOK_TOKEN_ENV, "").strip()
    if not token:
        raise RuntimeError(f"缺少环境变量 {PORTFOLIO_WEBHOOK_TOKEN_ENV}，请检查项目 .env 文件。")
    raw_bytes = image_path.read_bytes()
    payload = {
        "owner_email": owner_email,
        "image_base64": base64.b64encode(raw_bytes).decode("ascii"),
    }
    url = f"{api_base.rstrip('/')}/api/portfolio/sync-image"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Portfolio-Token": token,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    """命令行入口：已停用外部大模型截图识别，提示改用飞书文字报单同步持仓。"""
    print(
        json.dumps(
            {"error": "已停用外部大模型截图识别，请直接通过飞书文字报单（如：买入 许继电气 500股 27.1）同步持仓。"},
            ensure_ascii=False,
        )
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
