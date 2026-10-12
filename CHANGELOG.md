# Changelog

All notable changes to this fork are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions match the git tags.

This is `acdcnow`'s fork of
[audiconnect/audi_connect_ha](https://github.com/audiconnect/audi_connect_ha).
Upstream changes are listed here once this fork picks them up. Releases from before this
file existed are in the
[GitHub releases](https://github.com/acdcnow/HA_audi_connect/releases).

## [v2.5.1b4] - 2026-10-12

Supersedes `v2.5.1b3`, which carried the same auth fix but reported its failures
badly enough to be actively misleading. The version number is bumped rather than
reusing `2.5.1b3` because HACS compares versions: code changed under an unchanged
version is never offered as an update, so the fix would not reach you.

### Fixed

- **`try_login` no longer tells you to reconfigure the integration.** It said
  "Your stored credentials may no longer be valid; reconfigure the Audi Connect
  integration to sign in again" for every exception that reached it. Nothing
  reaching it can be a credential problem: `AudiAuthError` is re-raised above it
  and never arrives. So the advice was wrong every single time it appeared, and
  following it deletes a working config entry that cannot be recreated while
  logins are being refused. It now reports that the entry is being kept.

### Added

- **Refresh rejections now carry the HTTP status**, and the response body is
  logged at debug level. `_raise_refresh_rejected` was discarding the status, so
  a request that was refused and a failure behind the BFF looked identical. A
  rejection now reads
  `Token refresh rejected: unexpected error from upstream (HTTP 400)` with a
  matching body line, without needing `DEBUG_VERBOSE`.

### Changed

- The `_idk_assertion_headers` docstring no longer claims that
  `X-Assertion: "0"` is what lets an off-device client through. That was a
  guess. It now records what was measured: adding the headers moved a refresh
  from `{"error":"invalid assertion headers"}` (37-byte body) to
  `{"error":"unexpected error from upstream"}` (42 bytes), so the header check
  now passes and the failure sits further in.
- Recorded alongside it that `idkClientIDAndroidLive`, the field
  `_discover_endpoints` reads to pick up a dynamic client id, is absent from the
  market configuration at every version tested (`4.23.1`, `4.33.0`, `5.2.2`), so
  the hardcoded fallback is the only client id this integration has ever used.
  The `403 unauthorized_client` on the `device_code` grant is therefore about
  that client id, and is a separate problem from the assertion headers.

## [v2.5.1b3] - 2026-10-12

### Fixed

- **Token refresh rejected with `invalid assertion headers`.** On 2026-10-12 the CARIAD IDK
  token endpoint began rejecting the `refresh_token` grant with
  `400 {"error":"invalid assertion headers"}`, and a fresh login with
  `403 unauthorized_client`. Both grants now send the IDK app-assertion headers the client
  needs to be accepted: `X-QMAuth`, `X-Platform: android`,
  `X-Android-Package-Name: de.myaudi.mobile.assistant` and `X-Assertion: 0`. They are applied
  to every grant that talks to the token endpoint, so a refresh, a device-code poll and a
  code exchange all present the same identity. This mirrors the fix made in `evcc-io/evcc`
  for the identical error.
- `invalid_grant` still prompts for reauthentication, but every other rejection is now
  treated as retryable, so a transient CARIAD problem no longer discards a working config
  entry.

> [!Warning]
> While this error is showing, **do not delete and re-add the config entry**. Re-adding
> cannot succeed when logins are being rejected, and the entry is the only thing holding the
> working refresh token.

### Added

- **12 V battery voltage** and a **12 V battery low** binary sensor that trips below 11.5 V,
  read from `lvBattery`.
- **Battery state of health** (%) and **usable battery capacity** (kWh), from the newly
  requested `batteryHealthState` job.
- **Battery support state**, from `batterySupport`.
- **Connection online** and **daily power budget available**, from
  `readiness.readinessStatus.value.connectionState`. The power budget reads off when the
  telematics modem is rationing wake-ups to protect the 12 V battery, which is the car
  explaining its own thin and late polls rather than a fault.
- **Tyre pressure warning**, from `tyrePressure`.
- `tools/audi_payload_paths.py`: an offline analyser for the vehicle payload. It lists the
  exact dotted path of every leaf and marks the ones the integration does not read, so what
  else the car reports can be answered from a captured poll instead of by guessing at paths.
  It does not contact CARIAD, import the integration, or touch Home Assistant.

### Changed

- `batteryHealthState` and `tyrePressure` are now requested in the `selectivestatus` call.
  `selectivestatus` is a single request however many jobs are asked for, so reading the
  blocks that were already arriving — `lvBattery`, `readiness`, `batterySupport` — costs no
  additional requests or API quota.
- Entities are created only for paths confirmed against a real payload. The per-wheel tyre
  pressures and the `activeVentilation` and `vehicleHealthWarnings` blocks are deliberately
  left unread: a path that is off by one segment produces a sensor that silently never
  updates rather than an error, so it is not worth guessing at.
