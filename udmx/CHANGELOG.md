# Changelog

All notable changes to the **USB DMX512 (Lixada/uDMX)** app will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.8] - 2026-12-07

### Changed

- Updated default `refresh_rate` from `30` Hz to `0` (send only on change) and raised the maximum allowed `refresh_rate` from `44` to `100` Hz.
- Updated default `chunk_size` from `8` to `1`.

## [0.1.7] - 2026-12-07

### Breaking Changes

- Renamed configuration option `startup_channel_value` to `fallback_channel_value`. Existing configurations using `startup_channel_value` should update the option name.

### Changed

- On startup, the app now waits up to 5 seconds for retained MQTT states or commands before applying `fallback_channel_value` to lights without a retained state.
- Prevented MQTT reconnects from resetting active light states.

## [0.1.6] - 2026-12-07

### Added

- Made the startup DMX channel value configurable via `startup_channel_value` (0–255, default `10`).

## [0.1.5] - 2026-12-07

### Added

- Support for smooth light fades using Home Assistant's `transition` parameter.

## [0.1.4] - 2026-12-07

### Added

- Initial DMX channel value handling and startup state restoration from MQTT.

## [0.1.3] - 2026-10-15

### Fixed

- Added return-code validation and retry logic for USB `ctrl_transfer` calls to improve transmission reliability.

## [0.1.2] - 2026-09-28

### Added

- Automatic USB adapter reconnection when the device disconnects or encounters USB errors.

## [0.1.1] - 2026-09-25

### Changed

- Shortened MQTT discovery `object_id` values for cleaner Home Assistant entity IDs.

## [0.1.0] - 2026-09-25

### Added

- Initial release of the **USB DMX512 (Lixada/uDMX)** Home Assistant app.
- Direct uDMX (Anyma) USB control via `libusb`/PyUSB.
- MQTT discovery for `single`, `cct`, `rgb`, and `rgbcct` DMX512 light fixtures, with automatic Supervisor MQTT broker discovery.
