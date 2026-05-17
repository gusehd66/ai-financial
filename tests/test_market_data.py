from __future__ import annotations

from datetime import date

import pytest

from src.config import Settings
from src.kis_auth import KisApiError
from src.market_data import MarketDataClient, OhlcvBar, PriceQuote


class FakeAuthClient:
    def __init__(self, responses: list[dict]) -> None:
        self.responses = responses
        self.calls: list[dict] = []

    def get(self, path: str, tr_id: str, params: dict[str, str]) -> dict:
        self.calls.append({"path": path, "tr_id": tr_id, "params": params})
        return self.responses.pop(0)


def _settings() -> Settings:
    return Settings(
        dry_run=True,
        base_url="https://openapivts.koreainvestment.com:29443",
        kis_app_key="app-key",
        kis_app_secret="app-secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )


def test_get_price_uses_domestic_stock_price_params() -> None:
    auth = FakeAuthClient(
        [
            {
                "rt_cd": "0",
                "output": {
                    "stck_shrn_iscd": "069500",
                    "stck_prpr": "35000",
                    "prdy_vrss": "100",
                    "acml_vol": "12345",
                },
            }
        ]
    )
    client = MarketDataClient(_settings(), auth)

    quote = client.get_price("069500")

    assert quote == PriceQuote(symbol="069500", price=35000, change=100, volume=12345)
    call = auth.calls[0]
    assert call["path"] == "/uapi/domestic-stock/v1/quotations/inquire-price"
    assert call["tr_id"] == "FHKST01010100"
    assert call["params"] == {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "069500"}


def test_get_daily_ohlcv_parses_output2_rows() -> None:
    auth = FakeAuthClient(
        [
            {
                "rt_cd": "0",
                "output2": [
                    {
                        "stck_bsop_date": "20260514",
                        "stck_oprc": "34000",
                        "stck_hgpr": "35100",
                        "stck_lwpr": "33900",
                        "stck_clpr": "35000",
                        "acml_vol": "1000",
                    }
                ],
            }
        ]
    )
    client = MarketDataClient(_settings(), auth)

    bars = client.get_daily_ohlcv("069500", date(2026, 5, 1), date(2026, 5, 14))

    assert bars == [
        OhlcvBar(
            symbol="069500",
            trade_date=date(2026, 5, 14),
            open=34000,
            high=35100,
            low=33900,
            close=35000,
            volume=1000,
        )
    ]
    call = auth.calls[0]
    assert call["tr_id"] == "FHKST03010100"
    assert call["params"]["FID_INPUT_ISCD"] == "069500"
    assert call["params"]["FID_INPUT_DATE_1"] == "20260501"
    assert call["params"]["FID_INPUT_DATE_2"] == "20260514"


def test_get_daily_ohlcv_raises_on_empty_output() -> None:
    auth = FakeAuthClient([{"rt_cd": "0", "output2": []}])
    client = MarketDataClient(_settings(), auth)

    with pytest.raises(KisApiError, match="empty OHLCV"):
        client.get_daily_ohlcv("069500", date(2026, 5, 1), date(2026, 5, 14))


def test_get_price_raises_on_invalid_numeric_field() -> None:
    auth = FakeAuthClient([{"rt_cd": "0", "output": {"stck_prpr": "not-a-number"}}])
    client = MarketDataClient(_settings(), auth)

    with pytest.raises(KisApiError, match="invalid integer"):
        client.get_price("069500")
