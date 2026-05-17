from __future__ import annotations

import logging
import json
import hashlib
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import requests

from src.config import Settings


TOKEN_PATH = "/oauth2/tokenP"
APPROVAL_PATH = "/oauth2/Approval"
BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
VIRTUAL_BALANCE_TR_ID = "VTTC8434R"
REAL_BALANCE_TR_ID = "TTTC8434R"
DEFAULT_TOKEN_CACHE_PATH = Path("data/kis_token_cache.json")


class KisApiError(RuntimeError):
    """Raised when KIS API access cannot continue safely."""


@dataclass(frozen=True)
class AccessToken:
    access_token: str
    token_type: str
    expires_in: int
    expires_at: str | None = None


@dataclass(frozen=True)
class Position:
    symbol: str
    quantity: int
    average_price: int


@dataclass(frozen=True)
class AccountBalance:
    cash: int
    total_evaluation_amount: int
    positions: tuple[Position, ...]


class KisAuthClient:
    def __init__(
        self,
        settings: Settings,
        *,
        session: requests.Session | None = None,
        logger: logging.Logger | None = None,
        token_cache_path: str | Path = DEFAULT_TOKEN_CACHE_PATH,
        today: Any | None = None,
    ) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.logger = logger or logging.getLogger("ai_financial")
        self.token_cache_path = Path(token_cache_path)
        self.today = today or (lambda: date.today().isoformat())
        self._token: AccessToken | None = None
        self._token_issued_monotonic: float | None = None

    def issue_access_token(self) -> AccessToken:
        self.settings.validate_api_credentials()
        cached_token = self._load_same_day_cached_token()
        if cached_token is not None:
            self._token = cached_token
            self._token_issued_monotonic = time.monotonic()
            self.logger.info(
                "kis_token_cache_hit",
                extra={"event": {"cache_path": str(self.token_cache_path), "issued_date": self.today()}},
            )
            return cached_token

        started = time.perf_counter()
        response = self.session.post(
            self._url(TOKEN_PATH),
            json={
                "grant_type": "client_credentials",
                "appkey": self.settings.kis_app_key,
                "appsecret": self.settings.kis_app_secret,
            },
            timeout=10,
        )
        payload = self._parse_response(response, endpoint=TOKEN_PATH, tr_id="token")
        token = AccessToken(
            access_token=_required_str(payload, "access_token"),
            token_type=str(payload.get("token_type", "Bearer")),
            expires_in=_to_int(payload.get("expires_in", 0), "expires_in"),
            expires_at=payload.get("access_token_token_expired"),
        )
        self._token = token
        self._token_issued_monotonic = time.monotonic()
        self._write_token_cache(token)
        self._log_api_result(TOKEN_PATH, "token", True, started)
        return token

    def issue_websocket_approval_key(self) -> str:
        self.settings.validate_api_credentials()
        started = time.perf_counter()
        response = self.session.post(
            self._url(APPROVAL_PATH),
            json={
                "grant_type": "client_credentials",
                "appkey": self.settings.kis_app_key,
                "secretkey": self.settings.kis_app_secret,
            },
            timeout=10,
        )
        payload = self._parse_response(response, endpoint=APPROVAL_PATH, tr_id="approval")
        approval_key = _required_str(payload, "approval_key")
        self._log_api_result(APPROVAL_PATH, "approval", True, started)
        return approval_key

    def get_balance(self) -> AccountBalance:
        payload = self.get(
            BALANCE_PATH,
            self._balance_tr_id(),
            {
                "CANO": self.settings.account_no,
                "ACNT_PRDT_CD": self.settings.account_product_code,
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )
        summary = _first_dict(payload.get("output2"), "balance output2")
        positions = tuple(_parse_position(item) for item in payload.get("output1", []))
        return AccountBalance(
            cash=_to_int(summary.get("dnca_tot_amt", 0), "dnca_tot_amt"),
            total_evaluation_amount=_to_int(summary.get("tot_evlu_amt", 0), "tot_evlu_amt"),
            positions=positions,
        )

    def _balance_tr_id(self) -> str:
        if "openapivts" in self.settings.base_url.lower():
            return VIRTUAL_BALANCE_TR_ID
        return REAL_BALANCE_TR_ID

    def get(self, path: str, tr_id: str, params: dict[str, str]) -> dict[str, Any]:
        self.settings.validate_api_credentials()
        token = self._valid_token()
        started = time.perf_counter()
        response = self.session.get(
            self._url(path),
            headers={
                "authorization": f"{token.token_type} {token.access_token}",
                "appkey": self.settings.kis_app_key,
                "appsecret": self.settings.kis_app_secret,
                "tr_id": tr_id,
                "custtype": "P",
            },
            params=params,
            timeout=10,
        )
        payload = self._parse_response(response, endpoint=path, tr_id=tr_id)
        self._log_api_result(path, tr_id, True, started)
        return payload

    def _valid_token(self) -> AccessToken:
        if self._token is None or self._token_issued_monotonic is None:
            return self.issue_access_token()
        elapsed = time.monotonic() - self._token_issued_monotonic
        if elapsed >= max(self._token.expires_in - 60, 0):
            return self.issue_access_token()
        return self._token

    def _load_same_day_cached_token(self) -> AccessToken | None:
        if not self.token_cache_path.exists():
            return None
        try:
            payload = json.loads(self.token_cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("issued_date") != self.today():
            return None
        if payload.get("base_url") != self.settings.base_url:
            return None
        if payload.get("app_key_fingerprint") != self._app_key_fingerprint():
            return None
        access_token = payload.get("access_token")
        token_type = payload.get("token_type")
        expires_in = payload.get("expires_in")
        if not isinstance(access_token, str) or not isinstance(token_type, str):
            return None
        return AccessToken(
            access_token=access_token,
            token_type=token_type,
            expires_in=_to_int(expires_in, "expires_in"),
            expires_at=payload.get("expires_at"),
        )

    def _write_token_cache(self, token: AccessToken) -> None:
        self.token_cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "access_token": token.access_token,
            "token_type": token.token_type,
            "expires_in": token.expires_in,
            "expires_at": token.expires_at,
            "issued_date": self.today(),
            "base_url": self.settings.base_url,
            "app_key_fingerprint": self._app_key_fingerprint(),
        }
        self.token_cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _app_key_fingerprint(self) -> str:
        return hashlib.blake2s(self.settings.kis_app_key.encode("utf-8"), digest_size=16).hexdigest()

    def _parse_response(self, response: Any, *, endpoint: str, tr_id: str) -> dict[str, Any]:
        try:
            response.raise_for_status()
        except Exception as exc:
            status_code = getattr(response, "status_code", "unknown")
            safe_message = f"HTTP error status={status_code}"
            self._log_api_error(endpoint, tr_id, safe_message)
            raise KisApiError(f"KIS API HTTP failure at {endpoint}: {safe_message}") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            self._log_api_error(endpoint, tr_id, "non-JSON response")
            raise KisApiError(f"KIS API returned non-JSON response at {endpoint}") from exc
        if not isinstance(payload, dict):
            raise KisApiError(f"KIS API returned unexpected payload at {endpoint}")
        if payload.get("rt_cd") not in (None, "0"):
            message = str(payload.get("msg1") or payload.get("msg_cd") or "KIS API error")
            self._log_api_error(endpoint, tr_id, message)
            raise KisApiError(f"KIS API failure at {endpoint}: {message}")
        return payload

    def _url(self, path: str) -> str:
        return f"{self.settings.base_url}{path}"

    def _log_api_result(self, endpoint: str, tr_id: str, success: bool, started: float) -> None:
        self.logger.info(
            "kis_api_result",
            extra={
                "event": {
                    "endpoint": endpoint,
                    "tr_id": tr_id,
                    "success": success,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                }
            },
        )

    def _log_api_error(self, endpoint: str, tr_id: str, message: str) -> None:
        self.logger.error(
            "kis_api_failure",
            extra={"event": {"endpoint": endpoint, "tr_id": tr_id, "success": False, "message": message}},
        )


def _parse_position(item: Any) -> Position:
    if not isinstance(item, dict):
        raise KisApiError("KIS balance output1 contained non-object position")
    return Position(
        symbol=str(item.get("pdno", "")),
        quantity=_to_int(item.get("hldg_qty", 0), "hldg_qty"),
        average_price=_to_int(item.get("pchs_avg_pric", 0), "pchs_avg_pric"),
    )


def _first_dict(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, list) or not value or not isinstance(value[0], dict):
        raise KisApiError(f"KIS API returned invalid {field_name}")
    return value[0]


def _required_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise KisApiError(f"KIS API response missing {key}")
    return value


def _to_int(value: Any, field_name: str) -> int:
    try:
        return int(float(str(value).replace(",", "").strip() or "0"))
    except ValueError as exc:
        raise KisApiError(f"KIS API returned invalid integer for {field_name}: {value}") from exc
