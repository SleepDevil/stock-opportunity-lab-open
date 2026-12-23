"""Open-Core 接口桩：隐形共振与超额收益归因属于私有策略模块，公开仓库仅保留兼容性接口。"""

from __future__ import annotations

from typing import Any

from app.config import AppConfig

MARKET_BENCHMARK_ETF_CODE = "512100"


def detect_true_sector(*args: Any, **kwargs: Any) -> tuple[str, str, float]:
    """识别股票真实驱动板块 ETF 的开源空实现（未挂载私有策略时返回空标签与 0 相关度）。"""
    _ = (args, kwargs)
    return "", "", 0.0


def load_sector_etf_returns(*args: Any, **kwargs: Any) -> dict[str, dict[str, float]]:
    """加载板块 ETF 历史收益映射的开源空实现（未挂载私有策略时返回空字典）。"""
    _ = (args, kwargs)
    return {}


def fetch_tencent_qfq_klines(*args: Any, **kwargs: Any) -> list[list[Any]]:
    """拉取腾讯前复权日 K 线的开源空实现（未挂载私有策略时返回空列表）。"""
    _ = (args, kwargs)
    return []


def build_stock_resonance_profile(
    config: AppConfig,
    symbol: str,
    *,
    name: str = "",
    trade_date: str | None = None,
    window: int = 10,
    **kwargs: Any,
) -> Any | None:
    """构建单只股票动态隐形共振画像的开源空实现（返回 None，由 API 层给出清晰提示）。"""
    _ = (config, symbol, name, trade_date, window, kwargs)
    return None
