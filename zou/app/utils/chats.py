import asyncio
import logging
import re
from urllib.parse import urlsplit

from zou.app import config
from zou.app.utils.string import mask_secret

logger = logging.getLogger(__name__)
loghandler = logging.StreamHandler()
loghandler.setLevel(logging.INFO)
formatter = logging.Formatter(
    "%(asctime)s,%(msecs)d %(levelname)-8s [%(filename)s:%(lineno)d] %(message)s",
    datefmt="%Y-%m-%d:%H:%M:%S",
)
loghandler.setFormatter(formatter)
logger.addHandler(loghandler)


# In seconds. The gateway of Discord can stay silent.
DISCORD_TIMEOUT = 60


def escape_slack(text):
    """
    Escape the characters that start a link or a mention in a Slack message.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_markdown(text):
    """
    Escape the characters that start a link or a mention in a Mattermost or a
    Discord message.
    """
    return re.sub(r"([\\\[\]<>])", r"\\\1", text)


def send_to_slack(token, userid, message):
    if token:
        if userid:
            from slack_sdk import WebClient as SlackClient
            from slack_sdk.errors import SlackApiError

            try:
                client = SlackClient(token=token)
                blocks = [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": message},
                    }
                ]
                client.chat_postMessage(
                    channel=f"@{userid}",
                    blocks=blocks,
                    as_user=True,
                )
            except SlackApiError as exception:
                # Slack answered with a refusal (revoked token, unknown
                # user): the studio must fix a setting. It is not a failure
                # of Zou.
                logger.warning(
                    "Slack refused the notification: "
                    f"{exception.response.get('error')}"
                )
            except Exception:
                logger.error(
                    "Exception when sending a Slack notification:",
                    exc_info=True,
                )
        else:
            logger.warning("The userid of Slack user is not defined.")
    else:
        logger.warning(
            "The token of Slack for sending notifications is not defined."
        )


def send_to_mattermost(webhook, userid, message):
    if webhook:
        if userid:
            try:
                import requests

                # A Mattermost incoming webhook is a plain POST of a
                # JSON payload on the webhook URL.
                payload = {
                    "text": message["message"],
                    "channel": f"@{userid}",
                    "username": f"Kitsu - {message['project_name']}",
                    "icon_url": (
                        f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}"
                        "/img/kitsu.b07d6464.png"
                    ),
                }
                # A redirect could lead to a service of the internal network.
                response = requests.post(
                    webhook, json=payload, timeout=30, allow_redirects=False
                )
                response.raise_for_status()
                if response.is_redirect:
                    raise ValueError("the webhook answers with a redirect")
            except Exception as exception:
                # The requests errors include the webhook URL, and its path
                # is the secret: log a redacted message, not the traceback.
                error = str(exception).replace(webhook, mask_secret(webhook))
                webhook_path = urlsplit(webhook).path
                if webhook_path.strip("/"):
                    error = error.replace(webhook_path, "/********")
                logger.error(
                    "Exception when sending a Mattermost notification: "
                    f"{type(exception).__name__}: {error}"
                )
        else:
            logger.warning("The userid of Mattermost user is not defined.")
    else:
        logger.warning(
            "The webhook of Mattermost for sending notifications is not defined."
        )


def send_to_discord(token, userid, message):
    from discord import (
        Client as DiscordClient,
        Embed as DiscordEmbed,
        Intents as DiscordIntents,
    )

    async def send_to_discord_async(token, userid, message):
        intents = DiscordIntents.default()
        intents.members = True
        client = DiscordClient(intents=intents)

        @client.event
        async def on_ready(userid=userid, message=message):
            user_found = False
            for user in client.get_all_members():
                if not user.bot and (
                    (user.discriminator == "0" and user.name == userid)
                    or (f"{user.name}#{user.discriminator}" == userid)
                ):
                    embed = DiscordEmbed()
                    embed.description = message
                    await user.send(embed=embed)
                    user_found = True
                    break
            if not user_found:
                logger.info(f"User {userid} not found by Discord bot")

            await client.close()

        # At the end of the context, the client waits for the close task
        # that on_ready started. start() returns before this task ends. If
        # the loop closes then, it destroys the pending task.
        async with client:
            await client.start(token)

    if token:
        if userid:
            loop = None
            try:
                loop = asyncio.new_event_loop()
                loop.run_until_complete(
                    asyncio.wait_for(
                        send_to_discord_async(token, userid, message),
                        DISCORD_TIMEOUT,
                    )
                )
            except Exception:
                logger.error(
                    "Exception when sending a Discord notification:",
                    exc_info=True,
                )
            finally:
                if loop:
                    loop.close()
        else:
            logger.warning("The userid of Discord user is not defined.")
    else:
        logger.warning(
            "The token of the Discord bot for sending notifications is not defined."
        )
