import math
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

try:
    import usb.core
    import usb.util
except ModuleNotFoundError:
    usb_mod = types.ModuleType("usb")
    usb_core = types.ModuleType("usb.core")
    usb_util = types.ModuleType("usb.util")

    class _USBError(Exception):
        pass

    usb_core.USBError = _USBError
    usb_core.Device = object
    usb_core.find = lambda **_kwargs: None
    usb_util.CTRL_OUT = 0x00
    usb_util.CTRL_TYPE_VENDOR = 0x40
    usb_util.CTRL_RECIPIENT_DEVICE = 0x00
    usb_util.build_request_type = lambda direction, req_type, recipient: direction | req_type | recipient
    usb_util.dispose_resources = lambda _device: None
    usb_mod.core = usb_core
    usb_mod.util = usb_util
    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = usb_core
    sys.modules["usb.util"] = usb_util

from app.dmx_controller import UsbDmxController
from app.mqtt_light import create_light


class RecordingController:
    def __init__(self):
        self.writes = []

    def set_channel(self, channel, value, transition=0.0):
        self.set_channels(channel, [value], transition=transition)

    def set_channels(self, channel, values, transition=0.0):
        self.writes.append((channel, values, transition))


class FakeUsbDevice:
    def __init__(self):
        self.lock = threading.Lock()
        self.transfers = []
        self.universe = bytearray(512)

    def is_kernel_driver_active(self, _intf):
        return False

    def set_configuration(self):
        pass

    def ctrl_transfer(self, _bm_request_type, _b_request, wValue, wIndex, data_or_wLength):
        data = bytes(data_or_wLength)
        with self.lock:
            self.transfers.append((time.monotonic(), wIndex, data))
            self.universe[wIndex : wIndex + len(data)] = data
        return len(data)


class LightTransitionTests(unittest.TestCase):
    def test_all_modes_forward_positive_transition_on_and_off(self):
        cases = [
            ("single", {"brightness": 180}, [180], [0]),
            ("cct", {"brightness": 200, "color_temp": 153}, [200, 0], [0, 0]),
            ("rgb", {"brightness": 255, "color": {"r": 10, "g": 20, "b": 30}}, [10, 20, 30], [0, 0, 0]),
            (
                "rgbcct",
                {"brightness": 255, "color": {"r": 1, "g": 2, "b": 3, "c": 4, "w": 5}},
                [1, 2, 3, 4, 5],
                [0, 0, 0, 0, 0],
            ),
        ]
        for mode, settings, expected_on, expected_off in cases:
            with self.subTest(mode=mode):
                controller = RecordingController()
                light = create_light(mode, controller, "Test", 1)
                light.handle_command({"state": "ON", **settings, "transition": 1.5})
                light.handle_command({"state": "OFF", "transition": 2})
                self.assertEqual(
                    controller.writes,
                    [
                        (1, expected_on, 1.5),
                        (1, expected_off, 2.0),
                    ],
                )

    def test_invalid_or_non_positive_transition_falls_back_to_immediate(self):
        invalid_values = [None, 0, 0.0, -1, -0.5, True, False, "2", math.nan, math.inf, -math.inf]
        for raw in invalid_values:
            with self.subTest(raw=raw):
                controller = RecordingController()
                light = create_light("single", controller, "Dimmer", 1)
                payload = {"state": "ON", "brightness": 120}
                if raw is not None:
                    payload["transition"] = raw
                light.handle_command(payload)
                self.assertEqual(controller.writes, [(1, [120], 0.0)])


class ControllerTransitionTests(unittest.TestCase):
    def _open_controller(self, refresh_rate):
        device = FakeUsbDevice()
        controller = UsbDmxController(
            vendor_id=0x16C0,
            product_id=0x05DC,
            refresh_rate=refresh_rate,
            chunk_size=0,
        )
        with patch("app.dmx_controller.usb.core.find", return_value=device):
            controller.open()
        return controller, device

    def test_fade_on_and_off_with_refresh_rate_zero(self):
        controller, device = self._open_controller(refresh_rate=0)
        try:
            controller.set_channels(1, [200, 100, 50], transition=0.18)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with device.lock:
                    if list(device.universe[:3]) == [200, 100, 50]:
                        break
                time.sleep(0.01)

            with device.lock:
                self.assertEqual(list(device.universe[:3]), [200, 100, 50])
                snapshots = [list(data) for _, idx, data in device.transfers if idx == 0 and len(data) == 3]

            # Should have intermediate steps rather than jumping straight to [200, 100, 50].
            self.assertGreater(len(snapshots), 2)
            self.assertEqual(snapshots[-1], [200, 100, 50])
            ch1_values = [s[0] for s in snapshots]
            self.assertEqual(ch1_values, sorted(ch1_values))

            # Fade back to 0.
            controller.set_channels(1, [0, 0, 0], transition=0.15)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with device.lock:
                    if list(device.universe[:3]) == [0, 0, 0]:
                        break
                time.sleep(0.01)

            with device.lock:
                self.assertEqual(list(device.universe[:3]), [0, 0, 0])
        finally:
            controller.close()

    def test_immediate_write_cancels_active_transition(self):
        controller, device = self._open_controller(refresh_rate=0)
        try:
            controller.set_channels(1, [255], transition=1.0)
            time.sleep(0.05)
            controller.set_channels(1, [42], transition=0.0)
            time.sleep(0.1)
            with device.lock:
                self.assertEqual(device.universe[0], 42)
                last_transfer = device.transfers[-1]
                self.assertEqual(last_transfer[1], 0)
                self.assertEqual(list(last_transfer[2]), [42])
        finally:
            controller.close()

    def test_interrupted_transition_continues_from_current_value(self):
        controller, device = self._open_controller(refresh_rate=0)
        try:
            controller.set_channels(1, [240], transition=0.4)
            time.sleep(0.12)
            with device.lock:
                mid_value = device.universe[0]
            self.assertGreater(mid_value, 10)
            self.assertLess(mid_value, 240)

            # Reverse back to 0 from the current mid-fade value.
            controller.set_channels(1, [0], transition=0.15)
            with device.lock:
                count_before = len(device.transfers)

            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with device.lock:
                    if device.universe[0] == 0:
                        break
                time.sleep(0.01)

            with device.lock:
                self.assertEqual(device.universe[0], 0)
                after_values = [data[0] for _, _, data in device.transfers[count_before:]]
            self.assertTrue(all(v <= mid_value + 20 for v in after_values))
        finally:
            controller.close()

    def test_fade_works_with_periodic_refresh_and_slow_refresh_rate(self):
        controller, device = self._open_controller(refresh_rate=2)
        try:
            controller.set_channels(5, [150], transition=0.15)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with device.lock:
                    if device.universe[4] == 150:
                        break
                time.sleep(0.01)

            with device.lock:
                self.assertEqual(device.universe[4], 150)
                # Verify intermediate transition updates happened before the 500ms full refresh.
                partial_updates = [data[0] for _, idx, data in device.transfers if idx == 4]
                self.assertGreater(len(partial_updates), 1)
                self.assertEqual(partial_updates[-1], 150)
        finally:
            controller.close()

    def test_fade_works_with_default_refresh_rate(self):
        controller, device = self._open_controller(refresh_rate=30)
        try:
            controller.set_channels(2, [180], transition=0.15)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                with device.lock:
                    if device.universe[1] == 180:
                        break
                time.sleep(0.01)

            with device.lock:
                self.assertEqual(device.universe[1], 180)
                values = [data[1] for _, idx, data in device.transfers if idx == 0 and len(data) == 512]
                self.assertGreater(len(set(values)), 2)
                self.assertEqual(values[-1], 180)
        finally:
            controller.close()

    def test_noop_transition_when_already_at_target(self):
        controller, device = self._open_controller(refresh_rate=0)
        try:
            controller.set_channels(1, [100])
            with device.lock:
                before = len(device.transfers)
            controller.set_channels(1, [100], transition=0.2)
            time.sleep(0.08)
            with device.lock:
                self.assertEqual(len(device.transfers), before)
                self.assertEqual(device.universe[0], 100)
        finally:
            controller.close()

    def test_close_stops_active_transition_cleanly(self):
        controller, _device = self._open_controller(refresh_rate=0)
        controller.set_channels(1, [255], transition=5.0)
        time.sleep(0.05)
        controller.close()
        self.assertIsNone(controller._transition_thread)


if __name__ == "__main__":
    unittest.main()
