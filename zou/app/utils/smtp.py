import smtplib

from flask import current_app
from flask_mail import Connection, Mail

# In seconds. Without it, a server that accepts the connection and then stays
# silent blocks the request or the job forever.
SMTP_TIMEOUT = 30


class TimeoutConnection(Connection):
    """
    The connection of Flask-Mail, which has no setting for the timeout.
    """

    def configure_host(self):
        smtp_class = smtplib.SMTP_SSL if self.mail.use_ssl else smtplib.SMTP
        host = smtp_class(
            self.mail.server, self.mail.port, timeout=SMTP_TIMEOUT
        )
        host.set_debuglevel(int(self.mail.debug))
        if self.mail.use_tls:
            host.starttls()
        if self.mail.username and self.mail.password:
            host.login(self.mail.username, self.mail.password)
        return host


class TimeoutMail(Mail):
    """
    The Flask-Mail extension, with a timeout on the SMTP server.
    """

    def connect(self):
        return TimeoutConnection(current_app.extensions["mail"])
