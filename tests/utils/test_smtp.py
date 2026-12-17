import smtplib
import socket
from unittest.mock import patch

from flask_mail import Message

from tests.base import ApiTestCase
from zou.app import app, mail
from zou.app.utils import smtp


class SmtpTimeoutTestCase(ApiTestCase):
    def test_a_silent_server_does_not_block_the_sender(self):
        # The server accepts the connection and never sends its greeting.
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            with (
                patch.object(smtp, "SMTP_TIMEOUT", 0.2),
                patch.object(app.extensions["mail"], "server", "127.0.0.1"),
                patch.object(app.extensions["mail"], "port", port),
                patch.object(app.extensions["mail"], "suppress", False),
                self.assertRaises(smtplib.SMTPServerDisconnected),
            ):
                mail.send(
                    Message(
                        subject="Subject",
                        body="Body",
                        sender="kitsu@example.com",
                        recipients=["john@example.com"],
                    )
                )
