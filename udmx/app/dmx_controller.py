"""libusb-backed DMX512 universe controller for uDMX-protocol adapters.

Targets cheap "Anyma uDMX" firmware clones (e.g. Lixada USB DMX512), which
expose a control-transfer interface (USB_TYPE_VENDOR | USB_RECIP_DEVICE):

  CMD_SET_CHANNEL_RANGE (bRequest=2): wValue=channel count, wIndex=start
  channel (0-based), data=channel values. Some firmware clones only accept
  small chunks per control transfer (chunk_size); set it to 0 to send the
  whole range/universe in a single transfer instead.

By default the DMX universe (512 channels) is refreshed continuously from a
background thread, because these adapters do not generate a DMX signal on
their own between updates. Set refresh_rate to 0 to disable that background
refresh and instead push only the changed channels immediately.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import threading
import time

import usb.core
import usb.util

from .const import CMD_SET_CHANNEL_RANGE, DMX_UNIVERSE_SIZE

_LOGGER = logging.getLogger(__name__)

DEFAULT_TRANSITION_HZ = 30
DEFAULT_TRANSITION_INTERVAL = 1.0 / DEFAULT_TRANSITION_HZ

_CTRL_OUT = usb.util.build_request_type(
    usb.util.CTRL_OUT, usb.util.CTRL_TYPE_VENDOR, usb.util.CTRL_RECIPIENT_DEVICE
)


@dataclass(frozen=True)
class _ChannelTransition:
    """Linear fade between two DMX channel values over a duration."""

    start_value: int
    target_value: int
    start_time: float
    duration: float

    def value_at(self, now: float) -> int:
        elapsed = now - self.start_time
        if elapsed >= self.duration:
            return self.target_value
        if elapsed <= 0.0:
            return self.start_value
        progress = elapsed / self.duration
        return round(self.start_value + (self.target_value - self.start_value) * progress)


def _group_contiguous_changes(changed: list[tuple[int, int]]) -> list[tuple[int, bytes]]:
    """Group (0-based channel, value) pairs into contiguous (start, data) chunks."""
    if not changed:
        return []
    ordered = sorted(changed, key=lambda item: item[0])
    segments: list[tuple[int, bytes]] = []
    seg_start = ordered[0][0]
    seg_bytes = bytearray([ordered[0][1]])
    for ch, val in ordered[1:]:
        if ch == seg_start + len(seg_bytes):
            seg_bytes.append(val)
        else:
            segments.append((seg_start, bytes(seg_bytes)))
            seg_start = ch
            seg_bytes = bytearray([val])
    segments.append((seg_start, bytes(seg_bytes)))
    return segments


class UsbDmxError(Exception):
    """Raised when the USB DMX adapter cannot be opened or controlled."""


class UsbDmxController:
    """Owns the USB device and the DMX universe buffer."""

    _MAX_WRITE_ATTEMPTS = 3

    def __init__(
        self,
        vendor_id: int,
        product_id: int,
        refresh_rate: int,
        chunk_size: int,
    ) -> None:
        self._vendor_id = vendor_id
        self._product_id = product_id
        self._chunk_size = chunk_size
        # refresh_rate == 0 disables the periodic background resend.
        self._refresh_interval = 1.0 / refresh_rate if refresh_rate > 0 else None
        self._device: usb.core.Device | None = None
        self._connected = False
        # Throttles reconnect attempts so a disconnected adapter doesn't
        # trigger a usb.core.find() call on every refresh tick.
        self._reconnect_backoff = 2.0
        self._next_reconnect_attempt = 0.0
        self._buffer = bytearray(DMX_UNIVERSE_SIZE)
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._usb_lock = threading.Lock()
        self._transitions: dict[int, _ChannelTransition] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._transition_thread: threading.Thread | None = None

    def open(self) -> None:
        """Find and initialize the USB device."""
        device = usb.core.find(idVendor=self._vendor_id, idProduct=self._product_id)
        if device is None:
            raise UsbDmxError(
                f"No USB device found for VID={self._vendor_id:04X} "
                f"PID={self._product_id:04X}"
            )
        self._configure_device(device)
        self._stop_event.clear()
        if self._refresh_interval is not None:
            self._thread = threading.Thread(
                target=self._refresh_loop, name="usb_dmx_refresh", daemon=True
            )
            self._thread.start()

    def close(self) -> None:
        """Stop background threads (if any) and release the USB device."""
        with self._condition:
            self._stop_event.set()
            self._transitions.clear()
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        if self._transition_thread is not None:
            self._transition_thread.join(timeout=2)
            self._transition_thread = None
        with self._usb_lock:
            if self._device is not None:
                usb.util.dispose_resources(self._device)
                self._device = None
            self._connected = False

    def set_channel(self, channel: int, value: int, transition: float = 0.0) -> None:
        """Set a single 1-based DMX channel value (0-255)."""
        self.set_channels(channel, [value], transition=transition)

    def set_channels(
        self, start_channel: int, values: list[int], transition: float = 0.0
    ) -> None:
        """Set a contiguous range of 1-based DMX channels, optionally fading over transition seconds."""
        clamped = [max(0, min(255, v)) for v in values]
        if not clamped:
            return
        duration = (
            float(transition)
            if isinstance(transition, (int, float))
            and not isinstance(transition, bool)
            and math.isfinite(transition)
            and transition > 0.0
            else 0.0
        )

        immediate_segments: list[tuple[int, bytes]] = []
        with self._condition:
            start_idx = start_channel - 1
            if duration == 0.0:
                for offset, val in enumerate(clamped):
                    ch = start_idx + offset
                    self._transitions.pop(ch, None)
                    self._buffer[ch] = val
                if self._refresh_interval is None:
                    immediate_segments = [(start_idx, bytes(clamped))]
            else:
                now = time.monotonic()
                immediate_changes: list[tuple[int, int]] = []
                for offset, target in enumerate(clamped):
                    ch = start_idx + offset
                    existing = self._transitions.get(ch)
                    start_val = existing.value_at(now) if existing is not None else self._buffer[ch]
                    if start_val == target:
                        self._transitions.pop(ch, None)
                        if self._buffer[ch] != target:
                            self._buffer[ch] = target
                            immediate_changes.append((ch, target))
                    else:
                        self._transitions[ch] = _ChannelTransition(start_val, target, now, duration)
                        if self._buffer[ch] != start_val:
                            self._buffer[ch] = start_val
                            immediate_changes.append((ch, start_val))
                if self._refresh_interval is None:
                    immediate_segments = _group_contiguous_changes(immediate_changes)
                    if self._transitions and self._transition_thread is None and not self._stop_event.is_set():
                        self._transition_thread = threading.Thread(
                            target=self._transition_loop, name="usb_dmx_transition", daemon=True
                        )
                        self._transition_thread.start()
                if self._transitions:
                    self._condition.notify_all()

        for seg_start, seg_data in immediate_segments:
            self._send_data(seg_start, seg_data)

    def _advance_transitions_locked(self, now: float) -> list[tuple[int, int]]:
        """Advance active transitions to `now`. Caller must hold `self._lock`."""
        changed: list[tuple[int, int]] = []
        finished: list[int] = []
        for ch, tr in self._transitions.items():
            new_val = tr.value_at(now)
            if now - tr.start_time >= tr.duration:
                finished.append(ch)
            if new_val != self._buffer[ch]:
                self._buffer[ch] = new_val
                changed.append((ch, new_val))
        for ch in finished:
            del self._transitions[ch]
        return changed

    def _refresh_loop(self) -> None:
        assert self._refresh_interval is not None
        next_full_refresh = time.monotonic()
        while not self._stop_event.is_set():
            now = time.monotonic()
            full_refresh = now >= next_full_refresh
            snapshot = b""
            changed: list[tuple[int, int]] = []
            with self._condition:
                if self._transitions:
                    changed = self._advance_transitions_locked(now)
                if full_refresh:
                    snapshot = bytes(self._buffer)
                    next_full_refresh = now + self._refresh_interval
            if full_refresh:
                self._send_data(0, snapshot)
            elif changed:
                for seg_start, seg_data in _group_contiguous_changes(changed):
                    self._send_data(seg_start, seg_data)

            with self._condition:
                if self._stop_event.is_set():
                    break
                if self._transitions:
                    step_deadline = now + min(self._refresh_interval, DEFAULT_TRANSITION_INTERVAL)
                    deadline = min(next_full_refresh, step_deadline)
                else:
                    deadline = next_full_refresh
                timeout = max(0.0, deadline - time.monotonic())
                if timeout > 0:
                    self._condition.wait(timeout=timeout)

    def _transition_loop(self) -> None:
        """Drive active transitions when periodic full-universe refresh is disabled."""
        while not self._stop_event.is_set():
            with self._condition:
                while not self._transitions and not self._stop_event.is_set():
                    self._condition.wait()
                if self._stop_event.is_set():
                    break
                now = time.monotonic()
                changed = self._advance_transitions_locked(now)
                has_more = bool(self._transitions)
            for seg_start, seg_data in _group_contiguous_changes(changed):
                self._send_data(seg_start, seg_data)
            if has_more:
                elapsed = time.monotonic() - now
                self._stop_event.wait(max(0.0, DEFAULT_TRANSITION_INTERVAL - elapsed))

    def _send_data(self, start_channel_0based: int, data: bytes) -> None:
        with self._usb_lock:
            if not self._connected and not self._try_reconnect():
                return
            assert self._device is not None
            if self._chunk_size <= 0:
                segments = [(start_channel_0based, data)]
            else:
                segments = [
                    (start_channel_0based + offset, data[offset : offset + self._chunk_size])
                    for offset in range(0, len(data), self._chunk_size)
                ]
            for index, chunk in segments:
                if not self._write_chunk(index, chunk):
                    return

    def _write_chunk(self, index: int, chunk: bytes) -> bool:
        """Write one chunk, retrying up to _MAX_WRITE_ATTEMPTS times on a short write."""
        assert self._device is not None
        for attempt in range(1, self._MAX_WRITE_ATTEMPTS + 1):
            try:
                written = self._device.ctrl_transfer(
                    _CTRL_OUT,
                    CMD_SET_CHANNEL_RANGE,
                    wValue=len(chunk),
                    wIndex=index,
                    data_or_wLength=chunk,
                )
            except usb.core.USBError as err:
                self._handle_disconnect(index, err)
                return False
            if written == len(chunk):
                return True
            _LOGGER.warning(
                "USB DMX write at channel %s incomplete (%s/%s bytes), attempt %s/%s",
                index + 1,
                written,
                len(chunk),
                attempt,
                self._MAX_WRITE_ATTEMPTS,
            )
        _LOGGER.error(
            "USB DMX write at channel %s failed after %s attempts",
            index + 1,
            self._MAX_WRITE_ATTEMPTS,
        )
        return False

    def _configure_device(self, device: usb.core.Device) -> None:
        try:
            if device.is_kernel_driver_active(0):
                device.detach_kernel_driver(0)
        except (NotImplementedError, usb.core.USBError):
            pass
        try:
            device.set_configuration()
        except usb.core.USBError as err:
            raise UsbDmxError(f"Failed to configure USB DMX adapter: {err}") from err
        self._device = device
        self._connected = True

    def _try_reconnect(self) -> bool:
        """Attempt to re-find and re-open the adapter after a disconnect.

        Throttled so a missing device doesn't trigger a usb.core.find() call
        on every refresh tick.
        """
        now = time.monotonic()
        if now < self._next_reconnect_attempt:
            return False
        self._next_reconnect_attempt = now + self._reconnect_backoff
        device = usb.core.find(idVendor=self._vendor_id, idProduct=self._product_id)
        if device is None:
            return False
        try:
            self._configure_device(device)
        except UsbDmxError as err:
            _LOGGER.debug("USB DMX reconnect attempt failed: %s", err)
            return False
        _LOGGER.info("USB DMX adapter reconnected")
        return True

    def _handle_disconnect(self, channel_index: int, err: Exception) -> None:
        if self._connected:
            _LOGGER.warning(
                "USB DMX write failed at channel %s: %s (will retry once the "
                "device reappears)",
                channel_index + 1,
                err,
            )
        self._connected = False
        if self._device is not None:
            usb.util.dispose_resources(self._device)
            self._device = None
