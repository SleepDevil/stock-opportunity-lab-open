from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import csv
from functools import lru_cache
import io
import logging
import math
from pathlib import Path
import ssl
from threading import RLock
import time
from typing import Any, Callable, Protocol
import urllib.parse
import urllib.request

import certifi
import pandas as pd

from app.config import AppConfig
from app.utils import normalize_trade_date


LOGGER = logging.getLogger("stock_lab.data_provider")
MARKET_DATA_RUNTIME_LOCK = RLock()
BUNDLED_STOCK_DIRECTORY_PATH = Path(__file__).resolve().parents[1] / "resources" / "a_share_symbols.csv"
TENCENT_SPOT_BATCH_SIZE = 100
TENCENT_SPOT_MAX_WORKERS = 8


def akshare_callable(ak_module: Any, *names: str) -> Callable[..., Any]:
    """按优先级解析 AkShare 接口，兼容 1.20.46+ 的数据源后缀更名与旧版接口名。"""
    last_error: AttributeError | None = None
    for name in names:
        try:
            candidate = getattr(ak_module, name)
        except AttributeError as exc:
            last_error = exc
            continue
        if callable(candidate):
            return candidate
    if last_error is not None:
        raise last_error
    raise AttributeError(f"AkShare 缺少可用接口：{', '.join(names)}")


def describe_upstream_error(error: Exception | None, max_length: int = 320) -> str:
    if error is None:
        return "unknown"
    text = " ".join(str(error).split())
    if len(text) > max_length:
        text = f"{text[: max_length - 3]}..."
    return f"{error.__class__.__name__}: {text}"


class MarketDataProvider(Protocol):
    def spot(self, trade_date: str, refresh: bool = False) -> pd.DataFrame:
        ...

    def history(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "",
        refresh: bool = False,
    ) -> pd.DataFrame:
        ...

    def individual_info(self, symbol: str) -> dict[str, object]:
        ...

    def intraday(
        self,
        symbol: str,
        period: str = "1",
        trade_date: str | None = None,
        adjust: str = "",
        source: str = "em",
        refresh: bool = False,
    ) -> pd.DataFrame:
        ...


@dataclass
class AkShareProvider:
    config: AppConfig
    _spot_memory: dict[str, pd.DataFrame] = field(default_factory=dict, init=False, repr=False)
    _disabled_history_sources: set[str] = field(default_factory=set, init=False, repr=False)

    def _ak(self):
        try:
            import akshare as ak
        except ImportError as exc:
            raise RuntimeError("AkShare is not installed. Run `npm run setup` first.") from exc
        return ak

    def spot(self, trade_date: str, refresh: bool = False) -> pd.DataFrame:
        self.config.ensure_dirs()
        normalized = normalize_trade_date(trade_date)
        cache = self.config.raw_dir / f"spot_{normalized}.csv"
        cache_usable = should_use_spot_cache(normalized, cache)
        if normalized in self._spot_memory and not refresh and cache_usable:
            return self._spot_memory[normalized].copy()
        if cache_usable and not refresh:
            df = pd.read_csv(cache, dtype={"代码": str})
            self._spot_memory[normalized] = df
            return df.copy()
        if normalized != date.today().strftime("%Y%m%d"):
            df = self.historical_spot_snapshot(normalized, refresh=refresh)
            df.to_csv(cache, index=False, encoding="utf-8-sig")
            self._spot_memory[normalized] = df
            return df.copy()
        source = "eastmoney_curl_cffi"
        try:
            df = eastmoney_spot_via_curl_cffi()
            source = str(df.attrs.get("stock_lab_source") or source)
        except Exception as fallback_error:
            primary_error = fallback_error
            last_error: Exception | None = fallback_error
            for attempt in range(3):
                try:
                    df = self._ak().stock_zh_a_spot_em()
                    source = "akshare_eastmoney_spot"
                    break
                except Exception as exc:  # AkShare upstreams occasionally close the socket.
                    last_error = exc
                    time.sleep(0.8 * (attempt + 1))
            else:
                secondary_error = last_error
                try:
                    df = self.tencent_spot_snapshot(normalized)
                    if not df.empty:
                        LOGGER.warning(
                            "Full-market snapshot degraded to Tencent qt source for %s; "
                            "primary=%s; secondary=%s; rows=%d",
                            normalized,
                            describe_upstream_error(primary_error),
                            describe_upstream_error(secondary_error),
                            len(df),
                        )
                        df.to_csv(cache, index=False, encoding="utf-8-sig")
                        df.attrs["stock_lab_live_refresh"] = True
                        df.attrs["stock_lab_source"] = "tencent_qt_spot"
                        self._spot_memory[normalized] = df
                        return df.copy()
                except Exception as tencent_error:
                    LOGGER.warning(
                        "Tencent full-market snapshot fallback failed for %s: %s",
                        normalized,
                        describe_upstream_error(tencent_error),
                    )
                    last_error = tencent_error
                try:
                    df = self.legacy_spot_snapshot(normalized)
                    if not df.empty:
                        reference_dates = available_spot_snapshot_dates(self.config.raw_dir)
                        LOGGER.warning(
                            "Full-market snapshot degraded to legacy source for %s; "
                            "primary=%s; secondary=%s; cached_references=%d",
                            normalized,
                            describe_upstream_error(primary_error),
                            describe_upstream_error(secondary_error),
                            len(reference_dates),
                        )
                        df.to_csv(cache, index=False, encoding="utf-8-sig")
                        df.attrs["stock_lab_legacy_spot_fallback"] = True
                        df.attrs["stock_lab_source"] = "akshare_legacy_spot"
                        df.attrs["stock_lab_legacy_spot_fallback_reason"] = (
                            "EastMoney full-market snapshot failed; used AkShare Sina spot with cached fundamentals."
                        )
                        self._spot_memory[normalized] = df
                        return df.copy()
                except Exception as legacy_error:
                    last_error = legacy_error
                live_error = RuntimeError(
                    "Both EastMoney curl_cffi fallback and AkShare spot snapshot failed. "
                    f"Last upstream error: {last_error}"
                )
                stale = load_spot_cache_frame(cache)
                if stale is None:
                    raise live_error from last_error
                stale.attrs["stock_lab_cache_fallback"] = True
                stale.attrs["stock_lab_source"] = "local_file_cache"
                stale.attrs["stock_lab_cache_fallback_reason"] = str(live_error)
                self._spot_memory[normalized] = stale
                return stale.copy()
        df.to_csv(cache, index=False, encoding="utf-8-sig")
        df.attrs["stock_lab_live_refresh"] = True
        df.attrs["stock_lab_source"] = source
        self._spot_memory[normalized] = df
        return df.copy()

    def tencent_spot_snapshot(self, trade_date: str) -> pd.DataFrame:
        """通过腾讯批量实时行情接口构建完整全市场因子快照（不依赖本地缓存即可补齐市值/换手/量比）。"""
        reference = load_latest_spot_reference(self.config, trade_date)
        codes = load_spot_universe_codes(self.config, reference)
        if not codes:
            return empty_spot_frame()
        return tencent_spot_via_qt(codes, reference=reference)

    def legacy_spot_snapshot(self, trade_date: str) -> pd.DataFrame:
        """通过 AkShare 新浪全市场接口构建降级快照，并结合本地或数据库最近参考快照补齐市值与换手。"""
        spot_fn = akshare_callable(self._ak(), "stock_zh_a_spot_sina", "stock_zh_a_spot")
        raw = spot_fn()
        if raw.empty:
            return empty_spot_frame()
        reference = load_latest_spot_reference(self.config, trade_date)
        reference_by_code = {}
        if not reference.empty and "代码" in reference.columns:
            reference = normalize_rebuilt_spot_frame(reference)
            reference_by_code = {
                normalize_stock_code(str(row.get("代码", ""))): row
                for _, row in reference.iterrows()
            }

        rows: list[dict[str, Any]] = []
        for index, (_, row) in enumerate(raw.iterrows(), start=1):
            code = normalize_stock_code(str(row.get("代码", "")))
            if not code or code == "000000":
                continue
            latest = safe_float(row.get("最新价"))
            if not math.isfinite(latest) or latest <= 0:
                continue
            ref = reference_by_code.get(code)
            ref_latest = safe_float(ref.get("最新价")) if ref is not None else math.nan
            ref_total_cap = ref.get("总市值") if ref is not None else math.nan
            ref_float_cap = ref.get("流通市值") if ref is not None else math.nan
            total_cap = scale_cap_to_close(ref_total_cap, ref_latest, latest)
            float_cap = scale_cap_to_close(ref_float_cap, ref_latest, latest)
            volume_shares = safe_float(row.get("成交量"))
            turnover = estimate_turnover(volume_shares, ref_float_cap, ref_latest)
            if not math.isfinite(turnover) and ref is not None:
                turnover = safe_float(ref.get("换手率"))
            previous_close = safe_float(row.get("昨收"))
            high = safe_float(row.get("最高"))
            low = safe_float(row.get("最低"))
            amplitude = calc_amplitude(high, low, previous_close)
            rows.append(
                {
                    "序号": index,
                    "代码": code,
                    "名称": row.get("名称", ""),
                    "最新价": latest,
                    "涨跌幅": safe_float(row.get("涨跌幅")),
                    "涨跌额": safe_float(row.get("涨跌额")),
                    "成交量": volume_shares / 100 if math.isfinite(volume_shares) else math.nan,
                    "成交额": safe_float(row.get("成交额")),
                    "振幅": amplitude,
                    "最高": high,
                    "最低": low,
                    "今开": safe_float(row.get("今开")),
                    "昨收": previous_close,
                    "量比": safe_float(ref.get("量比")) if ref is not None else math.nan,
                    "换手率": turnover,
                    "市盈率-动态": ref.get("市盈率-动态") if ref is not None else math.nan,
                    "市净率": ref.get("市净率") if ref is not None else math.nan,
                    "总市值": total_cap,
                    "流通市值": float_cap,
                    "涨速": ref.get("涨速") if ref is not None else math.nan,
                    "5分钟涨跌": ref.get("5分钟涨跌") if ref is not None else math.nan,
                    "60日涨跌幅": ref.get("60日涨跌幅") if ref is not None else math.nan,
                    "年初至今涨跌幅": ref.get("年初至今涨跌幅") if ref is not None else math.nan,
                }
            )
        if not rows:
            return empty_spot_frame()
        return normalize_rebuilt_spot_frame(pd.DataFrame(rows))

    def historical_spot_snapshot(self, trade_date: str, refresh: bool = False) -> pd.DataFrame:
        """Rebuild a past full-market snapshot from daily K lines.

        EastMoney/AkShare spot endpoints expose only the current cross-section.
        For historical scans we keep the latest cached spot snapshot as the stock
        universe and static metadata, then rebuild the target day's tradable
        factors from daily K data. Market caps are approximated by preserving the
        share count implied by the universe snapshot.
        """

        target = normalize_trade_date(trade_date)
        universe = self.load_universe_snapshot(target, refresh=refresh)
        if universe.empty or "代码" not in universe.columns:
            return empty_spot_frame()

        universe = universe.copy()
        universe["代码"] = universe["代码"].astype(str).str.zfill(6)
        universe = universe.drop_duplicates(subset=["代码"], keep="last").reset_index(drop=True)
        start = historical_snapshot_start_date(target)

        rows: list[dict[str, Any]] = []
        max_workers = min(24, max(4, math.ceil(len(universe) / 300)))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(self.historical_spot_row, row, start, target, index + 1): index
                for index, (_, row) in enumerate(universe.iterrows())
            }
            for future in as_completed(futures):
                row = future.result()
                if row is not None:
                    rows.append(row)

        if not rows:
            return empty_spot_frame()
        out = pd.DataFrame(rows).sort_values("序号").reset_index(drop=True)
        return normalize_rebuilt_spot_frame(out)

    def load_universe_snapshot(self, target: str, refresh: bool = False) -> pd.DataFrame:
        available = available_spot_snapshot_dates(self.config.raw_dir)
        if available:
            preferred = min((value for value in available if value >= target), default=max(available))
            cache = self.config.raw_dir / f"spot_{preferred}.csv"
            return pd.read_csv(cache, dtype={"代码": str})
        return self.spot(date.today().strftime("%Y%m%d"), refresh=refresh)

    def historical_spot_row(
        self,
        universe_row: pd.Series,
        start_date: str,
        target_date: str,
        sequence: int,
    ) -> dict[str, Any] | None:
        code = normalize_stock_code(str(universe_row.get("代码", "")))
        try:
            history = eastmoney_history_via_curl_cffi(code, start_date, target_date, adjust="")
        except Exception:
            try:
                hist_fn = akshare_callable(self._ak(), "stock_zh_a_hist_em", "stock_zh_a_hist")
                history = hist_fn(
                    symbol=code,
                    period="daily",
                    start_date=start_date,
                    end_date=target_date,
                    adjust="",
                )
            except Exception:
                return None
        history = normalize_history_frame(history, code).sort_values("日期").reset_index(drop=True)
        return build_historical_spot_row(universe_row, history, target_date, sequence)

    def history(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "",
        refresh: bool = False,
    ) -> pd.DataFrame:
        self.config.ensure_dirs()
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        suffix = adjust or "none"
        cache = self.config.history_dir / f"{symbol}_{start}_{end}_{suffix}.csv"
        if cache.exists() and not refresh:
            cached = pd.read_csv(cache, dtype={"股票代码": str})
            if history_cache_usable(cached, start, end):
                return cached
            cache.unlink(missing_ok=True)

        code = normalize_stock_code(symbol)
        errors: list[str] = []
        empty: pd.DataFrame | None = None
        loaders = [
            (
                "EastMoney kline",
                lambda: eastmoney_history_via_curl_cffi(code, start, end, adjust),
            ),
            (
                "AkShare EastMoney",
                lambda: akshare_callable(self._ak(), "stock_zh_a_hist_em", "stock_zh_a_hist")(
                    symbol=code,
                    period="daily",
                    start_date=start,
                    end_date=end,
                    adjust=adjust,
                ),
            ),
            (
                "AkShare Tencent",
                lambda: tencent_history_via_akshare(self._ak(), code, start, end, adjust),
            ),
            (
                "spot snapshot",
                lambda: self.history_from_spot_snapshot(code, start, end),
            ),
        ]

        for label, loader in loaders:
            if label in self._disabled_history_sources:
                errors.append(f"{label}: skipped after previous failure")
                continue
            try:
                df = normalize_history_frame(loader(), code)
                if df.empty:
                    empty = df
                    errors.append(f"{label}: empty")
                    continue
                if label != "spot snapshot" or history_cache_usable(df, start, end):
                    df.to_csv(cache, index=False, encoding="utf-8-sig")
                return df
            except Exception as exc:
                errors.append(f"{label}: {exc}")
                if label in {"EastMoney kline", "AkShare EastMoney"}:
                    self._disabled_history_sources.add(label)

        if empty is not None:
            empty.to_csv(cache, index=False, encoding="utf-8-sig")
            return empty
        raise RuntimeError(f"All history sources failed for {code}: {'; '.join(errors)}")

    def history_from_spot_snapshot(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        code = normalize_stock_code(symbol)
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        if start > end:
            return empty_history_frame()

        cache = self.config.raw_dir / f"spot_{end}.csv"
        if end in self._spot_memory:
            spot = self._spot_memory[end].copy()
        elif cache.exists():
            spot = pd.read_csv(cache, dtype={"代码": str})
            self._spot_memory[end] = spot
        elif end == date.today().strftime("%Y%m%d"):
            spot = self.spot(end, refresh=False)
        else:
            raise RuntimeError(f"No spot snapshot cache for {end}")

        if "代码" not in spot.columns:
            return empty_history_frame()
        matched = spot[spot["代码"].astype(str).str.zfill(6) == code]
        if matched.empty:
            return empty_history_frame()
        row = matched.iloc[-1]
        date_dash = f"{end[:4]}-{end[4:6]}-{end[6:]}"
        return pd.DataFrame(
            [
                {
                    "日期": date_dash,
                    "股票代码": code,
                    "开盘": row.get("今开"),
                    "收盘": row.get("最新价"),
                    "最高": row.get("最高"),
                    "最低": row.get("最低"),
                    "成交量": row.get("成交量"),
                    "成交额": row.get("成交额"),
                    "振幅": row.get("振幅"),
                    "涨跌幅": row.get("涨跌幅"),
                    "涨跌额": row.get("涨跌额"),
                    "换手率": row.get("换手率"),
                }
            ]
        )

    def index_history(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        refresh: bool = False,
    ) -> pd.DataFrame:
        self.config.ensure_dirs()
        code = str(symbol).strip().lower() or "sh000001"
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        cache = self.config.history_dir / f"index_{code}_{start}_{end}.csv"
        if cache.exists() and not refresh:
            cached = pd.read_csv(cache, dtype={"股票代码": str})
            if history_cache_usable(cached, start, end):
                return cached
            cache.unlink(missing_ok=True)

        raw = self._ak().stock_zh_index_daily(symbol=code)
        frame = normalize_history_frame(raw, code)
        if not frame.empty:
            date_keys = pd.to_datetime(frame["日期"], errors="coerce").dt.strftime("%Y%m%d")
            frame = frame[(date_keys >= start) & (date_keys <= end)].reset_index(drop=True)
        frame.to_csv(cache, index=False, encoding="utf-8-sig")
        return frame

    def individual_info(self, symbol: str) -> dict[str, object]:
        self.config.ensure_dirs()
        cache = self.config.raw_dir / f"individual_{symbol}.csv"
        if cache.exists():
            df = pd.read_csv(cache)
        else:
            df = self._ak().stock_individual_info_em(symbol=symbol)
            df.to_csv(cache, index=False, encoding="utf-8-sig")
        if "item" not in df.columns or "value" not in df.columns:
            return {}
        return {str(row["item"]): row["value"] for _, row in df.iterrows()}

    def intraday(
        self,
        symbol: str,
        period: str = "1",
        trade_date: str | None = None,
        adjust: str = "",
        source: str = "em",
        refresh: bool = False,
    ) -> pd.DataFrame:
        self.config.ensure_dirs()
        code = normalize_stock_code(symbol)
        normalized_period = normalize_intraday_period(period)
        normalized_source = source if source in {"em", "sina"} else "em"
        date_key = normalize_trade_date(trade_date) if trade_date else date.today().strftime("%Y%m%d")
        suffix = adjust or "none"
        cache_dir = self.config.history_dir / "intraday"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache = cache_dir / f"{code}_{date_key}_{normalized_period}_{normalized_source}_{suffix}.csv"
        if cache.exists() and not refresh:
            raw_cached = pd.read_csv(cache, dtype={"股票代码": str})
            cached = filter_intraday_trade_date(raw_cached, date_key)
            if cached.empty and not raw_cached.empty:
                cache.unlink(missing_ok=True)
            elif should_use_intraday_cache(date_key, cache, cached):
                return cached
        if not refresh and date_key != date.today().strftime("%Y%m%d"):
            empty = empty_intraday_frame()
            empty.to_csv(cache, index=False, encoding="utf-8-sig")
            return empty

        loaders = []
        if normalized_source == "em":
            loaders.append(("AkShare EastMoney minute", lambda: self._load_intraday_em(code, normalized_period, date_key, adjust)))
            loaders.append(("AkShare Sina minute", lambda: self._load_intraday_sina(code, normalized_period, adjust)))
        else:
            loaders.append(("AkShare Sina minute", lambda: self._load_intraday_sina(code, normalized_period, adjust)))
            loaders.append(("AkShare EastMoney minute", lambda: self._load_intraday_em(code, normalized_period, date_key, adjust)))

        errors: list[str] = []
        empty: pd.DataFrame | None = None
        for label, loader in loaders:
            try:
                df = filter_intraday_trade_date(normalize_intraday_frame(loader(), code), date_key)
                if df.empty:
                    empty = df
                    errors.append(f"{label}: empty")
                    continue
                df.to_csv(cache, index=False, encoding="utf-8-sig")
                return df
            except Exception as exc:
                errors.append(f"{label}: {exc}")

        if empty is not None:
            empty.to_csv(cache, index=False, encoding="utf-8-sig")
            return empty
        raise RuntimeError(f"All intraday sources failed for {code}: {'; '.join(errors)}")

    def _load_intraday_em(self, symbol: str, period: str, trade_date: str, adjust: str) -> pd.DataFrame:
        day = normalize_trade_date(trade_date)
        start = f"{day[:4]}-{day[4:6]}-{day[6:]} 09:15:00"
        end = f"{day[:4]}-{day[4:6]}-{day[6:]} 15:01:00"
        return self._ak().stock_zh_a_hist_min_em(
            symbol=symbol,
            start_date=start,
            end_date=end,
            period=period,
            adjust=adjust,
        )

    def _load_intraday_sina(self, symbol: str, period: str, adjust: str) -> pd.DataFrame:
        """读取新浪分钟线数据，兼容 AkShare 1.20.46+ 更名后的接口。"""
        minute_fn = akshare_callable(self._ak(), "stock_zh_a_hist_min_sina", "stock_zh_a_minute")
        return minute_fn(
            symbol=sina_symbol(symbol),
            period=period,
            adjust=adjust,
        )


@dataclass
class CsvProvider:
    spot_csv: Path
    history_dir: Path

    def spot(self, trade_date: str, refresh: bool = False) -> pd.DataFrame:
        return pd.read_csv(self.spot_csv, dtype={"代码": str})

    def history(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        adjust: str = "",
        refresh: bool = False,
    ) -> pd.DataFrame:
        path = self.history_dir / f"{symbol}.csv"
        if not path.exists():
            raise FileNotFoundError(path)
        df = pd.read_csv(path, dtype={"股票代码": str})
        start = normalize_trade_date(start_date)
        end = normalize_trade_date(end_date)
        start_dash = f"{start[:4]}-{start[4:6]}-{start[6:]}"
        end_dash = f"{end[:4]}-{end[4:6]}-{end[6:]}"
        return df[(df["日期"] >= start_dash) & (df["日期"] <= end_dash)]

    def individual_info(self, symbol: str) -> dict[str, object]:
        return {}

    def intraday(
        self,
        symbol: str,
        period: str = "1",
        trade_date: str | None = None,
        adjust: str = "",
        source: str = "em",
        refresh: bool = False,
    ) -> pd.DataFrame:
        path = self.history_dir / "intraday" / f"{symbol}_{period}.csv"
        if path.exists():
            return pd.read_csv(path, dtype={"股票代码": str})
        daily = self.history(symbol, trade_date or "19700101", trade_date or "29991231", adjust=adjust, refresh=refresh)
        return daily_to_intraday_frame(daily, symbol)


EASTMONEY_FIELDS = (
    "f12,f14,f2,f3,f4,f5,f6,f7,f15,f16,f17,f18,f10,f8,f9,f23,f20,f21,"
    "f22,f11,f24,f25"
)
EASTMONEY_HISTORY_FIELDS = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
HISTORY_COLUMNS = [
    "日期",
    "股票代码",
    "开盘",
    "收盘",
    "最高",
    "最低",
    "成交量",
    "成交额",
    "振幅",
    "涨跌幅",
    "涨跌额",
    "换手率",
]
INTRADAY_COLUMNS = [
    "时间",
    "股票代码",
    "开盘",
    "收盘",
    "最高",
    "最低",
    "成交量",
    "成交额",
    "均价",
]
INTRADAY_PERIODS = {"1", "5", "15", "30", "60"}
SPOT_COLUMNS = [
    "序号",
    "代码",
    "名称",
    "最新价",
    "涨跌幅",
    "涨跌额",
    "成交量",
    "成交额",
    "振幅",
    "最高",
    "最低",
    "今开",
    "昨收",
    "量比",
    "换手率",
    "市盈率-动态",
    "市净率",
    "总市值",
    "流通市值",
    "涨速",
    "5分钟涨跌",
    "60日涨跌幅",
    "年初至今涨跌幅",
]
CURRENT_SPOT_CACHE_TTL_SECONDS = 60
CURRENT_INTRADAY_CACHE_TTL_SECONDS = 60
MARKET_CLOSE_STABLE_HOUR = 15
MARKET_CLOSE_STABLE_MINUTE = 5


def empty_spot_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=SPOT_COLUMNS)


def empty_history_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=HISTORY_COLUMNS)


def empty_intraday_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=INTRADAY_COLUMNS)


def should_use_spot_cache(
    trade_date: str,
    cache: Path,
    now: datetime | None = None,
    intraday_ttl_seconds: int = CURRENT_SPOT_CACHE_TTL_SECONDS,
) -> bool:
    if not cache.exists():
        return False
    current = now or datetime.now()
    normalized = normalize_trade_date(trade_date)
    if normalized != current.strftime("%Y%m%d"):
        return True

    cache_mtime = datetime.fromtimestamp(cache.stat().st_mtime)
    close_cutoff = current.replace(
        hour=MARKET_CLOSE_STABLE_HOUR,
        minute=MARKET_CLOSE_STABLE_MINUTE,
        second=0,
        microsecond=0,
    )
    if current >= close_cutoff:
        return cache_mtime >= close_cutoff

    age_seconds = (current - cache_mtime).total_seconds()
    return 0 <= age_seconds <= intraday_ttl_seconds


def should_use_intraday_cache(
    trade_date: str,
    cache: Path,
    cached: pd.DataFrame | None = None,
    now: datetime | None = None,
    intraday_ttl_seconds: int = CURRENT_INTRADAY_CACHE_TTL_SECONDS,
) -> bool:
    if not cache.exists():
        return False
    current = now or datetime.now()
    normalized = normalize_trade_date(trade_date)
    if normalized != current.strftime("%Y%m%d"):
        return True

    cache_mtime = datetime.fromtimestamp(cache.stat().st_mtime)
    close_cutoff = current.replace(
        hour=MARKET_CLOSE_STABLE_HOUR,
        minute=MARKET_CLOSE_STABLE_MINUTE,
        second=0,
        microsecond=0,
    )
    if current >= close_cutoff:
        if cache_mtime < close_cutoff:
            return False
        return intraday_frame_has_close_bar(cached, normalized)

    age_seconds = (current - cache_mtime).total_seconds()
    return 0 <= age_seconds <= intraday_ttl_seconds


def intraday_frame_has_close_bar(df: pd.DataFrame | None, trade_date: str) -> bool:
    if df is None or df.empty or "时间" not in df.columns:
        return False
    normalized = normalize_trade_date(trade_date)
    filtered = filter_intraday_trade_date(df, normalized)
    if filtered.empty:
        return False
    parsed = pd.to_datetime(filtered["时间"], errors="coerce")
    if parsed.isna().all():
        return False
    last = parsed.max()
    return last.hour * 60 + last.minute >= 15 * 60


def load_spot_cache_frame(cache: Path) -> pd.DataFrame | None:
    if not cache.exists():
        return None
    try:
        df = pd.read_csv(cache, dtype={"代码": str})
    except (OSError, pd.errors.ParserError, UnicodeDecodeError):
        return None
    if df.empty or "代码" not in df.columns:
        return None
    return df


def available_spot_snapshot_dates(raw_dir: Path) -> list[str]:
    if not raw_dir.exists():
        return []
    dates: list[str] = []
    for path in raw_dir.glob("spot_*.csv"):
        value = path.stem.removeprefix("spot_")
        if len(value) == 8 and value.isdigit():
            dates.append(value)
    return sorted(dates)


def load_latest_spot_reference(config: AppConfig, trade_date: str) -> pd.DataFrame:
    """加载最近一次全市场参考快照：优先本地缓存目录，无本地文件时回退读取数据库持久化快照。"""
    target = normalize_trade_date(trade_date)
    available = available_spot_snapshot_dates(config.raw_dir)
    if available:
        preferred = max((value for value in available if value <= target), default=max(available))
        cache = config.raw_dir / f"spot_{preferred}.csv"
        frame = load_spot_cache_frame(cache)
        if frame is not None and not frame.empty:
            return frame

    try:
        from app.services.market_factor_snapshot import load_latest_market_factor_snapshot

        snapshot = load_latest_market_factor_snapshot(config, before_or_on=target)
        if snapshot is not None and not snapshot.frame.empty:
            return snapshot.frame.copy()
    except Exception as exc:
        LOGGER.warning(
            "Unable to load latest market factor snapshot from store for %s: %s",
            target,
            describe_upstream_error(exc),
        )
    return empty_spot_frame()


def load_spot_universe_codes(
    config: AppConfig,
    reference: pd.DataFrame | None = None,
    *,
    directory_path: Path = BUNDLED_STOCK_DIRECTORY_PATH,
) -> list[str]:
    """汇总全市场 A 股 6 位代码表（内置股票目录与最近参考快照取并集，去重保序）。"""
    codes: list[str] = []
    seen: set[str] = set()

    if directory_path.exists():
        with directory_path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                code = normalize_stock_code(str(row.get("代码", "")))
                if len(code) == 6 and code.isdigit() and code != "000000" and code not in seen:
                    seen.add(code)
                    codes.append(code)

    if reference is not None and not reference.empty and "代码" in reference.columns:
        for raw_code in reference["代码"]:
            code = normalize_stock_code(str(raw_code))
            if len(code) == 6 and code.isdigit() and code != "000000" and code not in seen:
                seen.add(code)
                codes.append(code)

    return codes


@lru_cache(maxsize=1)
def verified_ssl_context() -> ssl.SSLContext:
    """复用基于 certifi 证书包的 SSL 上下文，避免全市场分批请求重复加载 CA 文件。"""
    return ssl.create_default_context(cafile=certifi.where())


def fetch_tencent_spot_batch_text(symbols: list[str], *, timeout: float = 8.0) -> str:
    """拉取单批腾讯实时行情原始文本，使用 certifi 证书避免云端/办公网 TLS 校验异常。"""
    url = "https://qt.gtimg.cn/?" + urllib.parse.urlencode({"q": ",".join(symbols)})
    request = urllib.request.Request(
        url,
        headers={"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout, context=verified_ssl_context()) as response:
        return response.read().decode("gbk", errors="replace")


def parse_tencent_spot_batch(
    text: str,
    expected_symbols: set[str],
    reference_by_code: dict[str, pd.Series],
) -> list[dict[str, Any]]:
    """解析腾讯批量行情响应为与东方财富全市场快照字段与单位完全一致的行字典列表。"""
    rows: list[dict[str, Any]] = []
    for record in text.split(";"):
        key, separator, value = record.strip().partition("=")
        symbol = key.removeprefix("v_")
        value = value.strip()
        if not separator or symbol not in expected_symbols or not (value.startswith('"') and value.endswith('"')):
            continue
        fields = value[1:-1].split("~")
        if len(fields) < 50:
            continue
        code = normalize_stock_code(fields[2])
        if len(code) != 6 or code == "000000" or code != symbol[2:]:
            continue
        latest = safe_float(fields[3])
        if not math.isfinite(latest) or latest <= 0:
            continue
        trade_parts = fields[35].split("/") if len(fields) > 35 else []
        amount = safe_float(trade_parts[2]) if len(trade_parts) == 3 else math.nan
        if not math.isfinite(amount):
            amount_wan = safe_float(fields[37])
            amount = amount_wan * 10_000.0 if math.isfinite(amount_wan) else math.nan
        float_cap_yi = safe_float(fields[44])
        total_cap_yi = safe_float(fields[45])
        ref = reference_by_code.get(code)
        rows.append(
            {
                "代码": code,
                "名称": fields[1].strip(),
                "最新价": latest,
                "涨跌幅": safe_float(fields[32]),
                "涨跌额": safe_float(fields[31]),
                "成交量": safe_float(fields[6]),
                "成交额": amount,
                "振幅": safe_float(fields[43]),
                "最高": safe_float(fields[33]),
                "最低": safe_float(fields[34]),
                "今开": safe_float(fields[5]),
                "昨收": safe_float(fields[4]),
                "量比": safe_float(fields[49]),
                "换手率": safe_float(fields[38]),
                "市盈率-动态": safe_float(fields[39]),
                "市净率": safe_float(fields[46]),
                "总市值": total_cap_yi * 1e8 if math.isfinite(total_cap_yi) and total_cap_yi > 0 else math.nan,
                "流通市值": float_cap_yi * 1e8 if math.isfinite(float_cap_yi) and float_cap_yi > 0 else math.nan,
                "涨速": safe_float(fields[56]) if len(fields) > 56 else math.nan,
                "5分钟涨跌": math.nan,
                "60日涨跌幅": safe_float(ref.get("60日涨跌幅")) if ref is not None else math.nan,
                "年初至今涨跌幅": safe_float(ref.get("年初至今涨跌幅")) if ref is not None else math.nan,
            }
        )
    return rows


def tencent_spot_via_qt(
    codes: list[str],
    reference: pd.DataFrame | None = None,
    *,
    batch_size: int = TENCENT_SPOT_BATCH_SIZE,
    max_workers: int = TENCENT_SPOT_MAX_WORKERS,
    timeout: float = 8.0,
    batch_fetcher: Callable[[list[str]], str] | None = None,
) -> pd.DataFrame:
    """并发分批从腾讯实时行情接口拉取全市场 A 股快照，全部核心量化因子实时直出。"""
    normalized_codes = [
        code
        for code in (normalize_stock_code(raw) for raw in codes)
        if len(code) == 6 and code.isdigit() and code != "000000"
    ]
    if not normalized_codes:
        return empty_spot_frame()

    reference_by_code: dict[str, pd.Series] = {}
    if reference is not None and not reference.empty and "代码" in reference.columns:
        normalized_ref = normalize_rebuilt_spot_frame(reference)
        reference_by_code = {
            normalize_stock_code(str(row.get("代码", ""))): row
            for _, row in normalized_ref.iterrows()
        }

    fetcher = batch_fetcher or (lambda batch: fetch_tencent_spot_batch_text(batch, timeout=timeout))
    batches = [
        [tencent_symbol(code) for code in normalized_codes[offset : offset + batch_size]]
        for offset in range(0, len(normalized_codes), batch_size)
    ]

    def load_batch(batch_symbols: list[str]) -> list[dict[str, Any]]:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                text = fetcher(batch_symbols)
                return parse_tencent_spot_batch(text, set(batch_symbols), reference_by_code)
            except Exception as exc:
                last_error = exc
                if attempt == 0:
                    time.sleep(0.2)
        raise RuntimeError(f"Tencent qt batch failed: {last_error}") from last_error

    rows_by_batch: dict[int, list[dict[str, Any]]] = {}
    failed_batches: list[str] = []
    worker_count = max(1, min(max_workers, len(batches)))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {
            executor.submit(load_batch, batch): index
            for index, batch in enumerate(batches)
        }
        for future in as_completed(futures):
            batch_index = futures[future]
            try:
                rows_by_batch[batch_index] = future.result()
            except Exception as exc:
                failed_batches.append(f"batch {batch_index + 1}: {describe_upstream_error(exc)}")

    if failed_batches and len(failed_batches) > max(1, len(batches) // 10):
        raise RuntimeError(
            f"Tencent full-market snapshot failed on {len(failed_batches)}/{len(batches)} batches: "
            + "; ".join(failed_batches[:3])
        )

    rows: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for index in range(len(batches)):
        for row in rows_by_batch.get(index, []):
            code = str(row["代码"])
            if code in seen_codes:
                continue
            seen_codes.add(code)
            rows.append({"序号": len(rows) + 1, **row})

    if not rows:
        error_detail = "; ".join(failed_batches[:3]) if failed_batches else "empty response"
        raise RuntimeError(f"Tencent full-market snapshot returned no valid rows: {error_detail}")

    out = normalize_rebuilt_spot_frame(pd.DataFrame(rows))
    out.attrs["stock_lab_source"] = "tencent_qt_spot"
    return out


def historical_snapshot_start_date(trade_date: str) -> str:
    target = normalize_trade_date(trade_date)
    return (datetime.strptime(target, "%Y%m%d") - timedelta(days=150)).strftime("%Y%m%d")


def normalize_rebuilt_spot_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return empty_spot_frame()
    out = df.copy()
    for column in SPOT_COLUMNS:
        if column not in out.columns:
            out[column] = None
    out["代码"] = out["代码"].astype(str).str.zfill(6)
    for column in [col for col in SPOT_COLUMNS if col not in {"代码", "名称"}]:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    return out[SPOT_COLUMNS]


def build_historical_spot_row(
    universe_row: pd.Series,
    history: pd.DataFrame,
    target_date: str,
    sequence: int,
) -> dict[str, Any] | None:
    if history.empty:
        return None
    target = normalize_trade_date(target_date)
    target_dash = f"{target[:4]}-{target[4:6]}-{target[6:]}"
    clean = normalize_history_frame(history, str(universe_row.get("代码", ""))).sort_values("日期").reset_index(drop=True)
    matches = clean[clean["日期"].astype(str).isin({target, target_dash})]
    if matches.empty:
        return None
    target_index = int(matches.index[-1])
    current = clean.iloc[target_index]
    previous = clean.iloc[target_index - 1] if target_index > 0 else None
    previous_volume = clean.iloc[max(0, target_index - 5):target_index]["成交量"]

    close = safe_float(current.get("收盘"))
    open_price = safe_float(current.get("开盘"))
    high = safe_float(current.get("最高"))
    low = safe_float(current.get("最低"))
    volume = safe_float(current.get("成交量"))
    amount = safe_float(current.get("成交额"))
    pct = safe_float(current.get("涨跌幅"))
    turnover = safe_float(current.get("换手率"))
    previous_close = safe_float(previous.get("收盘")) if previous is not None else math.nan
    change = close - previous_close if math.isfinite(close) and math.isfinite(previous_close) else safe_float(current.get("涨跌额"))
    if not math.isfinite(pct) and math.isfinite(change) and math.isfinite(previous_close) and previous_close:
        pct = change / previous_close * 100
    volume_ratio = calc_historical_volume_ratio(volume, previous_volume)
    sixty_day_pct = calc_window_pct(clean, target_index, window=60)
    year_pct = calc_year_to_date_pct(clean, target_index)
    total_cap = scale_cap_to_close(universe_row.get("总市值"), universe_row.get("最新价"), close)
    float_cap = scale_cap_to_close(universe_row.get("流通市值"), universe_row.get("最新价"), close)

    return {
        "序号": sequence,
        "代码": normalize_stock_code(str(universe_row.get("代码", ""))),
        "名称": universe_row.get("名称", ""),
        "最新价": close,
        "涨跌幅": pct,
        "涨跌额": change,
        "成交量": volume,
        "成交额": amount,
        "振幅": safe_float(current.get("振幅")),
        "最高": high,
        "最低": low,
        "今开": open_price,
        "昨收": previous_close,
        "量比": volume_ratio,
        "换手率": turnover,
        "市盈率-动态": universe_row.get("市盈率-动态"),
        "市净率": universe_row.get("市净率"),
        "总市值": total_cap,
        "流通市值": float_cap,
        "涨速": 0,
        "5分钟涨跌": 0,
        "60日涨跌幅": sixty_day_pct,
        "年初至今涨跌幅": year_pct,
    }


def safe_float(value: Any) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return math.nan
    return parsed if math.isfinite(parsed) else math.nan


def calc_historical_volume_ratio(volume: float, previous_volume: pd.Series) -> float:
    previous = pd.to_numeric(previous_volume, errors="coerce").dropna()
    average = float(previous.mean()) if not previous.empty else math.nan
    if not math.isfinite(volume) or not math.isfinite(average) or average <= 0:
        return 1.0
    return round(volume / average, 2)


def calc_window_pct(history: pd.DataFrame, target_index: int, window: int) -> float:
    if target_index <= 0:
        return math.nan
    reference_index = max(0, target_index - window)
    close = safe_float(history.iloc[target_index].get("收盘"))
    reference = safe_float(history.iloc[reference_index].get("收盘"))
    if not math.isfinite(close) or not math.isfinite(reference) or reference <= 0:
        return math.nan
    return round((close / reference - 1) * 100, 2)


def calc_year_to_date_pct(history: pd.DataFrame, target_index: int) -> float:
    if target_index <= 0:
        return math.nan
    target_year = str(history.iloc[target_index].get("日期", ""))[:4]
    year_rows = history.iloc[: target_index + 1]
    year_rows = year_rows[year_rows["日期"].astype(str).str.startswith(target_year)]
    if year_rows.empty:
        return math.nan
    close = safe_float(history.iloc[target_index].get("收盘"))
    reference = safe_float(year_rows.iloc[0].get("收盘"))
    if not math.isfinite(close) or not math.isfinite(reference) or reference <= 0:
        return math.nan
    return round((close / reference - 1) * 100, 2)


def scale_cap_to_close(cap: Any, current_price: Any, historical_close: float) -> float:
    cap_value = safe_float(cap)
    current = safe_float(current_price)
    if not math.isfinite(cap_value):
        return math.nan
    if not math.isfinite(current) or current <= 0 or not math.isfinite(historical_close):
        return cap_value
    return cap_value * historical_close / current


def estimate_turnover(volume_shares: Any, float_market_cap: Any, reference_price: Any) -> float:
    volume = safe_float(volume_shares)
    cap = safe_float(float_market_cap)
    price = safe_float(reference_price)
    if not math.isfinite(volume) or not math.isfinite(cap) or not math.isfinite(price) or cap <= 0 or price <= 0:
        return math.nan
    float_shares = cap / price
    if float_shares <= 0:
        return math.nan
    return volume / float_shares * 100


def calc_amplitude(high: Any, low: Any, previous_close: Any) -> float:
    high_value = safe_float(high)
    low_value = safe_float(low)
    previous = safe_float(previous_close)
    if not math.isfinite(high_value) or not math.isfinite(low_value) or not math.isfinite(previous) or previous <= 0:
        return math.nan
    return (high_value - low_value) / previous * 100


def normalize_stock_code(symbol: str) -> str:
    raw = str(symbol).strip().lower()
    for prefix in ("sh", "sz", "bj"):
        if raw.startswith(prefix):
            raw = raw.removeprefix(prefix)
            break
    return raw.zfill(6)


def normalize_intraday_period(period: str) -> str:
    value = str(period).strip()
    if value not in INTRADAY_PERIODS:
        raise ValueError("period must be one of 1, 5, 15, 30, 60")
    return value


def normalize_history_frame(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    if df.empty:
        return empty_history_frame()
    rename = {
        "date": "日期",
        "open": "开盘",
        "close": "收盘",
        "high": "最高",
        "low": "最低",
        "amount": "成交量",
    }
    out = df.rename(columns={key: value for key, value in rename.items() if key in df.columns}).copy()
    if "股票代码" not in out.columns:
        out["股票代码"] = normalize_stock_code(symbol)
    out["股票代码"] = out["股票代码"].astype(str).str.zfill(6)
    for column in HISTORY_COLUMNS:
        if column not in out.columns:
            out[column] = None
    out["日期"] = out["日期"].astype(str)
    for column in [col for col in HISTORY_COLUMNS if col not in {"日期", "股票代码"}]:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    return out[HISTORY_COLUMNS]


def normalize_intraday_frame(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    if df.empty:
        return empty_intraday_frame()
    rename = {
        "日期时间": "时间",
        "时间": "时间",
        "day": "时间",
        "date": "时间",
        "datetime": "时间",
        "open": "开盘",
        "high": "最高",
        "low": "最低",
        "close": "收盘",
        "volume": "成交量",
        "amount": "成交额",
        "成交量": "成交量",
        "成交额": "成交额",
        "均价": "均价",
        "avg_price": "均价",
    }
    out = df.rename(columns={key: value for key, value in rename.items() if key in df.columns}).copy()
    if "时间" not in out.columns and "日期" in out.columns:
        out["时间"] = out["日期"]
    if "股票代码" not in out.columns:
        out["股票代码"] = normalize_stock_code(symbol)
    out["股票代码"] = out["股票代码"].astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True).str.zfill(6)
    for column in INTRADAY_COLUMNS:
        if column not in out.columns:
            out[column] = None
    out["时间"] = out["时间"].astype(str)
    for column in [col for col in INTRADAY_COLUMNS if col not in {"时间", "股票代码"}]:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    out = out.dropna(subset=["时间", "收盘"])
    out = out.sort_values("时间")
    return out[INTRADAY_COLUMNS]


def filter_intraday_trade_date(df: pd.DataFrame, trade_date: str) -> pd.DataFrame:
    if df.empty or "时间" not in df.columns:
        return empty_intraday_frame()
    target = normalize_trade_date(trade_date)
    target_dash = f"{target[:4]}-{target[4:6]}-{target[6:]}"
    normalized = normalize_intraday_frame(df, str(df["股票代码"].iloc[0]) if "股票代码" in df.columns and len(df) else "000000")
    time_text = normalized["时间"].astype(str)
    return normalized[time_text.str.startswith(target_dash) | time_text.str.startswith(target)].reset_index(drop=True)


def daily_to_intraday_frame(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    if df.empty:
        return empty_intraday_frame()
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        day = str(row.get("日期", ""))
        rows.append(
            {
                "时间": f"{day} 15:00:00",
                "股票代码": normalize_stock_code(symbol),
                "开盘": row.get("开盘"),
                "收盘": row.get("收盘"),
                "最高": row.get("最高"),
                "最低": row.get("最低"),
                "成交量": row.get("成交量"),
                "成交额": row.get("成交额"),
                "均价": None,
            }
        )
    return normalize_intraday_frame(pd.DataFrame(rows), symbol)


def history_cache_usable(df: pd.DataFrame, start_date: str, end_date: str) -> bool:
    if df.empty:
        return False
    if len(df) > 1:
        return True
    try:
        span_days = (datetime.strptime(end_date, "%Y%m%d") - datetime.strptime(start_date, "%Y%m%d")).days
    except ValueError:
        return True
    return span_days <= 14


def sina_symbol(symbol: str) -> str:
    code = normalize_stock_code(symbol)
    if code.startswith(("4", "8", "920")):
        return f"bj{code}"
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    return f"sz{code}"


def eastmoney_history_via_curl_cffi(
    symbol: str,
    start_date: str,
    end_date: str,
    adjust: str = "",
) -> pd.DataFrame:
    try:
        from curl_cffi import requests
    except ImportError as exc:
        raise RuntimeError("curl_cffi is unavailable. Run `npm run setup`.") from exc

    payload = fetch_eastmoney_history(
        requests,
        eastmoney_history_params(symbol, start_date, end_date, adjust),
    )
    data = payload.get("data") or {}
    klines = data.get("klines") or []
    return parse_eastmoney_klines(symbol, klines)


def fetch_eastmoney_history(requests_module: Any, params: dict[str, Any]) -> dict[str, Any]:
    base_urls = [
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        "https://push2.eastmoney.com/api/qt/stock/kline/get",
    ]
    impersonates = ["chrome120", "chrome110", "safari17_0"]
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request_options = {
                "params": params,
                "headers": {
                    "Accept": "application/json,text/plain,*/*",
                    "Referer": "https://quote.eastmoney.com/",
                    "User-Agent": "Mozilla/5.0",
                },
                "impersonate": impersonates[attempt % len(impersonates)],
                "timeout": 6,
            }
            if attempt == 0:
                request_options.update(prefer_ipv6_curl_options())
            response = requests_module.get(base_urls[attempt % len(base_urls)], **request_options)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            time.sleep(min(0.25 + attempt * 0.15, 1.25))
    raise RuntimeError(f"EastMoney kline request failed: {last_error}") from last_error


def eastmoney_history_params(
    symbol: str,
    start_date: str,
    end_date: str,
    adjust: str,
) -> dict[str, Any]:
    return {
        "secid": eastmoney_secid(symbol),
        "ut": "fa5fd1943c7b386f1734de82369f10d",
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": EASTMONEY_HISTORY_FIELDS,
        "klt": "101",
        "fqt": eastmoney_adjust_flag(adjust),
        "beg": normalize_trade_date(start_date),
        "end": normalize_trade_date(end_date),
        "rtntype": "6",
    }


def eastmoney_secid(symbol: str) -> str:
    code = normalize_stock_code(symbol)
    market = "1" if code.startswith(("5", "6")) else "0"
    return f"{market}.{code}"


def eastmoney_adjust_flag(adjust: str) -> str:
    return {"": "0", "none": "0", "qfq": "1", "hfq": "2"}.get(adjust, "0")


def parse_eastmoney_klines(symbol: str, klines: list[str]) -> pd.DataFrame:
    rows = []
    code = normalize_stock_code(symbol)
    for item in klines:
        fields = item.split(",")
        if len(fields) < 11:
            continue
        rows.append(
            {
                "日期": fields[0],
                "股票代码": code,
                "开盘": fields[1],
                "收盘": fields[2],
                "最高": fields[3],
                "最低": fields[4],
                "成交量": fields[5],
                "成交额": fields[6],
                "振幅": fields[7],
                "涨跌幅": fields[8],
                "涨跌额": fields[9],
                "换手率": fields[10],
            }
        )
    return normalize_history_frame(pd.DataFrame(rows), code)


def tencent_history_via_akshare(
    ak_module: Any,
    symbol: str,
    start_date: str,
    end_date: str,
    adjust: str = "",
) -> pd.DataFrame:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        df = ak_module.stock_zh_a_hist_tx(
            symbol=tencent_symbol(symbol),
            start_date=normalize_trade_date(start_date),
            end_date=normalize_trade_date(end_date),
            adjust=adjust,
        )
    return normalize_history_frame(df, symbol)


def tencent_symbol(symbol: str) -> str:
    code = normalize_stock_code(symbol)
    if code.startswith(("4", "8", "920")):
        return f"bj{code}"
    if code.startswith(("5", "6", "9")):
        return f"sh{code}"
    return f"sz{code}"


def eastmoney_spot_via_curl_cffi() -> pd.DataFrame:
    """Fetch the same full-market fields as AkShare's EastMoney spot endpoint.

    AkShare currently uses normal requests against a fixed numbered push2 host.
    In this environment EastMoney closes that connection, while curl_cffi with a
    browser TLS fingerprint succeeds. Keep this as a field-equivalent fallback,
    not as a looser data source.
    """

    try:
        from curl_cffi import requests
    except ImportError as exc:
        raise RuntimeError(
            "AkShare failed and curl_cffi fallback is unavailable. Run `npm run setup`."
        ) from exc

    base_urls = [
        "https://push2.eastmoney.com/api/qt/clist/get",
        "https://push2delay.eastmoney.com/api/qt/clist/get",
    ]
    # EastMoney currently caps each response to 100 rows even when pz is larger.
    # Using 200 avoids one observed pz=100 abrupt close while still returning 100 rows.
    page_size = 200
    first_payload: dict[str, Any] | None = None
    selected_base_url = base_urls[0]
    first_errors: list[str] = []
    for candidate_url in base_urls:
        try:
            first_payload = fetch_eastmoney_page(
                requests,
                candidate_url,
                eastmoney_params(page=1, page_size=page_size),
                page=1,
            )
            selected_base_url = candidate_url
            break
        except Exception as exc:
            first_errors.append(f"{candidate_url}: {describe_upstream_error(exc)}")
    if first_payload is None:
        raise RuntimeError("EastMoney full-market edges failed: " + "; ".join(first_errors))
    first_data = first_payload.get("data") or {}
    total = int(first_data.get("total") or 0)
    first_rows = first_data.get("diff") or []
    if not first_rows or total <= 0:
        raise RuntimeError("EastMoney curl_cffi fallback returned no rows on page 1.")

    actual_page_size = len(first_rows)
    page_count = math.ceil(total / actual_page_size)
    rows_by_page: dict[int, list[dict[str, Any]]] = {1: first_rows}

    for page in range(2, page_count + 1):
        try:
            payload = fetch_eastmoney_page(
                requests,
                selected_base_url,
                eastmoney_params(page=page, page_size=page_size),
                page,
            )
        except Exception:
            if selected_base_url == base_urls[-1]:
                raise
            selected_base_url = base_urls[-1]
            payload = fetch_eastmoney_page(
                requests,
                selected_base_url,
                eastmoney_params(page=page, page_size=page_size),
                page,
            )
        data = payload.get("data") or {}
        diff = data.get("diff") or []
        if not diff and page <= page_count:
            raise RuntimeError(f"EastMoney curl_cffi fallback returned empty page {page}.")
        rows_by_page[page] = diff
        # A small gap avoids burst-rate limiting from EastMoney's quote edges.
        time.sleep(0.06)

    rows: list[dict[str, Any]] = []
    for page in range(1, page_count + 1):
        rows.extend(rows_by_page.get(page, []))
    rows = rows[:total]

    if not rows:
        raise RuntimeError("EastMoney curl_cffi fallback returned no rows.")

    df = pd.DataFrame(rows)
    out = pd.DataFrame(
        {
            "序号": range(1, len(df) + 1),
            "代码": df.get("f12"),
            "名称": df.get("f14"),
            "最新价": df.get("f2"),
            "涨跌幅": df.get("f3"),
            "涨跌额": df.get("f4"),
            "成交量": df.get("f5"),
            "成交额": df.get("f6"),
            "振幅": df.get("f7"),
            "最高": df.get("f15"),
            "最低": df.get("f16"),
            "今开": df.get("f17"),
            "昨收": df.get("f18"),
            "量比": df.get("f10"),
            "换手率": df.get("f8"),
            "市盈率-动态": df.get("f9"),
            "市净率": df.get("f23"),
            "总市值": df.get("f20"),
            "流通市值": df.get("f21"),
            "涨速": df.get("f22"),
            "5分钟涨跌": df.get("f11"),
            "60日涨跌幅": df.get("f24"),
            "年初至今涨跌幅": df.get("f25"),
        }
    )
    numeric_columns = [col for col in out.columns if col not in {"代码", "名称"}]
    for column in numeric_columns:
        out[column] = pd.to_numeric(out[column], errors="coerce")
    out["代码"] = out["代码"].astype(str).str.zfill(6)
    out.attrs["stock_lab_source"] = (
        "eastmoney_push2delay" if "push2delay" in selected_base_url else "eastmoney_push2"
    )
    return out


def fetch_eastmoney_page(requests_module: Any, base_url: str, params: dict[str, Any], page: int) -> dict[str, Any]:
    last_error: Exception | None = None
    impersonates = ["chrome120", "chrome110", "safari17_0"]
    for attempt in range(4):
        try:
            request_options = {
                "params": params,
                "headers": {
                    "Accept": "application/json,text/plain,*/*",
                    "Referer": "https://quote.eastmoney.com/",
                },
                "impersonate": impersonates[attempt % len(impersonates)],
                "timeout": 8,
            }
            if attempt == 0:
                request_options.update(prefer_ipv6_curl_options())
            response = requests_module.get(base_url, **request_options)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            time.sleep(min(0.35 + attempt * 0.2, 2.5))
    raise RuntimeError(f"EastMoney curl_cffi fallback failed on page {page}: {last_error}") from last_error


def prefer_ipv6_curl_options() -> dict[str, dict[Any, int]]:
    """Prefer the working IPv6 route once, while preserving an IPv4/auto fallback.

    Some office and cloud egress routes receive an empty response from EastMoney's
    IPv4 edge while the same hostname works over IPv6. curl_cffi accepts libcurl's
    IPRESOLVE option through ``curl_options``. Callers apply this only to their first
    attempt; later attempts omit it so IPv4-only FaaS environments still work.
    """

    try:
        from curl_cffi.const import CurlOpt
    except ImportError:
        return {}
    return {"curl_options": {CurlOpt.IPRESOLVE: 2}}


def eastmoney_params(page: int, page_size: int) -> dict[str, Any]:
    return {
        "pn": page,
        "pz": page_size,
        "po": "1",
        "np": "1",
        "ut": "bd1d9ddb04089700cf9c27f6f7426281",
        "fltt": "2",
        "invt": "2",
        "fid": "f3",
        "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
        "fields": EASTMONEY_FIELDS,
    }
