"""
Messages of the zou command line. Messages go to stderr, so stdout keeps
only the data that a script or an agent reads (a token, a JSON list, a
report). Click removes the colors when the stream is not a terminal, and
NO_COLOR removes them everywhere.

Exit codes: 0 when the command succeeds, 1 when it fails, 2 when the
arguments are not correct.
"""

import logging
import os

import click
from werkzeug.exceptions import HTTPException


def _echo(message, **style):
    click.secho(
        message,
        err=True,
        color=False if os.getenv("NO_COLOR") else None,
        **style,
    )


def info(message):
    _echo(message)


def success(message):
    _echo(message, fg="green")


def warning(message):
    _echo(f"Warning: {message}", fg="yellow")


def error(message):
    _echo(f"Error: {message}", fg="red")


def fail(message):
    """
    Stop the command with exit code 1. Click shows "Error: <message>".
    """
    raise click.ClickException(message)


def describe_exception(exception):
    """
    Return one line that names the exception and gives its message.
    """
    # A werkzeug exception raised without a description shows a generic
    # HTTP text ("The requested URL was not found..."), which is false on
    # a command line.
    if isinstance(exception, HTTPException):
        detail = vars(exception).get("description")
    else:
        detail = str(exception)
    name = type(exception).__name__
    return f"{name}: {detail}" if detail else name


class LevelFormatter(logging.Formatter):
    """
    Show the level only when it is not INFO, with the same words as the
    messages above.
    """

    def format(self, record):
        message = super().format(record)
        if record.levelno == logging.INFO:
            return message
        return f"{record.levelname.capitalize()}: {message}"


def configure_logging():
    """
    Send the logs of the services to stderr. LOGLEVEL sets the level
    (INFO by default).
    """
    handler = logging.StreamHandler()
    handler.setFormatter(LevelFormatter("%(message)s"))
    # basicConfig does nothing when the root logger has a handler, as
    # under pytest.
    logging.basicConfig(handlers=[handler])
    logging.getLogger().setLevel(os.getenv("LOGLEVEL", "INFO").upper())


class Group(click.Group):
    """
    A click group that shows an unexpected exception as one error line
    with exit code 1. LOGLEVEL=DEBUG shows the full traceback.
    """

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except (click.ClickException, click.exceptions.Exit, click.Abort):
            raise
        except Exception as exception:
            if logging.getLogger().isEnabledFor(logging.DEBUG):
                raise
            fail(
                f"{describe_exception(exception)}\n"
                "Set LOGLEVEL=DEBUG to show the traceback."
            )
