from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from app.config import AppConfig
from app.services import data_provider
from app.services.market_factor_snapshot import save_market_factor_snapshot


class FakeResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {"data": {"total": 1, "diff": [{"f12": "000001"}]}}


class IPv6ThenAutomaticRequests:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def get(self, _url: str, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            raise ConnectionError("IPv6 unavailable in this environment")
        return FakeResponse()


def build_tencent_record(
    symbol: str,
    name: str,
    *,
    price: float = 12.19,
    prev_close: float = 12.10,
    open_price: float = 12.09,
    volume_lots: float = 1533255,
    amount_yuan: float = 1849946977,
    turnover: float = 0.79,
    pe: float = 5.44,
    amplitude: float = 2.31,
    float_cap_yi: float = 2365.55,
    total_cap_yi: float = 2365.58,
    pb: float = 0.50,
    volume_ratio: float = 1.07,
    speed: float = 0.02,
) -> str:
    """构造单条与腾讯 qt.gtimg.cn 格式完全一致的响应片段用于单元测试。"""
    code = symbol[2:]
    fields = [""] * 58
    fields[0] = "51"
    fields[1] = name
    fields[2] = code
    fields[3] = f"{price:.2f}"
    fields[4] = f"{prev_close:.2f}"
    fields[5] = f"{open_price:.2f}"
    fields[6] = str(int(volume_lots))
    fields[30] = "20261204150000"
    fields[31] = f"{price - prev_close:.2f}"
    fields[32] = f"{(price - prev_close) / prev_close * 100:.2f}"
    fields[33] = f"{price + 0.01:.2f}"
    fields[34] = f"{prev_close - 0.18:.2f}"
    fields[35] = f"{price:.2f}/{int(volume_lots)}/{int(amount_yuan)}"
    fields[37] = f"{amount_yuan / 10_000:.2f}"
    fields[38] = f"{turnover:.2f}"
    fields[39] = f"{pe:.2f}"
    fields[43] = f"{amplitude:.2f}"
    fields[44] = f"{float_cap_yi:.2f}"
    fields[45] = f"{total_cap_yi:.2f}"
    fields[46] = f"{pb:.2f}"
    fields[49] = f"{volume_ratio:.2f}"
    fields[56] = f"{speed:.2f}"
    return f'v_{symbol}="{"~".join(fields)}";'


def test_eastmoney_page_prefers_ipv6_then_preserves_automatic_fallback(monkeypatch) -> None:
    requests = IPv6ThenAutomaticRequests()
    monkeypatch.setattr(data_provider.time, "sleep", lambda *_args: None)

    payload = data_provider.fetch_eastmoney_page(
        requests,
        "https://push2.eastmoney.com/api/qt/clist/get",
        {"pn": 1},
        page=1,
    )

    assert payload["data"]["total"] == 1
    assert "curl_options" in requests.calls[0]
    assert "curl_options" not in requests.calls[1]


def test_tencent_spot_via_qt_parses_all_required_factors_with_exact_units() -> None:
    """验证腾讯批量全市场行情解析后的各核心因子及单位与东财口径完全一致。"""
    reference = pd.DataFrame(
        [
            {
                "代码": "000001",
                "名称": "平安银行",
                "60日涨跌幅": 6.5,
                "年初至今涨跌幅": 11.2,
            }
        ]
    )

    def fake_fetcher(symbols: list[str]) -> str:
        return "\n".join(
            build_tencent_record(symbol, "平安银行" if symbol.endswith("000001") else "纬达光电")
            for symbol in symbols
        )

    frame = data_provider.tencent_spot_via_qt(
        ["000001", "920001"],
        reference=reference,
        batch_size=1,
        max_workers=2,
        batch_fetcher=fake_fetcher,
    )

    assert len(frame) == 2
    assert frame.attrs["stock_lab_source"] == "tencent_qt_spot"
    first = frame[frame["代码"] == "000001"].iloc[0]
    assert first["名称"] == "平安银行"
    assert first["最新价"] == pytest.approx(12.19)
    assert first["成交量"] == pytest.approx(1533255.0)
    assert first["成交额"] == pytest.approx(1849946977.0)
    assert first["换手率"] == pytest.approx(0.79)
    assert first["量比"] == pytest.approx(1.07)
    assert first["振幅"] == pytest.approx(2.31)
    assert first["市盈率-动态"] == pytest.approx(5.44)
    assert first["市净率"] == pytest.approx(0.50)
    assert first["流通市值"] == pytest.approx(2365.55 * 1e8)
    assert first["总市值"] == pytest.approx(2365.58 * 1e8)
    assert first["60日涨跌幅"] == pytest.approx(6.5)
    assert first["年初至今涨跌幅"] == pytest.approx(11.2)


def test_spot_uses_tencent_snapshot_when_eastmoney_upstreams_fail(tmp_path: Path, monkeypatch) -> None:
    """验证东财全市场接口全部断连时，AkShareProvider.spot 自动降级到腾讯全市场快照并落盘。"""
    today = date.today().strftime("%Y%m%d")
    config = AppConfig(data_dir=tmp_path, database_url=None)
    provider = data_provider.AkShareProvider(config)

    class BrokenEastMoneyAk:
        def stock_zh_a_spot_em(self) -> pd.DataFrame:
            raise ConnectionError("Push2RateLimitError")

    expected = data_provider.tencent_spot_via_qt(
        ["000001"],
        batch_fetcher=lambda symbols: build_tencent_record(symbols[0], "平安银行"),
    )
    monkeypatch.setattr(data_provider.time, "sleep", lambda *_args: None)
    monkeypatch.setattr(
        data_provider,
        "eastmoney_spot_via_curl_cffi",
        lambda: (_ for _ in ()).throw(RuntimeError("curl: (56) Connection closed abruptly")),
    )
    monkeypatch.setattr(provider, "_ak", lambda: BrokenEastMoneyAk())
    monkeypatch.setattr(data_provider, "tencent_spot_via_qt", lambda *_args, **_kwargs: expected.copy())

    frame = provider.spot(today, refresh=True)

    assert len(frame) == 1
    assert frame.iloc[0]["代码"] == "000001"
    assert frame.attrs["stock_lab_source"] == "tencent_qt_spot"
    assert (config.raw_dir / f"spot_{today}.csv").exists()


def test_legacy_spot_supports_akshare_12046_rename_and_db_reference_fallback(tmp_path: Path) -> None:
    """验证 AkShare 1.20.46+ 更名为 stock_zh_a_spot_sina 且无本地 /tmp 缓存时，可回退读取数据库参考快照补齐因子。"""
    config = AppConfig(data_dir=tmp_path, database_url=None)
    rows = 3_050
    ref_frame = pd.DataFrame(
        {
            "序号": range(1, rows + 1),
            "代码": [f"{index:06d}" for index in range(1, rows + 1)],
            "名称": [f"样本{index}" for index in range(1, rows + 1)],
            "最新价": [10.0] * rows,
            "涨跌幅": [1.0] * rows,
            "涨跌额": [0.1] * rows,
            "成交量": [100_000.0] * rows,
            "成交额": [100_000_000.0] * rows,
            "振幅": [3.0] * rows,
            "最高": [10.2] * rows,
            "最低": [9.9] * rows,
            "今开": [9.95] * rows,
            "昨收": [9.9] * rows,
            "量比": [1.8] * rows,
            "换手率": [4.2] * rows,
            "市盈率-动态": [25.0] * rows,
            "市净率": [2.5] * rows,
            "总市值": [20_000_000_000.0] * rows,
            "流通市值": [10_000_000_000.0] * rows,
            "涨速": [0.0] * rows,
            "5分钟涨跌": [0.0] * rows,
            "60日涨跌幅": [12.0] * rows,
            "年初至今涨跌幅": [15.0] * rows,
        }
    )
    save_market_factor_snapshot(config, "20261127", ref_frame, source="eastmoney_push2")
    assert not list(config.raw_dir.glob("spot_*.csv"))

    class AkShare12046:
        def stock_zh_a_spot_sina(self) -> pd.DataFrame:
            return pd.DataFrame(
                [
                    {
                        "代码": "sz000001",
                        "名称": "样本1",
                        "最新价": 11.0,
                        "涨跌额": 1.0,
                        "涨跌幅": 10.0,
                        "昨收": 10.0,
                        "今开": 10.2,
                        "最高": 11.0,
                        "最低": 10.1,
                        "成交量": 20_000_000,
                        "成交额": 210_000_000,
                    }
                ]
            )

    provider = data_provider.AkShareProvider(config)
    provider._ak = lambda: AkShare12046()  # type: ignore[method-assign]

    frame = provider.legacy_spot_snapshot("20261204")

    assert len(frame) == 1
    row = frame.iloc[0]
    assert row["代码"] == "000001"
    assert row["总市值"] == pytest.approx(22_000_000_000.0)
    assert row["流通市值"] == pytest.approx(11_000_000_000.0)
    assert row["换手率"] == pytest.approx(2.0)
    assert row["量比"] == pytest.approx(1.8)
