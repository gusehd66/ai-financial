from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, load_dotenv


DEFAULT_TARGET_ETFS: tuple[str, ...] = (
    "069500",  # KODEX 200
    "360750",  # TIGER US S&P500
    "379810",  # KODEX US NASDAQ100
    "148070",  # KOSEF KTB 10Y candidate; verify before live use.
)

DEFAULT_BASE_URL = "https://openapivts.koreainvestment.com:29443"
REAL_KIS_WS_BASE_URL = "ws://ops.koreainvestment.com:21000"
VIRTUAL_KIS_WS_BASE_URL = "ws://ops.koreainvestment.com:31000"


@dataclass(frozen=True)
class Settings:
    dry_run: bool
    base_url: str
    kis_app_key: str
    kis_app_secret: str
    account_no: str
    account_product_code: str
    target_etfs: tuple[str, ...]
    realtime_quotes_enabled: bool = True
    kis_ws_base_url: str = ""

    def validate_api_credentials(self) -> None:
        missing = []
        if not self.kis_app_key:
            missing.append("KIS_APP_KEY")
        if not self.kis_app_secret:
            missing.append("KIS_APP_SECRET")
        if not self.account_no:
            missing.append("ACCOUNT_NO")
        if not self.account_product_code:
            missing.append("ACCOUNT_PRODUCT_CODE")
        if missing:
            names = ", ".join(missing)
            raise ValueError(f"Missing required API configuration: {names}")


def load_settings(env_file: str | Path | None = None) -> Settings:
    if env_file is None:
        load_dotenv(override=False)
        values = dict(os_environ())
    else:
        values = {key: value or "" for key, value in dotenv_values(env_file).items()}

    base_url = _strip_trailing_slash(values.get("BASE_URL", DEFAULT_BASE_URL))
    kis_ws_base_url = values.get("KIS_WS_BASE_URL", "").strip() or _default_kis_ws_base_url(base_url)

    return Settings(
        dry_run=_parse_bool(values.get("DRY_RUN"), default=True),
        base_url=base_url,
        kis_app_key=values.get("KIS_APP_KEY", "").strip(),
        kis_app_secret=values.get("KIS_APP_SECRET", "").strip(),
        account_no=values.get("ACCOUNT_NO", "").strip(),
        account_product_code=values.get("ACCOUNT_PRODUCT_CODE", "").strip(),
        target_etfs=_parse_target_etfs(values.get("TARGET_ETFS")),
        realtime_quotes_enabled=_parse_bool(values.get("REALTIME_QUOTES_ENABLED"), default=True),
        kis_ws_base_url=kis_ws_base_url,
    )


def os_environ() -> dict[str, str]:
    import os

    return dict(os.environ)


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "t", "yes", "y", "on"}


def _strip_trailing_slash(value: str) -> str:
    return value.strip().rstrip("/")


def _parse_target_etfs(value: str | None) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return DEFAULT_TARGET_ETFS
    symbols = tuple(symbol.strip() for symbol in value.split(",") if symbol.strip())
    return symbols if symbols else DEFAULT_TARGET_ETFS


def _default_kis_ws_base_url(base_url: str) -> str:
    return VIRTUAL_KIS_WS_BASE_URL if "openapivts" in base_url.lower() else REAL_KIS_WS_BASE_URL
