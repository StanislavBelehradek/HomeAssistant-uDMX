# Home Assistant App: USB DMX512 (Lixada/uDMX)

Control DMX512 lighting fixtures through a uDMX-compatible USB-to-DMX adapter (such as the **Lixada USB DMX512**, VID `16C0` / PID `05DC`) and expose them to Home Assistant as `light` entities via **MQTT discovery**.

## Prerequisites

Before starting this app, ensure the following external requirements are in place:

1. **MQTT Integration & Broker**: The Home Assistant **MQTT** integration must be configured and connected to a broker (such as the official **Mosquitto broker** app). For startup state restoration to work, the MQTT broker must persist retained messages across restarts.
2. **USB DMX Adapter**: Plug a uDMX-compatible USB-to-DMX adapter into the host running Home Assistant OS or Supervised, and connect your DMX512 fixtures.

## Installation & Setup

1. Install the **USB DMX512 (Lixada/uDMX)** app from the repository.
2. Open the **Configuration** tab and define your fixtures under `lights` (each with a `name`, `mode`, and `start_channel`).
3. Verify `vendor_id` and `product_id` match your USB adapter (the defaults `16C0` / `05DC` work for most uDMX clones).
4. If you are using an external MQTT broker instead of a Supervisor-managed broker (like Mosquitto), fill in `mqtt_host`, `mqtt_port`, `mqtt_username`, and `mqtt_password`.
5. Start the app and check the **Log** tab to confirm the USB device was found and MQTT discovery messages were published.
6. Your lights will appear under **Settings → Devices & services → MQTT**.

## Configuration

### Example Configuration

```yaml
vendor_id: "16C0"
product_id: "05DC"
refresh_rate: 0
chunk_size: 1
fallback_channel_value: 10
mqtt_host: ""
mqtt_port: 1883
mqtt_username: ""
mqtt_password: ""
discovery_prefix: "homeassistant"
lights:
  - name: "Desk Strip"
    mode: "single"
    start_channel: 1
  - name: "Ceiling Panel"
    mode: "cct"
    start_channel: 2
  - name: "Accent RGB"
    mode: "rgb"
    start_channel: 4
  - name: "Main RGBCCT"
    mode: "rgbcct"
    start_channel: 7
```

### Top-Level Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `vendor_id` | `str` | `"16C0"` | USB Vendor ID of the adapter in hexadecimal. |
| `product_id` | `str` | `"05DC"` | USB Product ID of the adapter in hexadecimal. |
| `refresh_rate` | `int` (`0`–`100`) | `0` | Rate in Hz at which the full DMX universe is resent. Set to `0` to send only when channel values change. |
| `chunk_size` | `int` (`0`–`64`) | `1` | Maximum number of DMX channels sent per USB control transfer. Set to `0` to send the entire active range in one transfer. |
| `fallback_channel_value` | `int` (`0`–`255`) | `10` | DMX channel value applied 5 seconds after startup if no retained MQTT state or command is received for a light (`0` sets the light to `OFF`). |
| `mqtt_host` | `str` (optional) | `""` | Fallback MQTT broker hostname or IP. Only used when no Supervisor MQTT service is available. |
| `mqtt_port` | `port` (optional) | `1883` | Fallback MQTT broker port. |
| `mqtt_username` | `str` (optional) | `""` | Fallback MQTT username. |
| `mqtt_password` | `password` (optional) | `""` | Fallback MQTT password. |
| `discovery_prefix` | `str` | `"homeassistant"` | MQTT discovery prefix configured in the Home Assistant MQTT integration. |
| `lights` | `list` | `[]` | List of DMX512 light fixtures to expose to Home Assistant. |

### `lights` Options

| Option | Type | Description |
| --- | --- | --- |
| `name` | `str` | Friendly name of the light entity in Home Assistant. |
| `mode` | `str` | Channel layout for the fixture: `single` (1 channel: brightness), `cct` (2 channels: cold white, warm white), `rgb` (3 channels: R, G, B), or `rgbcct` (5 channels: R, G, B, cold white, warm white). |
| `start_channel` | `int` (`1`–`512`) | First DMX512 channel address used by the fixture. Ensure channel ranges of different fixtures do not overlap. |

### Startup & State Restoration

On startup, the app connects to MQTT and restores each light to its last retained MQTT state (including `OFF`, brightness, and color). If no retained state or command is received for a light within 5 seconds, its DMX channels are set to `fallback_channel_value` (out of 255). Subsequent MQTT reconnects do not reset lights.

### Transitions

All light entities support Home Assistant's `transition` parameter (duration in seconds) for smooth fades between states.

### MQTT Broker Discovery

This app requests the Supervisor `mqtt` service (`mqtt:want`). If you run the official **Mosquitto broker** app (or another app providing the MQTT service), connection details are detected automatically and `mqtt_host` / `mqtt_port` / `mqtt_username` / `mqtt_password` can be left blank.

## Permissions & Hardware Access

- **USB access (`usb: true`)**: Required to communicate directly with the USB-to-DMX adapter using `libusb`/PyUSB.
- **MQTT service (`services: ["mqtt:want"]`)**: Used to automatically discover credentials for the Supervisor-managed MQTT broker.

## Known Limitations

- **Single adapter per instance**: The app connects to one USB DMX512 adapter matching `vendor_id` and `product_id`.
- **Retained state dependency**: Restoring light states across restarts requires the MQTT broker to retain messages. A light without a retained state uses `fallback_channel_value` on the DMX bus while its Home Assistant entity state remains `unknown` until the first command is sent.
- **Adapter compatibility**: Designed for uDMX (Anyma) protocol USB adapters; other DMX protocols (such as ENTTEC DMX USB Pro or FTDI serial adapters) are not supported.

## Beta Channel

If you want to test upcoming changes before they are released to the stable channel, you can add the beta repository in Home Assistant:

1. Go to **Settings → Apps → App Store → ⋮ → Repositories**.
2. Add the beta repository URL:
   `https://github.com/StanislavBelehradek/HomeAssistant-uDMX#beta`
3. Install the app from the **Home Assistant uDMX application (beta)** repository.

> **Note:** Beta versions may contain unfinished or breaking changes. Always back up your configuration before switching.

## Support

If you run into issues, check the app's **Log** tab first for USB connection or MQTT errors.

For bug reports and feature requests, please open an issue on GitHub:
<https://github.com/StanislavBelehradek/HomeAssistant-uDMX/issues>
