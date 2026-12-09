# HomeAssistant UsbDMX Application

A Home Assistant **add-on** (formerly known as a "hass.io addon") that drives a
DMX512 universe through a cheap USB-to-DMX interface (e.g. **Lixada USB
DMX512**) using `libusb` via [PyUSB](https://github.com/pyusb/pyusb). It talks
to the widely cloned **uDMX (Anyma) protocol**, so most generic
uDMX-compatible adapters (VID `16C0` / PID `05DC`) should work.

It runs as a standalone add-on rather than a custom integration because Home
Assistant OS's Core container does not ship `libusb` and does not allow
installing arbitrary system packages; the add-on's own Docker image installs
`libusb` itself. Configured light fixtures are exposed to Home Assistant as
regular `light` entities through **MQTT discovery** (no custom component
required - just the built-in MQTT integration).

## Features

- Talks directly to the uDMX-protocol adapter via `libusb`/PyUSB.
- Publishes fixtures as Home Assistant `light` entities via MQTT discovery:
  - **Single** – one dimmable channel.
  - **CCT** – tunable white, 2 channels (cold white, warm white).
  - **RGB** – 3 channels (red, green, blue).
  - **RGBCCT** – 5 channels (red, green, blue, cold white, warm white).
- Smooth **transitions**: supports Home Assistant's `transition` parameter (duration in seconds to fade to the target state).
- Configurable refresh behavior: periodic full-universe resend (`refresh_rate`)
  or send-only-on-change (`refresh_rate: 0`), and configurable USB transfer
  chunking (`chunk_size`, `0` = send the whole range in one transfer).

## Installation

1. In Home Assistant, go to **Settings → Add-ons → Add-on Store → ⋮ →
   Repositories**, and add this repository's URL.
2. Install the **USB DMX512 (Lixada/uDMX)** add-on that appears in the store.
3. Configure the add-on: USB vendor/product ID, MQTT broker connection, and
   the list of light fixtures (name, mode, DMX start channel).
4. Start the add-on. The configured lights will appear in Home Assistant once
   MQTT discovery messages are published.

### Beta channel

To test upcoming versions before they reach the stable release, add this
repository URL with the `#beta` suffix in Home Assistant:

```text
https://github.com/StanislavBelehradek/HomeAssistant-uDMX#beta
```

The beta channel appears as **Home Assistant uDMX application (beta)** so you
can distinguish it from the stable repository.

On startup, the add-on connects to MQTT and restores lights to their last
retained MQTT states, including OFF, brightness, and color. If no retained state
or command is received for a light within 5 seconds, each channel of that light
is set to `fallback_channel_value` of 255 (default `10`). The MQTT broker must
retain its messages across restarts for restoration to work. A light without a
retained state remains at the fallback values; its Home Assistant state remains
unknown until the first command. MQTT reconnects do not reset lights.

## Configuration

| Option | Description |
| --- | --- |
| `vendor_id` / `product_id` | USB IDs of the adapter (hex). Defaults `16C0`/`05DC` match the common uDMX clone firmware. |
| `refresh_rate` | Hz at which the full DMX universe is resent. `0` = send only on change. |
| `chunk_size` | Max channels per USB control transfer. `0` = send the whole range in one transfer. |
| `fallback_channel_value` | Fallback DMX channel value (0–255) applied 5 seconds after startup if no state is received from MQTT (default `10`; `0` sets lights `OFF`). |
| `mqtt_host` / `mqtt_port` / `mqtt_username` / `mqtt_password` | Fallback MQTT broker connection details, only used if the Supervisor-managed broker (see below) isn't available. |
| `discovery_prefix` | MQTT discovery prefix configured in the Home Assistant MQTT integration (default `homeassistant`). |
| `lights` | List of fixtures: `name`, `mode` (`single`, `cct`, `rgb`, `rgbcct`), `start_channel` (1-512). |

### MQTT broker discovery

This add-on requests the `mqtt` Supervisor service (`services: ["mqtt:want"]`),
so if you have the official Mosquitto broker add-on (or another add-on
providing the MQTT service) installed, the broker host/port/credentials are
picked up automatically - no manual configuration needed. The `mqtt_host` /
`mqtt_port` / `mqtt_username` / `mqtt_password` options are only used as a
fallback when no such service is available (e.g. an external broker).

## Requirements

- The Home Assistant **MQTT integration**, backed by a broker (e.g. the
  official Mosquitto add-on), must already be set up.
- The USB DMX adapter must be plugged into the host running Home Assistant
  OS/Supervised; the add-on requests USB access (`usb: true`) automatically.

