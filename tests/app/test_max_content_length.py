import io
from unittest.mock import patch

from tests.base import ApiTestCase
from zou.app import app


class MaxContentLengthTestCase(ApiTestCase):
    def post_login(self):
        return self.app.post(
            "auth/login",
            data=b"x" * 2048,
            headers={"Content-type": "application/json"},
        )

    def test_limits_are_configured(self):
        self.assertIsNotNone(app.config["MAX_CONTENT_LENGTH"])
        self.assertGreater(app.config["MAX_JSON_CONTENT_LENGTH"], 0)

    def test_oversized_body_is_rejected(self):
        with patch.dict(app.config, {"MAX_CONTENT_LENGTH": 1024}):
            self.assertEqual(self.post_login().status_code, 413)

    def test_oversized_json_body_is_rejected(self):
        with patch.dict(app.config, {"MAX_JSON_CONTENT_LENGTH": 1024}):
            self.assertEqual(self.post_login().status_code, 413)

    def test_the_json_limit_leaves_the_uploads_alone(self):
        with patch.dict(app.config, {"MAX_JSON_CONTENT_LENGTH": 1024}):
            response = self.app.post(
                "auth/login",
                data={"file": (io.BytesIO(b"x" * 2048), "movie.mp4")},
            )
            self.assertNotEqual(response.status_code, 413)
