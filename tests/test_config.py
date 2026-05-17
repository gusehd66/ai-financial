from pathlib import Path

import pytest

from src.config import DEFAULT_TARGET_ETFS, Settings, load_settings


def test_load_settings_reads_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DRY_RUN=false",
                "BASE_URL=https://example.test",
                "KIS_APP_KEY=app-key",
                "KIS_APP_SECRET=app-secret",
                "ACCOUNT_NO=12345678",
                "ACCOUNT_PRODUCT_CODE=01",
                "TARGET_ETFS=069500, 360750",
                "REALTIME_QUOTES_ENABLED=false",
                "KIS_WS_BASE_URL=ws://example.test:21000",
            ]
        ),
        encoding="utf-8",
    )

    settings = load_settings(env_file)

    assert settings.dry_run is False
    assert settings.base_url == "https://example.test"
    assert settings.kis_app_key == "app-key"
    assert settings.kis_app_secret == "app-secret"
    assert settings.account_no == "12345678"
    assert settings.account_product_code == "01"
    assert settings.target_etfs == ("069500", "360750")
    assert settings.realtime_quotes_enabled is False
    assert settings.kis_ws_base_url == "ws://example.test:21000"


def test_dry_run_defaults_to_true_when_missing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    settings = load_settings(env_file)

    assert settings.dry_run is True


def test_validate_api_credentials_fails_before_api_call() -> None:
    settings = Settings(
        dry_run=True,
        base_url="https://example.test",
        kis_app_key="",
        kis_app_secret="secret",
        account_no="12345678",
        account_product_code="01",
        target_etfs=("069500",),
    )

    with pytest.raises(ValueError, match="KIS_APP_KEY"):
        settings.validate_api_credentials()


def test_target_etfs_fall_back_to_default_candidates(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DRY_RUN=true\n", encoding="utf-8")

    settings = load_settings(env_file)

    assert settings.target_etfs == DEFAULT_TARGET_ETFS


def test_realtime_quotes_defaults_to_enabled_with_environment_ws_url(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("BASE_URL=https://openapi.koreainvestment.com:9443\n", encoding="utf-8")

    settings = load_settings(env_file)

    assert settings.realtime_quotes_enabled is True
    assert settings.kis_ws_base_url == "ws://ops.koreainvestment.com:21000"
