"""Open-Core 接口桩：盘中实时卖出信号引擎属于私有策略模块，公开仓库仅保留空实现以保障底座可启动。"""

from __future__ import annotations

from typing import Any

from app.config import AppConfig


def schedule_realtime_sell_signal_check(
    config: AppConfig,
    quote_payload: dict[str, Any],
    user_email: str | None = None,
) -> bool:
    """触发异步实时卖出信号检测的开源空实现（私有策略未挂载时直接返回 False）。"""
    _ = (config, quote_payload, user_email)
    return False


def process_realtime_sell_signals(*args: Any, **kwargs: Any) -> list[Any]:
    """同步处理实时卖出信号的开源空实现（始终返回空列表）。"""
    _ = (args, kwargs)
    return []
