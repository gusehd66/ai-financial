from __future__ import annotations

import json

import pytest

from src.config import Settings
from src.kis_auth import AccessToken, KisApiError, KisAuthClient


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = "" if payload is None else str(payload)

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class LeakyHttpResponse(FakeResponse):
    def raise_for_status(self) -> None:
        raise RuntimeError(
            "500 Server Error for url: https://example.test/path?CANO=12345678&ACNT_PRDT_CD=01"
        )


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.requests: list[dict] = []

    def post(self, url: str, **kwargs: object) -> FakeResponse:
        self.requests.append({"method": "POST", "url": url, **kwargs})
        return self.responses.pop(0)

    def get(self, url: str, **kwargs: object) -> FakeResponse:
        self.requests.append({"method": "GET", "url": url, **kwargs})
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


def test_issue_access_token_posts_expected_body(tmp_path) -> None:
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "access_token": "abc",
                    "token_type": "Bearer",
                    "expires_in": 7776000,
                    "access_token_token_expired": "2026-08-01 10:00:00",
                },
            )
        ]
    )
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    token = client.issue_access_token()

    assert token == AccessToken(
        access_token="abc",
        token_type="Bearer",
        expires_in=7776000,
        expires_at="2026-08-01 10:00:00",
    )
    request = session.requests[0]
    assert request["url"].endswith("/oauth2/tokenP")
    assert request["json"] == {
        "grant_type": "client_credentials",
        "appkey": "app-key",
        "appsecret": "app-secret",
    }


def test_issue_websocket_approval_key_posts_secretkey_body(tmp_path) -> None:
    session = FakeSession([FakeResponse(200, {"approval_key": "approval-123"})])
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    approval_key = client.issue_websocket_approval_key()

    assert approval_key == "approval-123"
    request = session.requests[0]
    assert request["url"].endswith("/oauth2/Approval")
    assert request["json"] == {
        "grant_type": "client_credentials",
        "appkey": "app-key",
        "secretkey": "app-secret",
    }


def test_issue_websocket_approval_key_raises_when_missing_key(tmp_path) -> None:
    session = FakeSession([FakeResponse(200, {"rt_cd": "0"})])
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    with pytest.raises(KisApiError, match="approval_key"):
        client.issue_websocket_approval_key()


def test_issue_access_token_reuses_same_day_cache_without_post(tmp_path) -> None:
    cache_file = tmp_path / "kis_token_cache.json"
    cache_file.write_text(
        json.dumps(
            {
                "access_token": "cached-token",
                "token_type": "Bearer",
                "expires_in": 7776000,
                "expires_at": "2026-08-01 10:00:00",
                "issued_date": "2026-05-15",
                "base_url": _settings().base_url,
                "app_key_fingerprint": "9faf2ca2c8c034dfe95d0f47314e6db0",
            }
        ),
        encoding="utf-8",
    )
    session = FakeSession([])
    client = KisAuthClient(_settings(), session=session, token_cache_path=cache_file, today=lambda: "2026-05-15")

    token = client.issue_access_token()

    assert token.access_token == "cached-token"
    assert session.requests == []


def test_issue_access_token_writes_cache_after_post(tmp_path) -> None:
    cache_file = tmp_path / "kis_token_cache.json"
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "access_token": "new-token",
                    "token_type": "Bearer",
                    "expires_in": 7776000,
                    "access_token_token_expired": "2026-08-01 10:00:00",
                },
            )
        ]
    )
    client = KisAuthClient(_settings(), session=session, token_cache_path=cache_file, today=lambda: "2026-05-15")

    client.issue_access_token()

    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cached["access_token"] == "new-token"
    assert cached["issued_date"] == "2026-05-15"
    assert cached["base_url"] == _settings().base_url


def test_issue_access_token_raises_on_kis_error_response(tmp_path) -> None:
    session = FakeSession([FakeResponse(200, {"rt_cd": "1", "msg1": "bad token"})])
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    with pytest.raises(KisApiError, match="bad token"):
        client.issue_access_token()


def test_get_balance_uses_virtual_tr_id_and_account_params(tmp_path) -> None:
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "abc", "token_type": "Bearer", "expires_in": 100}),
            FakeResponse(
                200,
                {
                    "rt_cd": "0",
                    "output1": [{"pdno": "069500", "hldg_qty": "2", "pchs_avg_pric": "35000"}],
                    "output2": [{"dnca_tot_amt": "1000000", "tot_evlu_amt": "2000000"}],
                },
            ),
        ]
    )
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    balance = client.get_balance()

    assert balance.cash == 1_000_000
    assert balance.total_evaluation_amount == 2_000_000
    assert balance.positions[0].symbol == "069500"
    balance_request = session.requests[1]
    assert balance_request["headers"]["tr_id"] == "VTTC8434R"
    assert balance_request["params"]["CANO"] == "12345678"
    assert balance_request["params"]["ACNT_PRDT_CD"] == "01"


def test_get_balance_uses_real_tr_id_for_real_base_url(tmp_path) -> None:
    settings = Settings(
        dry_run=True,
        base_url="https://openapi.koreainvestment.com:9443",
        kis_app_key="app-key",
        kis_app_secret="app-secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "abc", "token_type": "Bearer", "expires_in": 100}),
            FakeResponse(
                200,
                {
                    "rt_cd": "0",
                    "output1": [],
                    "output2": [{"dnca_tot_amt": "1000000", "tot_evlu_amt": "2000000"}],
                },
            ),
        ]
    )
    client = KisAuthClient(settings, session=session, token_cache_path=tmp_path / "token.json")

    client.get_balance()

    balance_request = session.requests[1]
    assert balance_request["headers"]["tr_id"] == "TTTC8434R"


def test_get_balance_raises_on_non_json_response(tmp_path) -> None:
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "abc", "token_type": "Bearer", "expires_in": 100}),
            FakeResponse(200, None),
        ]
    )
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    with pytest.raises(KisApiError, match="non-JSON"):
        client.get_balance()


def test_http_errors_do_not_expose_account_number(tmp_path) -> None:
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "abc", "token_type": "Bearer", "expires_in": 100}),
            LeakyHttpResponse(500, {"rt_cd": "1"}),
        ]
    )
    client = KisAuthClient(_settings(), session=session, token_cache_path=tmp_path / "token.json")

    with pytest.raises(KisApiError) as error:
        client.get_balance()

    assert "12345678" not in str(error.value)
    assert "CANO" not in str(error.value)
