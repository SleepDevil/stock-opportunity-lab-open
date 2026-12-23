"""实时卖出信号处理接口：默认返回空结果，供自定义风控与通知模块接入。"""

from __future__ import annotations

from typing import Any

from app.config import AppConfig


def schedule_realtime_sell_signal_check(
    config: AppConfig,
    quote_payload: dict[str, Any],
    user_email: str | None = None,
) -> bool:
    """触发异步实时卖出信号检测（默认未启用，返回 False）。"""
    _ = (config, quote_payload, user_email)
    return False


def process_realtime_sell_signals(*args: Any, **kwargs: Any) -> list[Any]:
    """同步处理实时卖出信号（默认未启用，返回空列表）。"""
    _ = (args, kwargs)
    return []
