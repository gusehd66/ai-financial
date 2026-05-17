import json
import logging
from pathlib import Path

from src.config import Settings
from src.logger import mask_sensitive, setup_logger


def _settings() -> Settings:
    return Settings(
        dry_run=True,
        base_url="https://example.test",
        kis_app_key="app-key-123456",
        kis_app_secret="secret-abcdef",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )


def test_mask_sensitive_redacts_nested_values() -> None:
    payload = {
        "access_token": "token-value",
        "nested": {"appsecret": "secret-value", "CANO": "12345678"},
    }

    masked = mask_sensitive(payload)

    assert masked["access_token"] == "***REDACTED***"
    assert masked["nested"]["appsecret"] == "***REDACTED***"
    assert masked["nested"]["CANO"] == "***REDACTED***"


def test_setup_logger_creates_json_file_and_log_directory(tmp_path: Path) -> None:
    logger = setup_logger(_settings(), log_dir=tmp_path / "logs")

    logger.info(
        "api_result",
        extra={
            "event": {
                "endpoint": "/oauth2/tokenP",
                "tr_id": "token",
                "access_token": "token-value",
            }
        },
    )

    log_file = tmp_path / "logs" / "app.log"
    record = json.loads(log_file.read_text(encoding="utf-8").splitlines()[0])

    assert record["level"] == "INFO"
    assert record["message"] == "api_result"
    assert record["event"]["endpoint"] == "/oauth2/tokenP"
    assert record["event"]["access_token"] == "***REDACTED***"
    assert logger.level == logging.INFO
