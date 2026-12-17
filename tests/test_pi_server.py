"""End-to-end HTTP tests against a real server on localhost with fake devices."""

import http.client
import ipaddress
import json
import threading
import unittest

from helpers import FakeDevices, kb, mabs, mrel, consumer
import hid
import server

TOKEN = "test-token-0123456789abcdef"


class ServerTestCase(unittest.TestCase):
    allow = None

    def setUp(self):
        self.dev = FakeDevices()
        self.c = hid.Controller(self.dev.paths, key_delay=0)
        self.srv = server.make_server(self.c, TOKEN, "127.0.0.1", 0, self.allow)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dev.cleanup()

    def call(self, method, path, body=None, token=TOKEN, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        conn.close()
        return resp.status, payload


class AuthTests(ServerTestCase):
    def test_no_token(self):
        status, body = self.call("GET", "/health", token=None)
        self.assertEqual((status, body["ok"]), (401, False))

    def test_wrong_token(self):
        status, _ = self.call("POST", "/keyboard/press", {"keys": "a"}, token="nope")
        self.assertEqual(status, 401)
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_short_token_refused_at_startup(self):
        with self.assertRaises(RuntimeError):
            server.make_server(self.c, "short", "127.0.0.1", 0)


class PasswordFileTests(unittest.TestCase):
    def write(self, content):
        import tempfile

        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write(content)
        self.addCleanup(lambda: __import__("os").remove(f.name))
        return f.name

    def test_loads_and_strips(self):
        self.assertEqual(server.load_password(self.write("abcdefghijkl\n")), "abcdefghijkl")

    def test_missing_file_stops_server(self):
        with self.assertRaisesRegex(SystemExit, "install.sh"):
            server.load_password("/nonexistent/pihid/password")

    def test_short_password_stops_server(self):
        with self.assertRaisesRegex(SystemExit, "shorter than 12"):
            server.load_password(self.write("short\n"))


class AllowListTests(ServerTestCase):
    allow = [ipaddress.ip_network("10.0.0.0/8")]

    def test_ip_not_in_allowlist_rejected_even_with_token(self):
        status, _ = self.call("POST", "/keyboard/press", {"keys": "a"})
        self.assertEqual(status, 401)
        self.assertEqual(self.dev.reports("keyboard"), [])


class EndpointTests(ServerTestCase):
    def test_health(self):
        status, body = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(set(body["devices"]), set(hid.FUNCTIONS))
        self.assertTrue(all(d["writable"] for d in body["devices"].values()))
        self.assertNotIn("screen", body)  # the Pi stores no screen size

    def test_keys_listing(self):
        status, body = self.call("GET", "/keys")
        self.assertEqual(status, 200)
        self.assertIn("f12", body["keys"])

    def test_unknown_route(self):
        self.assertEqual(self.call("POST", "/nope", {})[0], 404)
        self.assertEqual(self.call("GET", "/mouse/click")[0], 404)

    def test_move(self):
        status, _ = self.call(
            "POST", "/mouse/move", {"x": 1919, "y": 1079, "width": 1920, "height": 1080}
        )
        self.assertEqual(status, 200)
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[0])[1:3], (32767, 32767))

    def test_move_with_screenshot_frame(self):
        self.call("POST", "/mouse/move", {"x": 640, "y": 360, "width": 1281, "height": 721})
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[0])[1:3], (16384, 16384))

    def test_move_relative(self):
        self.call("POST", "/mouse/move_relative", {"dx": 5, "dy": -5})
        self.assertEqual(mrel(self.dev.reports("mouse_rel")[0])[1:3], (5, -5))

    def test_click_variants(self):
        self.assertEqual(
            self.call("POST", "/mouse/click", {"x": 10, "y": 20, "width": 1920, "height": 1080})[0],
            200,
        )
        self.assertEqual(
            self.call("POST", "/mouse/click", {"button": "right", "count": 2, "interval_ms": 0})[0],
            200,
        )
        self.assertEqual([mrel(r)[0] for r in self.dev.reports("mouse_rel")], [2, 0, 2, 0])

    def test_down_up(self):
        self.call(
            "POST",
            "/mouse/down",
            {"button": "middle", "x": 1, "y": 1, "width": 1920, "height": 1080},
        )
        self.call("POST", "/mouse/up", {"button": "middle"})
        self.assertEqual([mabs(r)[0] for r in self.dev.reports("mouse_abs")], [4, 0])

    def test_scroll(self):
        self.call("POST", "/mouse/scroll", {"dy": -2})
        self.assertEqual(mrel(self.dev.reports("mouse_rel")[0])[3], -2)

    def test_drag(self):
        status, _ = self.call(
            "POST",
            "/mouse/drag",
            {
                "x1": 0,
                "y1": 0,
                "x2": 100,
                "y2": 100,
                "steps": 3,
                "duration_ms": 0,
                "width": 1920,
                "height": 1080,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[-1])[0], 0)

    def test_type(self):
        status, body = self.call("POST", "/keyboard/type", {"text": "hello", "delay_ms": 0})
        self.assertEqual((status, body["typed"]), (200, 5))
        self.assertEqual(len(self.dev.reports("keyboard")), 11)

    def test_press_and_hold(self):
        self.assertEqual(self.call("POST", "/keyboard/press", {"keys": "cmd+space"})[0], 200)
        self.call("POST", "/keyboard/down", {"keys": "shift"})
        self.call("POST", "/keyboard/up", {"keys": "shift"})
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (0, []))

    def test_media(self):
        self.call("POST", "/keyboard/press", {"keys": "mute"})
        self.assertEqual([consumer(r) for r in self.dev.reports("consumer")], [0xE2, 0])

    def test_release_all(self):
        self.call("POST", "/keyboard/down", {"keys": "ctrl"})
        status, _ = self.call("POST", "/release_all", {})
        self.assertEqual(status, 200)
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (0, []))

    def test_config_screen_removed(self):
        self.assertEqual(self.call("POST", "/config/screen", {"width": 10, "height": 10})[0], 404)


class ValidationTests(ServerTestCase):
    def assert400(self, path, body, contains=""):
        status, resp = self.call("POST", path, body)
        self.assertEqual(status, 400, resp)
        self.assertIn(contains, resp["error"])

    def test_missing_fields(self):
        self.assert400("/mouse/move", {"x": 1, "width": 1920, "height": 1080}, "'y'")
        self.assert400("/keyboard/type", {}, "'text'")
        self.assert400("/keyboard/press", {}, "'keys'")

    def test_wrong_types(self):
        self.assert400("/mouse/move", {"x": "10", "y": 10, "width": 1920, "height": 1080}, "number")
        self.assert400("/mouse/move", {"x": True, "y": 10, "width": 1920, "height": 1080}, "number")
        self.assert400("/keyboard/type", {"text": 5}, "string")

    def test_out_of_range(self):
        self.assert400(
            "/mouse/move", {"x": 5000, "y": 10, "width": 1920, "height": 1080}, "outside"
        )
        self.assert400("/mouse/click", {"count": 9}, "between")
        self.assert400("/mouse/scroll", {}, "dy")

    def test_half_point_or_frame(self):
        self.assert400("/mouse/click", {"x": 10, "width": 1920, "height": 1080}, "'y'")
        self.assert400("/mouse/move", {"x": 1, "y": 1, "width": 100}, "width")

    def test_coordinates_need_frame(self):
        self.assert400("/mouse/move", {"x": 1, "y": 1}, "width")
        self.assert400("/mouse/click", {"x": 1, "y": 1}, "width")
        self.assert400("/mouse/drag", {"x1": 0, "y1": 0, "x2": 1, "y2": 1}, "width")
        self.assertEqual(self.call("POST", "/mouse/click", {})[0], 200)  # in place: no frame

    def test_bad_keys(self):
        self.assert400("/keyboard/press", {"keys": "ctrl+banana"}, "banana")
        self.assert400("/keyboard/type", {"text": "naïve"}, "ï")

    def test_bad_json(self):
        status, _ = self.call("POST", "/keyboard/press", raw="{nope")
        self.assertEqual(status, 400)
        status, _ = self.call("POST", "/keyboard/press", raw="[1, 2]")
        self.assertEqual(status, 400)

    def test_nothing_sent_on_validation_error(self):
        self.call("POST", "/keyboard/type", {"text": "abc ✓"})
        self.assertEqual(self.dev.reports("keyboard"), [])


class SequenceTests(ServerTestCase):
    def test_sequence(self):
        status, body = self.call(
            "POST",
            "/sequence",
            {
                "actions": [
                    {"action": "mouse/click", "x": 100, "y": 100, "width": 1920, "height": 1080},
                    {"action": "sleep", "ms": 1},
                    {"action": "keyboard/type", "text": "hi", "delay_ms": 0},
                    {"action": "keyboard/press", "keys": "enter"},
                ]
            },
        )
        self.assertEqual((status, body["completed"]), (200, 4))
        self.assertEqual(kb(self.dev.reports("keyboard")[-2]), (0, [0x28]))

    def test_sequence_validates_names_before_running(self):
        status, _ = self.call(
            "POST",
            "/sequence",
            {
                "actions": [
                    {"action": "keyboard/press", "keys": "a"},
                    {"action": "format_disk"},
                ]
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_sequence_failure_releases_everything(self):
        status, body = self.call(
            "POST",
            "/sequence",
            {
                "actions": [
                    {"action": "keyboard/down", "keys": "shift"},
                    {"action": "mouse/down", "button": "left"},
                    {"action": "keyboard/press", "keys": "ctrl+banana"},
                ]
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("actions[2]", body["error"])
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (0, []))
        self.assertEqual(mrel(self.dev.reports("mouse_rel")[-1])[0], 0)

    def test_sequence_limits(self):
        self.assertEqual(self.call("POST", "/sequence", {"actions": []})[0], 400)
        too_long = [{"action": "sleep", "ms": 10000}] * 7
        self.assertEqual(self.call("POST", "/sequence", {"actions": too_long})[0], 400)


class UnavailableTests(ServerTestCase):
    def test_disconnected_device_gives_503(self):
        import os

        os.remove(self.dev.paths["mouse_abs"])
        self.c.abs.close()
        status, body = self.call(
            "POST", "/mouse/move", {"x": 1, "y": 1, "width": 1920, "height": 1080}
        )
        self.assertEqual(status, 503)
        self.assertIn("mouse_abs", body["error"])


if __name__ == "__main__":
    unittest.main()
