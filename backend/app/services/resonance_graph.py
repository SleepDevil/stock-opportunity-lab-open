"""板块相关性与行情特征接口：提供基础兼容签名，供自定义分析模块接入。"""

from __future__ import annotations

from typing import Any

from app.config import AppConfig

MARKET_BENCHMARK_ETF_CODE = "512100"


def detect_true_sector(*args: Any, **kwargs: Any) -> tuple[str, str, float]:
    """识别股票关联板块 ETF（默认返回空标签与 0 相关度）。"""
    _ = (args, kwargs)
    return "", "", 0.0


def load_sector_etf_returns(*args: Any, **kwargs: Any) -> dict[str, dict[str, float]]:
    """加载板块 ETF 历史收益映射（默认返回空字典）。"""
    _ = (args, kwargs)
    return {}


def fetch_tencent_qfq_klines(*args: Any, **kwargs: Any) -> list[list[Any]]:
    """拉取前复权日 K 线（默认返回空列表）。"""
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
    """构建单只股票动态相关性画像（默认返回 None，由 API 层给出提示）。"""
    _ = (config, symbol, name, trade_date, window, kwargs)
    return None
