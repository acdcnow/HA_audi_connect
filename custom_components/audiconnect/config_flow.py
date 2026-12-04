from __future__ import annotations

import base64
import logging
import secrets
from collections.abc import Mapping
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlparse

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .audi_connect_account import AudiConnectAccount
from .audi_services import AudiAuthError, AudiTokenRefreshError
from .const import (
    API_LEVELS,
    AUTH0_REDIRECT_URI,
    AUTH0_REFRESH_TOKEN_PREFIX,
    CONF_API_LEVEL,
    CONF_FILTER_VINS,
    CONF_LOGIN_METHOD,
    CONF_PASSWORD,
    CONF_REFRESH_AFTER_ACTION,
    CONF_REFRESH_TOKEN,
    CONF_REGION,
    CONF_SCAN_INITIAL,
    CONF_SCAN_INTERVAL,
    CONF_SPIN,
    CONF_UPDATE_SLEEP,
    CONF_USERNAME,
    DEFAULT_API_LEVEL,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    LOGIN_METHOD_AUTH0,
    LOGIN_METHOD_AUTO,
    LOGIN_METHOD_DEVICE,
    LOGIN_METHODS,
    MIN_UPDATE_INTERVAL,
    REGIONS,
    UPDATE_SLEEP,
    entry_login_method,
    resolve_login_method,
)

_LOGGER = logging.getLogger(__name__)

REGION_OPTIONS = {str(k): v for k, v in REGIONS.items()}
REGION_REVERSE = {v: k for k, v in REGIONS.items()}
CONF_CALLBACK_URL = "callback_url"


def _generate_auth0_pkce() -> tuple[str, str, str]:
    """Return a PKCE verifier, challenge and OAuth state."""
    verifier = secrets.token_urlsafe(48)
    digest = sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return verifier, challenge, secrets.token_urlsafe(24)


def _parse_auth0_callback(callback_url: str, expected_state: str) -> str:
    """Validate a myAudi callback and return its authorization code.

    Accepts the complete redirect URL, the redirect without its ``http://`` (a
    mobile browser hides the scheme), the bare query string, or only the code.
    A bare code carries no ``state``, but the PKCE verifier it is exchanged with
    binds it to this flow, so an unrelated string fails at the token endpoint
    instead of signing in to another account.
    """
    text = (callback_url or "").strip()
    if not text:
        raise ValueError("invalid_auth0_callback")

    if "://" not in text and "?" not in text and "#" not in text:
        # A bare authorization code (it may contain "=" padding), or a pasted
        # parameter list, which is parsed like a query below.
        looks_like_params = any(
            token in text for token in ("code=", "state=", "error=")
        )
        if not looks_like_params:
            if any(char.isspace() for char in text):
                raise ValueError("invalid_auth0_callback")
            return text
        text = "?" + text

    if text.startswith("localhost"):
        text = "http://" + text
    elif text.startswith("?"):
        text = AUTH0_REDIRECT_URI + text

    try:
        parsed = urlparse(text)
        scheme, hostname, port, path = (
            parsed.scheme,
            parsed.hostname,
            parsed.port,
            parsed.path,
        )
    except ValueError:
        # A malformed authority (a code pasted into the port position, say)
        # raises here, and the exception text can carry the pasted secret.
        raise ValueError("invalid_auth0_callback") from None

    expected = urlparse(AUTH0_REDIRECT_URI)
    if (scheme, hostname, port, path.rstrip("/")) != (
        expected.scheme,
        expected.hostname,
        expected.port,
        expected.path.rstrip("/"),
    ):
        raise ValueError("invalid_auth0_callback")

    # Some providers put the parameters in the fragment, so read it first and
    # let the query (where the code flow answers) win when both are present.
    params = parse_qs(parsed.fragment)
    params.update(parse_qs(parsed.query))
    if params.get("error"):
        raise ValueError("auth0_denied")
    state = (params.get("state") or [None])[0]
    code = (params.get("code") or [None])[0]
    if not state or not secrets.compare_digest(state, expected_state) or not code:
        raise ValueError("invalid_auth0_callback")
    return code


def _entry_has_credentials(entry_data: Mapping[str, Any], method: str) -> bool:
    """Return whether an entry already holds a credential for a sign-in method."""
    if method == LOGIN_METHOD_AUTH0:
        token = entry_data.get(CONF_REFRESH_TOKEN)
        return isinstance(token, str) and token.startswith(AUTH0_REFRESH_TOKEN_PREFIX)
    if method == LOGIN_METHOD_DEVICE:
        token = entry_data.get(CONF_REFRESH_TOKEN)
        return bool(token) and not str(token).startswith(AUTH0_REFRESH_TOKEN_PREFIX)
    return bool(entry_data.get(CONF_USERNAME) and entry_data.get(CONF_PASSWORD))


class AudiConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 4

    def __init__(self) -> None:
        self._flow_data: dict[str, Any] = {}
        self._connection: AudiConnectAccount | None = None
        self._device_code: str | None = None
        self._verification_uri: str | None = None
        self._user_code: str | None = None
        self._auth0_verifier: str | None = None
        self._auth0_state: str | None = None
        self._auth0_authorization_url: str | None = None
        self._reauth_entry: ConfigEntry | None = None
        self._reconfigure_entry: ConfigEntry | None = None

    def _build_connection(
        self, username: str | None = None, password: str | None = None
    ) -> AudiConnectAccount:
        session = async_get_clientsession(self.hass)
        return AudiConnectAccount(
            session=session,
            country=self._flow_data[CONF_REGION],
            spin=self._flow_data.get(CONF_SPIN),
            api_level=self._flow_data.get(CONF_API_LEVEL, DEFAULT_API_LEVEL),
            username=username,
            password=password,
        )

    async def _async_start_login(self) -> ConfigFlowResult:
        """Continue with the sign-in step the chosen method needs."""
        method = self._flow_data.get(CONF_LOGIN_METHOD)
        if method == LOGIN_METHOD_AUTH0:
            return await self.async_step_auth0()
        if method == LOGIN_METHOD_DEVICE:
            return await self.async_step_device()
        return await self.async_step_credentials()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            region = REGION_OPTIONS[user_input[CONF_REGION]]
            self._flow_data = {
                CONF_REGION: region,
                CONF_SPIN: user_input.get(CONF_SPIN),
                CONF_API_LEVEL: int(user_input[CONF_API_LEVEL]),
                CONF_SCAN_INTERVAL: max(
                    int(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_UPDATE_INTERVAL)),
                    MIN_UPDATE_INTERVAL,
                ),
                CONF_LOGIN_METHOD: resolve_login_method(
                    user_input.get(CONF_LOGIN_METHOD), region
                ),
            }
            return await self._async_start_login()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_SPIN): str,
                    vol.Required(CONF_REGION, default="1"): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                {"value": k, "label": v}
                                for k, v in REGION_OPTIONS.items()
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=DEFAULT_UPDATE_INTERVAL
                    ): NumberSelector(
                        NumberSelectorConfig(min=MIN_UPDATE_INTERVAL, mode="box")
                    ),
                    vol.Required(
                        CONF_API_LEVEL, default=str(API_LEVELS[DEFAULT_API_LEVEL])
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[str(level) for level in API_LEVELS],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_LOGIN_METHOD, default=LOGIN_METHOD_AUTO
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(LOGIN_METHODS),
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="login_method",
                        )
                    ),
                }
            ),
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Username/password sign-in, for regions without attestation."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input[CONF_USERNAME]
            password = user_input[CONF_PASSWORD]
            connection = self._build_connection(username, password)
            try:
                if await connection.try_login(False):
                    return await self._finish_password_login(username, password)
                errors["base"] = "invalid_credentials"
            except AudiAuthError as err:
                # Audi's attestation check answers "invalid assertion headers"
                # at the token exchange. Telling that user their password is
                # wrong sends them looking for a problem they do not have.
                message = str(err).lower()
                errors["base"] = (
                    "attestation_required"
                    if "assertion" in message or "attestation" in message
                    else "invalid_credentials"
                )
            except Exception:
                _LOGGER.exception("Audi password login failed")
                errors["base"] = "unexpected"

        step_id = (
            "reauth_credentials" if self._reauth_entry is not None else "credentials"
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME,
                        default=(user_input or {}).get(CONF_USERNAME, ""),
                    ): str,
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def _finish_password_login(
        self, username: str, password: str
    ) -> ConfigFlowResult:
        """Persist a username/password entry (or update it on reauth/reconfigure)."""
        if self._reconfigure_entry is not None:
            # The sign-in method or region changed, so the stored refresh token
            # (if any) belongs to a different flow and is dropped.
            data = {
                **self._reconfigure_entry.data,
                **self._flow_data,
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
            }
            data.pop(CONF_REFRESH_TOKEN, None)
            self.hass.config_entries.async_schedule_reload(
                self._reconfigure_entry.entry_id
            )
            return self.async_update_and_abort(self._reconfigure_entry, data=data)

        if self._reauth_entry is not None:
            # Schedule the reload ourselves: async_update_reload_and_abort is
            # deprecated (HA 2026.12) for entries that register an update
            # listener, which this integration does.
            self.hass.config_entries.async_schedule_reload(self._reauth_entry.entry_id)
            return self.async_update_and_abort(
                self._reauth_entry,
                data={
                    **self._reauth_entry.data,
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                },
            )

        await self.async_set_unique_id(username.lower())
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=username,
            data={
                **self._flow_data,
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
            },
        )

    async def _async_ensure_auth0_url(self) -> bool:
        """Make sure a sign-in URL exists; return False when Audi refused one."""
        if self._auth0_authorization_url is not None:
            return True
        try:
            verifier, challenge, state = _generate_auth0_pkce()
            self._auth0_authorization_url = (
                await self._connection.get_auth0_authorization_url(challenge, state)
            )
        except Exception:
            _LOGGER.exception("Audi Auth0 authorization failed")
            return False
        self._auth0_verifier = verifier
        self._auth0_state = state
        return True

    async def async_step_auth0(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Interactive Auth0 login using the myAudi PKCE client."""
        errors: dict[str, str] = {}
        if self._connection is None:
            self._connection = self._build_connection()

        if not await self._async_ensure_auth0_url():
            return self.async_abort(reason="auth0_auth_failed")

        if user_input is not None:
            assert self._auth0_state is not None
            assert self._auth0_verifier is not None
            try:
                code = _parse_auth0_callback(
                    user_input[CONF_CALLBACK_URL], self._auth0_state
                )
            except ValueError as err:
                errors["base"] = str(err)
            else:
                try:
                    await self._connection.login_with_auth0_code(
                        code, self._auth0_verifier
                    )
                except (AudiAuthError, AudiTokenRefreshError):
                    # The code is single use, so the link that produced it is
                    # spent. Clear it to have the re-rendered form show a new
                    # authorize URL instead of one that can only fail again.
                    self._auth0_authorization_url = None
                    self._auth0_state = None
                    self._auth0_verifier = None
                    errors["base"] = "auth0_auth_failed"
                except Exception:
                    _LOGGER.exception("Audi Auth0 token exchange failed")
                    errors["base"] = "unexpected"
                else:
                    return await self._finish_token_login()

        if not await self._async_ensure_auth0_url():
            return self.async_abort(reason="auth0_auth_failed")

        step_id = "reauth_auth0" if self._reauth_entry is not None else "auth0"
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CALLBACK_URL,
                        default=(user_input or {}).get(CONF_CALLBACK_URL, ""),
                    ): TextSelector()
                }
            ),
            description_placeholders={
                "authorization_url": self._auth0_authorization_url or ""
            },
            errors=errors,
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Device Authorization Grant: show a code/URL, then poll for approval."""
        errors: dict[str, str] = {}

        if self._connection is None:
            self._connection = self._build_connection()

        if self._device_code is None:
            try:
                response = await self._connection.request_device_code()
            except Exception:
                _LOGGER.exception("Audi device authorization request failed")
                return self.async_abort(reason="device_auth_failed")
            self._device_code = response["device_code"]
            self._verification_uri = response.get(
                "verification_uri_complete"
            ) or response.get("verification_uri")
            self._user_code = response.get("user_code")

        if user_input is not None:
            try:
                status = await self._connection.poll_device_token(self._device_code)
            except Exception:
                _LOGGER.exception("Audi device token poll failed")
                status = None
                errors["base"] = "device_auth_failed"
            if status == "ok":
                return await self._finish_token_login()
            if status in ("authorization_pending", "slow_down"):
                errors["base"] = "authorization_pending"
            elif status == "expired":
                # Code timed out; mint a fresh one and show it again.
                self._device_code = None
                return await self.async_step_device()
            elif status is not None:
                errors["base"] = "device_auth_failed"

        step_id = "reauth_confirm" if self._reauth_entry is not None else "device"
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({}),
            description_placeholders={
                "verification_uri": self._verification_uri or "",
                "user_code": self._user_code or "",
            },
            errors=errors,
        )

    async def _finish_token_login(self) -> ConfigFlowResult:
        assert self._connection is not None
        refresh_token = self._connection.refresh_token
        if not refresh_token:
            # Approved but no refresh token issued; do not persist a dead entry.
            return self.async_abort(reason="device_auth_failed")

        if self._reconfigure_entry is not None:
            # A reconfigure that switched sign-in method: the entry data is
            # replaced, not merged, so nothing from the old method survives.
            data = {
                **self._reconfigure_entry.data,
                **self._flow_data,
                CONF_REFRESH_TOKEN: refresh_token,
            }
            data.pop(CONF_USERNAME, None)
            data.pop(CONF_PASSWORD, None)
            self.hass.config_entries.async_schedule_reload(
                self._reconfigure_entry.entry_id
            )
            return self.async_update_and_abort(self._reconfigure_entry, data=data)

        if self._reauth_entry is not None:
            # Schedule the reload ourselves (see _finish_password_login). A
            # token reauth only changes the refresh token, which the
            # update listener deliberately ignores, so the reload has to be
            # scheduled here explicitly.
            self.hass.config_entries.async_schedule_reload(self._reauth_entry.entry_id)
            return self.async_update_and_abort(
                self._reauth_entry,
                data={
                    **self._reauth_entry.data,
                    CONF_REFRESH_TOKEN: refresh_token,
                },
            )

        identifier = self._connection.account_identifier()
        if identifier:
            await self.async_set_unique_id(identifier.lower())
            self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=identifier or "Audi Connect",
            data={**self._flow_data, CONF_REFRESH_TOKEN: refresh_token},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._reauth_entry = self._get_reauth_entry()
        self._flow_data = {
            CONF_REGION: self._reauth_entry.data.get(CONF_REGION),
            CONF_SPIN: self._reauth_entry.data.get(CONF_SPIN),
            CONF_API_LEVEL: self._reauth_entry.data.get(
                CONF_API_LEVEL, DEFAULT_API_LEVEL
            ),
            CONF_LOGIN_METHOD: entry_login_method(self._reauth_entry.data),
        }
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._reauth_entry is not None
        method = entry_login_method(self._reauth_entry.data)
        if method == LOGIN_METHOD_AUTH0:
            return await self.async_step_auth0(user_input)
        if method == LOGIN_METHOD_DEVICE:
            return await self.async_step_device(user_input)
        return await self.async_step_credentials(user_input)

    async def async_step_reauth_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reauth form id for the credentials path (see async_step_credentials)."""
        return await self.async_step_credentials(user_input)

    async def async_step_reauth_auth0(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reauth form id for the Auth0 path."""
        return await self.async_step_auth0(user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        reconfigure_entry = self._get_reconfigure_entry()
        self._reconfigure_entry = reconfigure_entry
        current_method = entry_login_method(reconfigure_entry.data)

        if user_input is not None:
            region = REGION_OPTIONS[user_input[CONF_REGION]]
            method = resolve_login_method(
                user_input.get(CONF_LOGIN_METHOD, current_method), region
            )
            self._flow_data = {
                CONF_SPIN: user_input.get(CONF_SPIN),
                CONF_REGION: region,
                CONF_API_LEVEL: int(user_input[CONF_API_LEVEL]),
                CONF_LOGIN_METHOD: method,
            }
            if method != current_method or not _entry_has_credentials(
                reconfigure_entry.data, method
            ):
                # A different method — or one the entry holds no credential for
                # — has to sign in now; saving it otherwise leaves an entry that
                # cannot authenticate (a password entry moved to Auth0, say).
                return await self._async_start_login()

            # Schedule the reload ourselves (see _finish_password_login).
            self.hass.config_entries.async_schedule_reload(reconfigure_entry.entry_id)
            return self.async_update_and_abort(
                reconfigure_entry,
                data_updates={
                    CONF_SPIN: self._flow_data[CONF_SPIN],
                    CONF_REGION: region,
                    CONF_API_LEVEL: self._flow_data[CONF_API_LEVEL],
                    CONF_LOGIN_METHOD: method,
                },
            )

        current_region = reconfigure_entry.data.get(CONF_REGION, "DE")
        current_region_key = str(REGION_REVERSE.get(current_region, 1))

        return self.async_show_form(
            step_id="reconfigure",
            # 2.2.0 interpolated {username} into the reconfigure description.
            # A browser session from before the update still has that string
            # cached, and rendering it without the value fails hard (formatjs
            # MISSING_VALUE), leaving an empty dialog. Keep providing it.
            description_placeholders={"username": reconfigure_entry.title},
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SPIN,
                        # The S-PIN is optional, and an entry created without one
                        # stores None (not a missing key), so the "" fallback of
                        # .get() never applies. Coerce it, or the str validator
                        # rejects the default with "expected str".
                        default=reconfigure_entry.data.get(CONF_SPIN) or "",
                    ): str,
                    vol.Required(
                        CONF_REGION, default=current_region_key
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                {"value": k, "label": v}
                                for k, v in REGION_OPTIONS.items()
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_API_LEVEL,
                        default=str(
                            reconfigure_entry.data.get(
                                CONF_API_LEVEL, API_LEVELS[DEFAULT_API_LEVEL]
                            )
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[str(level) for level in API_LEVELS],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_LOGIN_METHOD, default=current_method
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(LOGIN_METHODS),
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="login_method",
                        )
                    ),
                }
            ),
        )

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowHandler:
        return OptionsFlowHandler()


class OptionsFlowHandler(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = max(
                int(user_input[CONF_SCAN_INTERVAL]), MIN_UPDATE_INTERVAL
            )
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INITIAL,
                        default=self.config_entry.options.get(CONF_SCAN_INITIAL, True),
                    ): bool,
                    vol.Required(
                        CONF_REFRESH_AFTER_ACTION,
                        default=self.config_entry.options.get(
                            CONF_REFRESH_AFTER_ACTION, False
                        ),
                    ): bool,
                    vol.Required(
                        CONF_UPDATE_SLEEP,
                        default=self.config_entry.options.get(
                            CONF_UPDATE_SLEEP, UPDATE_SLEEP
                        ),
                    ): NumberSelector(NumberSelectorConfig(min=0, mode="box")),
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL,
                            self.config_entry.data.get(
                                CONF_SCAN_INTERVAL, DEFAULT_UPDATE_INTERVAL
                            ),
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(min=MIN_UPDATE_INTERVAL, mode="box")
                    ),
                    vol.Optional(
                        CONF_FILTER_VINS,
                        default=self.config_entry.options.get(
                            CONF_FILTER_VINS,
                            self.config_entry.data.get(CONF_FILTER_VINS, ""),
                        ),
                    ): TextSelector(),
                }
            ),
        )


__all__ = ["AudiConfigFlow", "OptionsFlowHandler"]
