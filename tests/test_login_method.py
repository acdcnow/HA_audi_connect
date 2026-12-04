"""Tests for sign-in method selection and the config-flow routing it drives."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.audiconnect import async_migrate_entry
from custom_components.audiconnect.audi_services import AudiAuthError
from custom_components.audiconnect.config_flow import (
    AudiConfigFlow,
    _entry_has_credentials,
    _parse_auth0_callback,
)
from custom_components.audiconnect.const import (
    CONF_API_LEVEL,
    CONF_LOGIN_METHOD,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_REGION,
    CONF_SPIN,
    CONF_USERNAME,
    LOGIN_METHOD_AUTH0,
    LOGIN_METHOD_AUTO,
    LOGIN_METHOD_CREDENTIALS,
    LOGIN_METHOD_DEVICE,
    entry_login_method,
    resolve_login_method,
)


class FakeConnection:
    refresh_token = "auth0:refresh-token"

    def __init__(self) -> None:
        self.exchanges: list[tuple[str, str]] = []

    async def get_auth0_authorization_url(self, code_challenge: str, state: str) -> str:
        return f"https://login.example/?challenge={code_challenge}&state={state}"

    async def login_with_auth0_code(self, code: str, verifier: str) -> None:
        self.exchanges.append((code, verifier))

    async def request_device_code(self) -> dict[str, Any]:
        return {
            "device_code": "device-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://identity.example/device",
        }


class RejectingConnection(FakeConnection):
    async def login_with_auth0_code(self, code: str, verifier: str) -> None:
        raise AudiAuthError("invalid assertion headers")


class FakeEntry:
    entry_id = "entry-1"

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.version = 4
        self.options: dict[str, Any] = {}


class FakeConfigEntries:
    def __init__(self) -> None:
        self.reloads: list[str] = []

    def async_schedule_reload(self, entry_id: str) -> None:
        self.reloads.append(entry_id)


class FakeHass:
    def __init__(self) -> None:
        self.config_entries = FakeConfigEntries()


@pytest.mark.parametrize(
    ("method", "region", "expected"),
    [
        (None, "DE", LOGIN_METHOD_AUTH0),
        (LOGIN_METHOD_AUTO, "DE", LOGIN_METHOD_AUTH0),
        (LOGIN_METHOD_CREDENTIALS, "DE", LOGIN_METHOD_AUTH0),
        (LOGIN_METHOD_DEVICE, "CA", LOGIN_METHOD_AUTH0),
        (None, "US", LOGIN_METHOD_CREDENTIALS),
        (LOGIN_METHOD_AUTO, "US", LOGIN_METHOD_CREDENTIALS),
        (LOGIN_METHOD_CREDENTIALS, "US", LOGIN_METHOD_CREDENTIALS),
        (LOGIN_METHOD_DEVICE, "US", LOGIN_METHOD_DEVICE),
        (LOGIN_METHOD_AUTH0, "US", LOGIN_METHOD_AUTH0),
    ],
)
def test_resolve_login_method(method, region, expected) -> None:
    assert resolve_login_method(method, region) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({CONF_REFRESH_TOKEN: "auth0:token", CONF_REGION: "US"}, LOGIN_METHOD_AUTH0),
        ({CONF_REFRESH_TOKEN: "idk-token", CONF_REGION: "US"}, LOGIN_METHOD_DEVICE),
        (
            {CONF_USERNAME: "u", CONF_PASSWORD: "p", CONF_REGION: "US"},
            LOGIN_METHOD_CREDENTIALS,
        ),
        ({CONF_REGION: "US"}, LOGIN_METHOD_CREDENTIALS),
        ({CONF_REGION: "DE"}, LOGIN_METHOD_AUTH0),
        (
            {CONF_LOGIN_METHOD: LOGIN_METHOD_AUTH0, CONF_REGION: "US"},
            LOGIN_METHOD_AUTH0,
        ),
        (
            {
                CONF_LOGIN_METHOD: LOGIN_METHOD_DEVICE,
                CONF_REFRESH_TOKEN: "auth0:token",
                CONF_REGION: "DE",
            },
            LOGIN_METHOD_AUTH0,
        ),
    ],
)
def test_entry_login_method(data, expected) -> None:
    assert entry_login_method(data) == expected


def test_entry_has_credentials() -> None:
    assert _entry_has_credentials({CONF_REFRESH_TOKEN: "auth0:t"}, LOGIN_METHOD_AUTH0)
    assert not _entry_has_credentials({CONF_REFRESH_TOKEN: "idk"}, LOGIN_METHOD_AUTH0)
    assert _entry_has_credentials({CONF_REFRESH_TOKEN: "idk"}, LOGIN_METHOD_DEVICE)
    assert not _entry_has_credentials(
        {CONF_REFRESH_TOKEN: "auth0:t"}, LOGIN_METHOD_DEVICE
    )
    assert _entry_has_credentials(
        {CONF_USERNAME: "u", CONF_PASSWORD: "p"}, LOGIN_METHOD_CREDENTIALS
    )
    assert not _entry_has_credentials({CONF_USERNAME: "u"}, LOGIN_METHOD_CREDENTIALS)


@pytest.mark.parametrize(
    "callback",
    [
        "http://localhost:8080/myaudi-callback?code=c0de&state=st",
        "localhost:8080/myaudi-callback?code=c0de&state=st",
        "?code=c0de&state=st",
        "code=c0de&state=st",
        "http://localhost:8080/myaudi-callback#code=c0de&state=st",
    ],
)
def test_callback_accepts_the_usual_pastes(callback) -> None:
    assert _parse_auth0_callback(callback, "st") == "c0de"


def test_callback_accepts_a_bare_code() -> None:
    assert _parse_auth0_callback("  c0de-only  ", "st") == "c0de-only"


async def test_user_step_routes_by_region(monkeypatch) -> None:
    flow = AudiConfigFlow()
    monkeypatch.setattr(flow, "_build_connection", lambda *a, **k: FakeConnection())

    form = await flow.async_step_user(
        {
            CONF_REGION: "1",
            CONF_API_LEVEL: "1",
            "scan_interval": 15,
            CONF_LOGIN_METHOD: LOGIN_METHOD_AUTO,
        }
    )
    assert form["step_id"] == "auth0"

    flow = AudiConfigFlow()
    monkeypatch.setattr(flow, "_build_connection", lambda *a, **k: FakeConnection())
    form = await flow.async_step_user(
        {
            CONF_REGION: "3",
            CONF_API_LEVEL: "1",
            "scan_interval": 15,
            CONF_LOGIN_METHOD: LOGIN_METHOD_AUTO,
        }
    )
    assert form["step_id"] == "credentials"


async def test_user_step_offers_the_device_code_outside_auth0_regions(
    monkeypatch,
) -> None:
    flow = AudiConfigFlow()
    monkeypatch.setattr(flow, "_build_connection", lambda *a, **k: FakeConnection())

    form = await flow.async_step_user(
        {
            CONF_REGION: "3",
            CONF_API_LEVEL: "1",
            "scan_interval": 15,
            CONF_LOGIN_METHOD: LOGIN_METHOD_DEVICE,
        }
    )

    assert form["step_id"] == "device"
    assert flow._user_code == "ABCD-EFGH"


async def test_failed_exchange_issues_a_fresh_link() -> None:
    flow = AudiConfigFlow()
    flow._connection = RejectingConnection()

    first = await flow.async_step_auth0()
    first_url = first["description_placeholders"]["authorization_url"]
    used_state = flow._auth0_state
    assert used_state is not None

    result = await flow.async_step_auth0(
        {
            "callback_url": "http://localhost:8080/myaudi-callback"
            f"?code=used-code&state={used_state}"
        }
    )

    assert result["errors"]["base"] == "auth0_auth_failed"
    # The re-rendered form already carries a new sign-in link, not the spent one.
    assert result["description_placeholders"]["authorization_url"] != first_url
    assert flow._auth0_state != used_state


async def test_bad_paste_keeps_the_same_link() -> None:
    flow = AudiConfigFlow()
    flow._connection = FakeConnection()

    first = await flow.async_step_auth0()
    first_url = first["description_placeholders"]["authorization_url"]

    result = await flow.async_step_auth0({"callback_url": "not a redirect"})

    assert result["errors"]["base"] == "invalid_auth0_callback"
    assert flow._auth0_authorization_url == first_url


async def test_reconfigure_switching_to_auth0_replaces_the_entry_data(
    monkeypatch,
) -> None:
    flow = AudiConfigFlow()
    flow.hass = FakeHass()
    flow._connection = FakeConnection()
    flow._reconfigure_entry = FakeEntry(
        {
            CONF_REGION: "US",
            CONF_API_LEVEL: 1,
            CONF_LOGIN_METHOD: LOGIN_METHOD_CREDENTIALS,
            CONF_USERNAME: "owner@example.com",
            CONF_PASSWORD: "secret",
            CONF_SPIN: "1234",
        }
    )
    flow._flow_data = {
        CONF_REGION: "DE",
        CONF_API_LEVEL: 1,
        CONF_LOGIN_METHOD: LOGIN_METHOD_AUTH0,
        CONF_SPIN: "1234",
    }
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        flow,
        "async_update_and_abort",
        lambda entry, **kwargs: captured.update(kwargs) or {"type": "abort"},
    )

    result = await flow._finish_token_login()

    assert result == {"type": "abort"}
    assert captured["data"][CONF_REFRESH_TOKEN] == "auth0:refresh-token"
    assert captured["data"][CONF_REGION] == "DE"
    assert captured["data"][CONF_LOGIN_METHOD] == LOGIN_METHOD_AUTH0
    assert CONF_USERNAME not in captured["data"]
    assert CONF_PASSWORD not in captured["data"]
    assert flow.hass.config_entries.reloads == ["entry-1"]


async def test_reconfigure_switching_to_credentials_drops_the_token(
    monkeypatch,
) -> None:
    flow = AudiConfigFlow()
    flow.hass = FakeHass()
    flow._reconfigure_entry = FakeEntry(
        {
            CONF_REGION: "US",
            CONF_API_LEVEL: 1,
            CONF_LOGIN_METHOD: LOGIN_METHOD_DEVICE,
            CONF_REFRESH_TOKEN: "idk-token",
        }
    )
    flow._flow_data = {
        CONF_REGION: "US",
        CONF_API_LEVEL: 1,
        CONF_LOGIN_METHOD: LOGIN_METHOD_CREDENTIALS,
        CONF_SPIN: None,
    }
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        flow,
        "async_update_and_abort",
        lambda entry, **kwargs: captured.update(kwargs) or {"type": "abort"},
    )

    await flow._finish_password_login("owner@example.com", "secret")

    assert captured["data"][CONF_USERNAME] == "owner@example.com"
    assert captured["data"][CONF_PASSWORD] == "secret"
    assert CONF_REFRESH_TOKEN not in captured["data"]
    assert flow.hass.config_entries.reloads == ["entry-1"]


class MigratingEntry:
    entry_id = "entry-1"

    def __init__(self, version: int, data: dict[str, Any]) -> None:
        self.version = version
        self.data = data
        self.options: dict[str, Any] = {}


class MigratingConfigEntries:
    def async_update_entry(self, entry, **kwargs) -> None:
        for key in ("version", "data", "options"):
            if key in kwargs:
                setattr(entry, key, kwargs[key])


class MigratingHass:
    def __init__(self) -> None:
        self.config_entries = MigratingConfigEntries()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({CONF_REGION: "DE", CONF_REFRESH_TOKEN: "auth0:token"}, LOGIN_METHOD_AUTH0),
        ({CONF_REGION: "US", CONF_REFRESH_TOKEN: "idk-token"}, LOGIN_METHOD_DEVICE),
        (
            {CONF_REGION: "US", CONF_USERNAME: "u", CONF_PASSWORD: "p"},
            LOGIN_METHOD_CREDENTIALS,
        ),
        ({CONF_REGION: "DE"}, LOGIN_METHOD_AUTH0),
        ({CONF_REGION: "US"}, LOGIN_METHOD_CREDENTIALS),
    ],
)
async def test_migration_records_the_sign_in_method(data, expected) -> None:
    entry = MigratingEntry(3, dict(data))

    assert await async_migrate_entry(MigratingHass(), entry) is True

    assert entry.version == 4
    assert entry.data[CONF_LOGIN_METHOD] == expected
