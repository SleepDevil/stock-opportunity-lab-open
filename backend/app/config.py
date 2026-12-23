from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_project_dotenv(project_root: Path = PROJECT_ROOT) -> None:
    project_env = project_root / ".env"
    load_dotenv(project_env, override=False)
    runtime_data_dir = os.getenv("STOCK_LAB_DATA_DIR", "").strip()
    if not runtime_data_dir:
        return
    runtime_env = Path(runtime_data_dir).expanduser() / ".env"
    if runtime_env != project_env:
        load_dotenv(runtime_env, override=False)


load_project_dotenv()


def default_data_dir() -> Path:
    override = os.getenv("STOCK_LAB_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / "data"


def default_database_url() -> str | None:
    return os.getenv("STOCK_LAB_DATABASE_URL")


def default_feishu_app_id() -> str:
    return os.getenv("STOCK_LAB_FEISHU_APP_ID", "")


def default_feishu_app_secret() -> str | None:
    return os.getenv("STOCK_LAB_FEISHU_APP_SECRET")


def default_watchlist_commentary_feishu_enabled() -> bool:
    value = os.getenv("STOCK_LAB_WATCHLIST_COMMENTARY_FEISHU_ENABLED", "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def default_watchlist_commentary_feishu_chat_id() -> str | None:
    value = os.getenv("STOCK_LAB_WATCHLIST_COMMENTARY_FEISHU_CHAT_ID", "").strip()
    return value or None


def default_watchlist_commentary_platform_url() -> str | None:
    value = os.getenv("STOCK_LAB_WATCHLIST_COMMENTARY_PLATFORM_URL", "").strip()
    return value or None


def default_access_key() -> str | None:
    value = os.getenv("STOCK_LAB_ACCESS_KEY", "").strip()
    return value or None


def default_ai_provider() -> str:
    """返回锐评生成后端类型；已停用外部大模型直连，固定使用本地规则引擎。"""
    return "rules"


def default_ai_command() -> str | None:
    """外部 AI 命令适配器已停用，固定返回 None。"""
    return None


def default_zhipu_api_key() -> str | None:
    """已停用智谱直连，忽略环境变量中的 API Key 并固定返回 None。"""
    return None


def default_zhipu_model() -> str:
    """已停用智谱模型调用，固定返回空字符串。"""
    return ""


def default_zhipu_base_url() -> str:
    """已移除公网三方模型直连域名，固定返回空字符串。"""
    return ""


def default_ai_timeout_seconds() -> float:
    try:
        value = float(os.getenv("STOCK_LAB_AI_TIMEOUT_SECONDS", "30"))
    except ValueError:
        return 30.0
    if not math.isfinite(value):
        return 30.0
    return min(max(value, 3.0), 120.0)


@dataclass
class ScreenConfig:
    """盘后筛选阈值。

    AkShare 返回的金额和市值字段单位是人民币“元”。这里同时看总市值和流通市值：
    total_market_cap 是总市值，约等于当前股价乘以总股本，用来排除整体体量过小或过大的公司。
    float_market_cap 是流通市值，约等于当前股价乘以可交易流通股本，更接近短线资金实际能推动的盘子。
    """

    # 最多输出多少只候选股。
    max_candidates: int = 30
    # 股价过滤区间：过低容易踩退市/壳风险，过高会让小仓位交易不友好。
    min_price: float = 3.0
    max_price: float = 300.0
    # 当日成交额下限，默认 2 亿元，保证候选有基本流动性。
    min_amount: float = 200_000_000.0
    # 换手率区间：太低说明资金参与不足，太高可能已经过热（V2 放宽上限至 28% 以兼容高换手人气龙头）。
    min_turnover: float = 3.0
    max_turnover: float = 28.0
    # 量比下限：当前成交量相对近期均量的放大倍数。
    min_volume_ratio: float = 1.2
    # 流通市值区间：短线资金真正交易和冲击的是流通盘（V2 拓宽至 25 亿~1200 亿，兼顾小盘弹性股与科技大中军）。
    min_float_market_cap: float = 2_500_000_000.0
    max_float_market_cap: float = 120_000_000_000.0
    # 总市值区间：公司整体体量，V2 下调下限至 25 亿元、上限拓宽至 1500 亿元。
    min_total_market_cap: float = 2_500_000_000.0
    max_total_market_cap: float = 150_000_000_000.0
    # 当日涨跌幅区间：V2 剔除下跌破位票，放开换手首板/强攻大阳（一字涨停在过滤阶段单独剔除）。
    min_pct_change: float = 2.0
    max_pct_change: float = 20.5
    # 名称过滤：排除 ST、退市整理、新股/次新首日等容易失真的样本。
    exclude_name_regex: str = "ST|退|N|C"
    # 排名权重：每项先在过滤后的股票池里转成百分位，再加权得到 0-100 分（V2 引入收盘贴顶承接强度）。
    score_weights: dict[str, float] = field(
        default_factory=lambda: {
            "amount": 0.20,
            "volume_ratio": 0.20,
            "turnover": 0.15,
            "pct_change": 0.20,
            "close_strength": 0.15,
            "market_cap_fit": 0.05,
            "sixty_day_strength": 0.05,
        }
    )


@dataclass
class StrategyConfig:
    # Bump this whenever execution semantics change.  The config hash is also
    # shown in the ledger so parameter-only changes remain distinguishable.
    recommendation_replay_version: str = "risk-exit-v1.0"
    entry_discount: float = 0.012
    entry_premium: float = 0.012
    breakout_premium: float = 0.026
    avoid_gap_up: float = 0.045
    stop_loss: float = 0.055
    take_profit: float = 0.085
    max_holding_days: int = 10
    commission_rate: float = 0.0003
    slippage_rate: float = 0.0005
    sell_stamp_tax_rate: float = 0.0005
    max_single_position_pct: float = 12.0
    risk_per_trade_pct: float = 1.0


@dataclass
class AppConfig:
    project_root: Path = PROJECT_ROOT
    data_dir: Path = field(default_factory=default_data_dir)
    database_url: str | None = field(default_factory=default_database_url)
    feishu_app_id: str = field(default_factory=default_feishu_app_id)
    feishu_app_secret: str | None = field(default_factory=default_feishu_app_secret)
    watchlist_commentary_feishu_enabled: bool = field(default_factory=default_watchlist_commentary_feishu_enabled)
    watchlist_commentary_feishu_chat_id: str | None = field(default_factory=default_watchlist_commentary_feishu_chat_id)
    watchlist_commentary_platform_url: str | None = field(default_factory=default_watchlist_commentary_platform_url)
    access_key: str | None = field(default_factory=default_access_key)
    ai_provider: str = field(default_factory=default_ai_provider)
    ai_command: str | None = field(default_factory=default_ai_command)
    zhipu_api_key: str | None = field(default_factory=default_zhipu_api_key)
    zhipu_model: str = field(default_factory=default_zhipu_model)
    zhipu_base_url: str = field(default_factory=default_zhipu_base_url)
    ai_timeout_seconds: float = field(default_factory=default_ai_timeout_seconds)
    screen: ScreenConfig = field(default_factory=ScreenConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def history_dir(self) -> Path:
        return self.data_dir / "history"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    def ensure_dirs(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    def public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["project_root"] = str(self.project_root)
        data["data_dir"] = str(self.data_dir)
        data["database_url"] = mask_database_url(self.database_url) if self.database_url else str(self.default_sqlite_database_path)
        data["feishu_app_secret"] = "***" if self.feishu_app_secret else None
        data.pop("watchlist_commentary_feishu_chat_id", None)
        data.pop("access_key", None)
        data["access_key_configured"] = len((self.access_key or "").strip()) >= 32
        data["ai_command"] = None
        data["zhipu_api_key"] = None
        data["zhipu_model"] = ""
        data["zhipu_base_url"] = ""
        backend = self.resolved_ai_backend
        data["ai"] = {
            "configured": False,
            "provider": backend,
            "requested_provider": "rules",
            "model": None,
        }
        return data

    @property
    def resolved_ai_backend(self) -> str:
        """统一返回本地规则引擎，禁止任何三方大模型或外部命令调用。"""
        return "rules_fallback"

    @property
    def default_sqlite_database_path(self) -> Path:
        return self.data_dir / "stock_lab.sqlite3"


def mask_database_url(url: str) -> str:
    if "://" not in url:
        return url
    parsed = urlsplit(url)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        return url
    hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    netloc = f"***@{hostname}"
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


CONFIG = AppConfig()
