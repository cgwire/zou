import os
import subprocess
import sys
import unittest


class SecretKeyGuardTestCase(unittest.TestCase):
    """
    Zou refuses to serve HTTP with the public default SECRET_KEY (JWT
    forgery), but CLI commands must keep working with it. The guard fires
    at config import, so it is observed from fresh interpreters where
    neither pytest nor a caller has set the variable.
    """

    def _run(self, code):
        env = dict(os.environ)
        env.pop("SECRET_KEY", None)
        env.pop("DEBUG", None)
        return subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            env=env,
        )

    def test_server_context_rejects_default_secret_key(self):
        result = self._run("import zou.app.config")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"insecure default", result.stderr)

    def test_cli_context_allows_default_secret_key(self):
        result = self._run("import zou.cli; import zou.app.config")
        self.assertEqual(result.returncode, 0, result.stderr)


class SecureCookieTestCase(unittest.TestCase):
    """
    DOMAIN_PROTOCOL is https by default, also on a studio that uses HTTP. A
    Secure cookie would close the login there: only an explicit https counts.
    """

    def test_the_cookies_are_secure_on_an_explicit_https_only(self):
        for protocol, expected in (
            (None, b"False False"),
            ("http", b"False False"),
            ("https", b"True True"),
        ):
            with self.subTest(protocol=protocol):
                env = {**os.environ, "SECRET_KEY": "not-the-default-one"}
                env.pop("DOMAIN_PROTOCOL", None)
                if protocol is not None:
                    env["DOMAIN_PROTOCOL"] = protocol
                output = subprocess.check_output(
                    [
                        sys.executable,
                        "-c",
                        "from zou.app import config; print("
                        "config.JWT_COOKIE_SECURE, "
                        "config.SESSION_COOKIE_SECURE)",
                    ],
                    env=env,
                )
                self.assertEqual(output.strip(), expected)
