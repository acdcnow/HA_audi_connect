# Changelog

All notable changes to this fork are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions match the git tags.

This is `acdcnow`'s fork of
[audiconnect/audi_connect_ha](https://github.com/audiconnect/audi_connect_ha).
Upstream changes are listed here once this fork picks them up. Releases from before this
file existed are in the
[GitHub releases](https://github.com/acdcnow/HA_audi_connect/releases).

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
