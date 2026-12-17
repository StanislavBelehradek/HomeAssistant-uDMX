import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import main
from app.mqtt_light import FALLBACK_CHANNEL_VALUE, create_light


class FakeController:
    def __init__(self, **_kwargs):
        self.writes = []

    def open(self):
        pass

    def set_channel(self, channel, value):
        self.set_channels(channel, [value])

    def set_channels(self, channel, values):
        self.writes.append((channel, values))


class FakeClient:
    def __init__(self, scenario, on_connect_attempt=None):
        self.scenario = scenario
        self.on_connect_attempt = on_connect_attempt
        self.publications = []
        self.subscriptions = []
        self.unsubscriptions = []

    def will_set(self, *_args, **_kwargs):
        pass

    def connect(self, *_args):
        if self.on_connect_attempt is not None:
            self.on_connect_attempt()

    def publish(self, topic, payload, retain=False):
        self.publications.append((topic, payload, retain))
        if topic == "usb_dmx/_discovery_sync":
            self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload.encode(), retain=retain))

    def subscribe(self, topic):
        self.subscriptions.append(topic)

    def unsubscribe(self, topic):
        self.unsubscriptions.append(topic)

    def message(self, topic, payload, retain=False):
        message = SimpleNamespace(topic=topic, payload=json.dumps(payload).encode(), retain=retain)
        self.on_message(self, None, message)

    def loop_forever(self):
        self.scenario(self)


class RestoreTests(unittest.TestCase):
    def run_main(self, scenario, lights=None, on_connect_attempt=None, extra_options=None, fallback_delay=None):
        controller = FakeController()
        client = FakeClient(scenario, lambda: on_connect_attempt(controller) if on_connect_attempt else None)
        options = {
            "vendor_id": "16C0", "product_id": "05DC", "refresh_rate": 0,
            "chunk_size": 8, "mqtt_host": "localhost",
            "lights": lights if lights is not None else [
                {"name": "Lamp", "mode": "rgb", "start_channel": 1}
            ],
        }
        if extra_options:
            options.update(extra_options)
        delay = main.FALLBACK_DELAY_SECONDS if fallback_delay is None else fallback_delay
        with patch.object(main, "_load_options", return_value=options), \
             patch.object(main, "UsbDmxController", return_value=controller), \
             patch.object(main.mqtt, "Client", return_value=client), \
             patch.object(main.signal, "signal"), \
             patch.object(main, "FALLBACK_DELAY_SECONDS", delay):
            main.main()
        return client, controller

    def test_default_fallback_delay_is_5_seconds(self):
        self.assertEqual(main.FALLBACK_DELAY_SECONDS, 5.0)

    def test_no_writes_before_connect_or_fallback_delay(self):
        lights = [
            {"name": mode, "mode": mode, "start_channel": channel}
            for mode, channel in [("single", 1), ("cct", 2), ("rgb", 4), ("rgbcct", 7)]
        ]

        def verify_before_connect(controller):
            self.assertEqual(controller.writes, [])

        _, controller = self.run_main(lambda client: None, lights, verify_before_connect)
        self.assertEqual(controller.writes, [])

    def test_all_modes_apply_default_fallback_after_delay(self):
        lights = [
            {"name": mode, "mode": mode, "start_channel": channel}
            for mode, channel in [("single", 1), ("cct", 2), ("rgb", 4), ("rgbcct", 7)]
        ]
        val = FALLBACK_CHANNEL_VALUE
        expected = [(1, [val]), (2, [val, val]), (4, [val] * 3), (7, [val] * 5)]

        def scenario(client):
            client.on_connect(client, None, None, 0)
            time.sleep(0.1)

        _, controller = self.run_main(scenario, lights, fallback_delay=0.03)
        self.assertEqual(controller.writes, expected)

    def test_custom_fallback_channel_value_from_config(self):
        lights = [
            {"name": mode, "mode": mode, "start_channel": channel}
            for mode, channel in [("single", 1), ("cct", 2), ("rgb", 4), ("rgbcct", 7)]
        ]
        expected = [(1, [75]), (2, [75, 75]), (4, [75] * 3), (7, [75] * 5)]

        def scenario(client):
            client.on_connect(client, None, None, 0)
            time.sleep(0.1)

        _, controller = self.run_main(
            scenario,
            lights,
            extra_options={"fallback_channel_value": 75},
            fallback_delay=0.03,
        )
        self.assertEqual(controller.writes, expected)

    def test_partial_restore_only_falls_back_unrestored_lights(self):
        lights = [
            {"name": "Restored", "mode": "single", "start_channel": 1},
            {"name": "Missing", "mode": "single", "start_channel": 2},
        ]

        def scenario(client):
            client.on_connect(client, None, None, 0)
            client.message("usb_dmx/restored_1/state", {"state": "ON", "brightness": 180}, retain=True)
            time.sleep(0.1)

        client, controller = self.run_main(scenario, lights, fallback_delay=0.03)
        self.assertEqual(controller.writes, [(1, [180]), (2, [FALLBACK_CHANNEL_VALUE])])
        self.assertIn("usb_dmx/missing_2/state", client.unsubscriptions)
        # Reconnect publishes the fallback state for Missing without overriding Restored.
        client.on_connect(client, None, None, 0)
        states = [
            (t, json.loads(p))
            for t, p, _ in client.publications
            if t in ("usb_dmx/restored_1/state", "usb_dmx/missing_2/state")
        ]
        self.assertEqual(
            states[-1],
            ("usb_dmx/missing_2/state", {"state": "ON", "brightness": FALLBACK_CHANNEL_VALUE, "color_mode": "brightness"}),
        )

    def test_zero_fallback_channel_value_starts_lights_off(self):
        for mode, count in [("single", 1), ("cct", 2), ("rgb", 3), ("rgbcct", 5)]:
            with self.subTest(mode=mode):
                controller = FakeController()
                light = create_light(mode, controller, "Test", 1, fallback_channel_value=0)
                light.apply_fallback()
                self.assertEqual(light.initial_state_payload()["state"], "OFF")
                self.assertEqual(controller.writes, [(1, [0] * count)])

    def test_high_fallback_channel_value_clamps_cct_brightness(self):
        controller = FakeController()
        light = create_light("cct", controller, "CCT", 1, fallback_channel_value=200)
        light.apply_fallback()
        state = light.initial_state_payload()
        self.assertEqual(state["state"], "ON")
        self.assertEqual(state["brightness"], 255)

    def test_fallback_state_matches_output_for_all_modes(self):
        val = FALLBACK_CHANNEL_VALUE
        for mode, count in [("single", 1), ("cct", 2), ("rgb", 3), ("rgbcct", 5)]:
            with self.subTest(mode=mode):
                controller = FakeController()
                light = create_light(mode, controller, "Test", 1)
                light.apply_fallback()
                self.assertEqual(light.initial_state_payload()["state"], "ON")
                light.handle_command(light.initial_state_payload())
                self.assertEqual(controller.writes, [(1, [val] * count)] * 2)

    def test_retained_off_restores_without_fallback(self):
        def scenario(client):
            client.on_connect(client, None, None, 0)
            client.message("usb_dmx/lamp_1/state", {"state": "OFF"}, retain=True)
            time.sleep(0.08)

        client, controller = self.run_main(scenario, fallback_delay=0.03)
        self.assertEqual(controller.writes, [(1, [0, 0, 0])])
        states = [json.loads(p) for t, p, _ in client.publications if t == "usb_dmx/lamp_1/state"]
        self.assertEqual(states[-1]["state"], "OFF")

    def test_retained_state_restores_and_reconnect_preserves_it(self):
        def scenario(client):
            client.on_connect(client, None, None, 0)
            self.assertFalse(any(t == "usb_dmx/lamp_1/state" for t, _, _ in client.publications))
            client.message("usb_dmx/lamp_1/state", {
                "state": "ON", "brightness": 128, "color": {"r": 255, "g": 0, "b": 0}
            }, retain=True)
            client.on_connect(client, None, None, 0)

        client, controller = self.run_main(scenario)
        states = [json.loads(p) for t, p, _ in client.publications if t == "usb_dmx/lamp_1/state"]
        self.assertEqual(controller.writes, [(1, [128, 0, 0])])
        self.assertEqual(len(states), 2)
        self.assertEqual(states[-1]["state"], "ON")
        self.assertEqual(states[-1]["brightness"], 128)
        self.assertEqual(states[-1]["color"], {"r": 255, "g": 0, "b": 0})

    def test_command_before_restore_wins_over_late_retained_message_and_cancels_fallback(self):
        def scenario(client):
            client.on_connect(client, None, None, 0)
            client.message("usb_dmx/lamp_1/set", {"state": "ON", "brightness": 42})
            client.message("usb_dmx/lamp_1/state", {"state": "OFF"}, retain=True)
            time.sleep(0.08)
            client.on_connect(client, None, None, 0)

        client, controller = self.run_main(scenario, fallback_delay=0.03)
        states = [json.loads(p) for t, p, _ in client.publications if t == "usb_dmx/lamp_1/state"]
        self.assertEqual([state["state"] for state in states], ["ON", "ON"])
        self.assertEqual(states[-1]["brightness"], 42)
        self.assertEqual(controller.writes, [(1, [42, 42, 42])])

    def test_invalid_retained_state_is_not_published_or_applied(self):
        def scenario(client):
            client.on_connect(client, None, None, 0)
            client.message("usb_dmx/lamp_1/state", {"state": "ON", "brightness": "bad"}, retain=True)

        client, controller = self.run_main(scenario)
        self.assertNotIn("usb_dmx/lamp_1/state", [t for t, _, _ in client.publications])
        self.assertNotIn("usb_dmx/lamp_1/state", client.unsubscriptions)
        self.assertEqual(controller.writes, [])

    def test_stale_discovery_topics_are_cleared_before_publishing_new_configs(self):
        def scenario(client):
            def on_subscribe(topic):
                client.subscriptions.append(topic)
                if topic == "homeassistant/+/usb_dmx/+/config":
                    client.message("homeassistant/light/usb_dmx/lamp_99/config", {"name": "Lamp"}, retain=True)
                    client.message("homeassistant/light/usb_dmx/lamp_1/config", {"name": "Lamp"}, retain=True)

            client.subscribe = on_subscribe
            client.on_connect(client, None, None, 0)

        client, _ = self.run_main(scenario)
        clear_idx = client.publications.index(("homeassistant/light/usb_dmx/lamp_99/config", "", True))
        pub_idx = next(
            i for i, (t, p, r) in enumerate(client.publications)
            if t == "homeassistant/light/usb_dmx/lamp_1/config" and p != "" and r
        )
        self.assertLess(clear_idx, pub_idx)
        self.assertNotIn(("homeassistant/light/usb_dmx/lamp_1/config", "", True), client.publications)

    def test_all_modes_restore_and_keep_settings_when_off(self):
        cases = [
            ("single", {"brightness": 80}, [80]),
            ("cct", {"brightness": 80, "color_temp": 153}, [80, 0]),
            ("rgb", {"brightness": 255, "color": {"r": 10, "g": 20, "b": 30}}, [10, 20, 30]),
            ("rgbcct", {"brightness": 255, "color": {"r": 10, "g": 20, "b": 30, "c": 40, "w": 50}}, [10, 20, 30, 40, 50]),
        ]
        for mode, settings, expected in cases:
            with self.subTest(mode=mode):
                controller = FakeController()
                light = create_light(mode, controller, "Test", 1)
                light.handle_command({"state": "ON", **settings})
                self.assertEqual(controller.writes[-1], (1, expected))
                saved = light.handle_command({"state": "OFF"})
                restored = create_light(mode, controller, "Test", 1)
                restored.handle_command(saved)
                self.assertEqual(controller.writes[-1], (1, [0] * len(expected)))
                restored.handle_command({"state": "ON"})
                self.assertEqual(controller.writes[-1], (1, expected))


if __name__ == "__main__":
    unittest.main()
