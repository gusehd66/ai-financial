from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from src.config import Settings
from src.kis_auth import KisApiError


PRICE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-price"
DAILY_OHLCV_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
PRICE_TR_ID = "FHKST01010100"
DAILY_OHLCV_TR_ID = "FHKST03010100"


class AuthenticatedGetter(Protocol):
    def get(self, path: str, tr_id: str, params: dict[str, str]) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class PriceQuote:
    symbol: str
    price: int
    change: int
    volume: int


@dataclass(frozen=True)
class OhlcvBar:
    symbol: str
    trade_date: date
    open: int
    high: int
    low: int
    close: int
    volume: int


class MarketDataClient:
    def __init__(self, settings: Settings, auth_client: AuthenticatedGetter) -> None:
        self.settings = settings
        self.auth_client = auth_client

    def get_price(self, symbol: str) -> PriceQuote:
        payload = self.auth_client.get(
            PRICE_PATH,
            PRICE_TR_ID,
            {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol},
        )
        output = payload.get("output")
        if not isinstance(output, dict) or not output:
            raise KisApiError("KIS API returned empty price output")
        return PriceQuote(
            symbol=str(output.get("stck_shrn_iscd") or symbol),
            price=_to_int(output.get("stck_prpr"), "stck_prpr"),
            change=_to_int(output.get("prdy_vrss", 0), "prdy_vrss"),
            volume=_to_int(output.get("acml_vol", 0), "acml_vol"),
        )

    def get_daily_ohlcv(self, symbol: str, start_date: date, end_date: date) -> list[OhlcvBar]:
        payload = self.auth_client.get(
            DAILY_OHLCV_PATH,
            DAILY_OHLCV_TR_ID,
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": start_date.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end_date.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        )
        rows = payload.get("output2")
        if not isinstance(rows, list) or not rows:
            raise KisApiError("KIS API returned empty OHLCV output")
        return [_parse_ohlcv_row(symbol, row) for row in rows]


def _parse_ohlcv_row(symbol: str, row: Any) -> OhlcvBar:
    if not isinstance(row, dict):
        raise KisApiError("KIS API returned invalid OHLCV row")
    return OhlcvBar(
        symbol=symbol,
        trade_date=datetime.strptime(str(row.get("stck_bsop_date")), "%Y%m%d").date(),
        open=_to_int(row.get("stck_oprc"), "stck_oprc"),
        high=_to_int(row.get("stck_hgpr"), "stck_hgpr"),
        low=_to_int(row.get("stck_lwpr"), "stck_lwpr"),
        close=_to_int(row.get("stck_clpr"), "stck_clpr"),
        volume=_to_int(row.get("acml_vol"), "acml_vol"),
    )


def _to_int(value: Any, field_name: str) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or "0"))
    except ValueError as exc:
        raise KisApiError(f"KIS API returned invalid integer for {field_name}: {value}") from exc
