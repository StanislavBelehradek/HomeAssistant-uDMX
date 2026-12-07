"""DMX light fixtures exposed to Home Assistant via MQTT discovery.

Uses the standard MQTT JSON light schema
(https://www.home-assistant.io/integrations/light.mqtt/#json-schema) so no
custom Home Assistant component is required - the built-in MQTT integration
creates the entities automatically.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from .const import LIGHT_MODE_CHANNELS
from .dmx_controller import UsbDmxController

MIN_MIREDS = 153  # ~6500K (cold white)
MAX_MIREDS = 370  # ~2700K (warm white)
FALLBACK_CHANNEL_VALUE = 10

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    return _SLUG_RE.sub("_", name.lower()).strip("_")


def _parse_transition(payload: dict[str, Any]) -> float:
    """Return a positive finite transition duration in seconds, or 0.0."""
    raw = payload.get("transition")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    value = float(raw)
    if not math.isfinite(value) or value <= 0.0:
        return 0.0
    return value


class DmxLight:
    """Base class for a DMX-controlled light fixture bridged over MQTT."""

    mode: str

    def __init__(
        self,
        controller: UsbDmxController,
        name: str,
        start_channel: int,
        fallback_channel_value: int = FALLBACK_CHANNEL_VALUE,
    ) -> None:
        self._controller = controller
        self.name = name
        self.start_channel = start_channel
        self.fallback_channel_value = max(0, min(255, fallback_channel_value))
        self.object_id = f"{_slugify(name)}_{start_channel}"
        self.unique_id = f"usb_dmx_{self.object_id}"
        self.command_topic = f"usb_dmx/{self.object_id}/set"
        self.state_topic = f"usb_dmx/{self.object_id}/state"
        # controls the HA entity_id (e.g. light.udmx_bodovkychodba) instead of
        # HA's default of combining the device name with the entity name
        self.entity_object_id = f"udmx_{_slugify(name)}"
        self.is_on = False
        self.brightness = 255

    @property
    def channel_count(self) -> int:
        return LIGHT_MODE_CHANNELS[self.mode]

    def discovery_payload(
        self, discovery_prefix: str, availability_topic: str
    ) -> tuple[str, dict[str, Any]]:
        """Build the (topic, payload) for MQTT discovery of this light."""
        topic = f"{discovery_prefix}/light/usb_dmx/{self.object_id}/config"
        payload: dict[str, Any] = {
            "name": self.name,
            "unique_id": self.unique_id,
            "object_id": self.entity_object_id,
            "schema": "json",
            "command_topic": self.command_topic,
            "state_topic": self.state_topic,
            "availability_topic": availability_topic,
            "brightness": True,
            "device": {
                "identifiers": ["usb_dmx"],
                "name": "USB DMX512 (Lixada/uDMX)",
                "manufacturer": "Lixada/uDMX",
            },
        }
        payload.update(self._extra_discovery_fields())
        return topic, payload

    def _extra_discovery_fields(self) -> dict[str, Any]:
        return {}

    def initial_state_payload(self) -> dict[str, Any]:
        return {"state": "OFF"}

    def handle_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply an incoming MQTT command, write DMX channels, return new state."""
        raise NotImplementedError

    def apply_fallback(self) -> None:
        if self.fallback_channel_value == 0:
            self.turn_off()
            return
        self.handle_command({"state": "ON", "brightness": self.fallback_channel_value})

    def off_values(self) -> list[int]:
        return [0] * self.channel_count

    def _write_channels(self, values: list[int], transition: float = 0.0) -> None:
        if transition > 0.0:
            self._controller.set_channels(self.start_channel, values, transition=transition)
        else:
            self._controller.set_channels(self.start_channel, values)

    def turn_off(self, transition: float = 0.0) -> dict[str, Any]:
        self.is_on = False
        self._write_channels(self.off_values(), transition)
        return self.initial_state_payload()


class SingleChannelLight(DmxLight):
    """A single dimmable DMX channel (e.g. a plain white channel)."""

    mode = "single"

    def _extra_discovery_fields(self) -> dict[str, Any]:
        return {"supported_color_modes": ["brightness"]}

    def initial_state_payload(self) -> dict[str, Any]:
        return {"state": "ON" if self.is_on else "OFF", "brightness": self.brightness, "color_mode": "brightness"}

    def handle_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        transition = _parse_transition(payload)
        self.brightness = payload.get("brightness", self.brightness)
        if payload.get("state") == "OFF":
            return self.turn_off(transition)

        self.is_on = True
        self._write_channels([self.brightness], transition)
        return {"state": "ON", "brightness": self.brightness, "color_mode": "brightness"}


class CctLight(DmxLight):
    """Tunable-white fixture using two channels: cold white, warm white."""

    mode = "cct"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.color_temp = MIN_MIREDS

    def apply_fallback(self) -> None:
        if self.fallback_channel_value == 0:
            self.turn_off()
            return
        self.handle_command({
            "state": "ON",
            "brightness": min(255, 2 * self.fallback_channel_value),
            "color_temp": (MIN_MIREDS + MAX_MIREDS) // 2,
        })

    def _extra_discovery_fields(self) -> dict[str, Any]:
        return {
            "supported_color_modes": ["color_temp"],
            "min_mireds": MIN_MIREDS,
            "max_mireds": MAX_MIREDS,
        }

    def initial_state_payload(self) -> dict[str, Any]:
        return {
            "state": "ON" if self.is_on else "OFF",
            "brightness": self.brightness,
            "color_temp": self.color_temp,
            "color_mode": "color_temp",
        }

    def handle_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        transition = _parse_transition(payload)
        self.brightness = payload.get("brightness", self.brightness)
        self.color_temp = payload.get("color_temp", self.color_temp)
        if payload.get("state") == "OFF":
            return self.turn_off(transition)

        self.is_on = True

        span = MAX_MIREDS - MIN_MIREDS
        warm_ratio = (self.color_temp - MIN_MIREDS) / span
        warm_ratio = max(0.0, min(1.0, warm_ratio))
        cold_value = round(self.brightness * (1 - warm_ratio))
        warm_value = round(self.brightness * warm_ratio)

        self._write_channels([cold_value, warm_value], transition)
        return {
            "state": "ON",
            "brightness": self.brightness,
            "color_temp": self.color_temp,
            "color_mode": "color_temp",
        }


class RgbLight(DmxLight):
    """RGB fixture using three channels: red, green, blue."""

    mode = "rgb"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.rgb = (255, 255, 255)

    def _extra_discovery_fields(self) -> dict[str, Any]:
        return {"supported_color_modes": ["rgb"]}

    def initial_state_payload(self) -> dict[str, Any]:
        r, g, b = self.rgb
        return {
            "state": "ON" if self.is_on else "OFF",
            "brightness": self.brightness,
            "color_mode": "rgb",
            "color": {"r": r, "g": g, "b": b},
        }

    def handle_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        transition = _parse_transition(payload)
        self.brightness = payload.get("brightness", self.brightness)
        color = payload.get("color", {})
        self.rgb = (
            color.get("r", self.rgb[0]),
            color.get("g", self.rgb[1]),
            color.get("b", self.rgb[2]),
        )
        if payload.get("state") == "OFF":
            return self.turn_off(transition)

        self.is_on = True
        scale = self.brightness / 255
        values = [round(c * scale) for c in self.rgb]
        self._write_channels(values, transition)

        r, g, b = self.rgb
        return {
            "state": "ON",
            "brightness": self.brightness,
            "color_mode": "rgb",
            "color": {"r": r, "g": g, "b": b},
        }


class RgbCctLight(DmxLight):
    """RGB + tunable-white fixture: red, green, blue, cold white, warm white."""

    mode = "rgbcct"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.rgbww = (255, 255, 255, 0, 0)

    def apply_fallback(self) -> None:
        if self.fallback_channel_value == 0:
            self.turn_off()
            return
        self.handle_command({
            "state": "ON",
            "brightness": self.fallback_channel_value,
            "color": {"r": 255, "g": 255, "b": 255, "c": 255, "w": 255},
        })

    def _extra_discovery_fields(self) -> dict[str, Any]:
        return {"supported_color_modes": ["rgbww"]}

    def initial_state_payload(self) -> dict[str, Any]:
        r, g, b, c, w = self.rgbww
        return {
            "state": "ON" if self.is_on else "OFF",
            "brightness": self.brightness,
            "color_mode": "rgbww",
            "color": {"r": r, "g": g, "b": b, "c": c, "w": w},
        }

    def handle_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        transition = _parse_transition(payload)
        self.brightness = payload.get("brightness", self.brightness)
        color = payload.get("color", {})
        self.rgbww = (
            color.get("r", self.rgbww[0]),
            color.get("g", self.rgbww[1]),
            color.get("b", self.rgbww[2]),
            color.get("c", self.rgbww[3]),
            color.get("w", self.rgbww[4]),
        )
        if payload.get("state") == "OFF":
            return self.turn_off(transition)

        self.is_on = True
        scale = self.brightness / 255
        values = [round(c * scale) for c in self.rgbww]
        self._write_channels(values, transition)

        r, g, b, c, w = self.rgbww
        return {
            "state": "ON",
            "brightness": self.brightness,
            "color_mode": "rgbww",
            "color": {"r": r, "g": g, "b": b, "c": c, "w": w},
        }


LIGHT_CLASSES: dict[str, type[DmxLight]] = {
    "single": SingleChannelLight,
    "cct": CctLight,
    "rgb": RgbLight,
    "rgbcct": RgbCctLight,
}


def create_light(
    mode: str,
    controller: UsbDmxController,
    name: str,
    start_channel: int,
    fallback_channel_value: int = FALLBACK_CHANNEL_VALUE,
) -> DmxLight:
    return LIGHT_CLASSES[mode](controller, name, start_channel, fallback_channel_value)


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload)
