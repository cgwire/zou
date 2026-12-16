import json
import unittest

from flask import Flask

from zou.app.utils.flask_utils import (
    ORJSONProvider,
    ParsedUserAgent,
    dumps_bytes,
    get_client_network,
    get_forwarded_ip,
    is_from_browser,
    rows_response,
)


class FlaskUtilsTestCase(unittest.TestCase):
    def test_is_from_browser_chrome(self):
        ua = ParsedUserAgent(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        self.assertTrue(is_from_browser(ua))

    def test_is_from_browser_firefox(self):
        ua = ParsedUserAgent(
            "Mozilla/5.0 (X11; Linux x86_64; rv:121.0) "
            "Gecko/20100101 Firefox/121.0"
        )
        self.assertTrue(is_from_browser(ua))

    def test_is_from_browser_safari(self):
        ua = ParsedUserAgent(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/17.2 Safari/605.1.15"
        )
        self.assertTrue(is_from_browser(ua))

    def test_is_from_browser_mobile(self):
        for user_agent in [
            "Mozilla/5.0 (Android 14; Mobile; rv:121.0) "
            "Gecko/121.0 Firefox/121.0",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/121.0 "
            "Mobile/15E148 Safari/605.1.15",
            "Mozilla/5.0 (Linux; Android 13; SAMSUNG SM-S918B) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "SamsungBrowser/23.0 Chrome/115.0.0.0 Mobile Safari/537.36",
            "Mozilla/5.0 (Linux; Android 10; HD1913) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36 "
            "EdgA/120.0.0.0",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Ubuntu Chromium/80.0 Chrome/80.0 "
            "Safari/537.36",
        ]:
            with self.subTest(user_agent=user_agent):
                self.assertTrue(is_from_browser(ParsedUserAgent(user_agent)))

    def test_is_not_from_browser_bot(self):
        ua = ParsedUserAgent("Googlebot/2.1")
        self.assertFalse(is_from_browser(ua))

    def test_is_not_from_browser_curl(self):
        ua = ParsedUserAgent("curl/7.68.0")
        self.assertFalse(is_from_browser(ua))

    def test_dumps_bytes_big_int(self):
        payload = {"frame": 2**70}
        self.assertEqual(json.loads(dumps_bytes(payload)), payload)

    def test_rows_response_stream_big_int(self):
        response = rows_response(
            {"compact": False}, iter([{"frame": 2**70}]), stream=True
        )
        lines = list(response.response)
        self.assertEqual(json.loads(lines[1]), {"frame": 2**70})

    def test_loads_keeps_keys_with_same_hash_apart(self):
        """
        These two keys have the same XXH3 hash: a JSON library that caches
        keys by hash must still read each one as itself.
        """
        provider = ORJSONProvider(Flask(__name__))
        first = {"admin": False}
        second = {"group:tkim2bobgfja6gmln7n": True}
        self.assertEqual(provider.loads(json.dumps(first)), first)
        self.assertEqual(provider.loads(json.dumps(second)), second)
        self.assertEqual(provider.loads(json.dumps(first)), first)

    def test_parsed_user_agent_properties(self):
        ua = ParsedUserAgent(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        self.assertEqual(ua.browser, "Chrome")
        self.assertEqual(ua.platform, "Linux")
        self.assertTrue(ua.version.startswith("120"))

    def test_the_forwarded_address_is_never_a_free_text(self):
        app = Flask(__name__)
        for header, address in [
            ("10.0.0.1, 10.0.0.2", "10.0.0.1"),
            ("2001:db8::1", "2001:db8::1"),
            ("<b>click here</b>", None),
            ("fe80::1%<b>click here</b>", None),
        ]:
            with self.subTest(header=header):
                with app.test_request_context(
                    headers={"X-Forwarded-For": header}
                ):
                    self.assertEqual(get_forwarded_ip(), address)
        with app.test_request_context():
            self.assertIsNone(get_forwarded_ip())

    def test_the_client_address_is_the_one_the_proxies_saw(self):
        app = Flask(__name__)
        for header, address in [
            ("8.8.8.8", "8.8.8.8"),
            # The client wrote the first address, to escape its counter.
            ("1.1.1.1, 8.8.8.8", "8.8.8.8"),
            ("free text, 8.8.8.8", "8.8.8.8"),
            # The load balancer is behind the public address.
            ("8.8.8.8, 10.0.0.2", "8.8.8.8"),
            # This can be the proxy of all the clients, for example Docker.
            ("192.168.1.20", None),
            ("::ffff:8.8.8.8", "8.8.8.8"),
            ("2a00:1450:4007:80e::200e", "2a00:1450:4007:80e::/64"),
            ("127.0.0.1", None),
            ("free text", None),
        ]:
            with self.subTest(header=header):
                with app.test_request_context(
                    headers={"X-Forwarded-For": header}
                ):
                    self.assertEqual(get_client_network(), address)
        for real_ip, address in [
            # The documented proxy does not clean X-Forwarded-For.
            ("8.8.4.4", "8.8.4.4"),
            # The documented proxy is behind a load balancer.
            ("10.0.0.2", "8.8.8.8"),
        ]:
            with self.subTest(real_ip=real_ip):
                with app.test_request_context(
                    headers={
                        "X-Real-IP": real_ip,
                        "X-Forwarded-For": "8.8.8.8",
                    }
                ):
                    self.assertEqual(get_client_network(), address)
        # Without the header, the address is the one of the proxy.
        with app.test_request_context(
            environ_base={"REMOTE_ADDR": "127.0.0.1"}
        ):
            self.assertIsNone(get_client_network())
