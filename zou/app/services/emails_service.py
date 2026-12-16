from babel.dates import format_datetime
from rq import Retry

from zou.app import config
from zou.app.exceptions import EpisodeNotFoundException
from zou.app.services import (
    entities_service,
    organisation_service,
    persons_service,
    projects_service,
    shots_service,
    task_types_service,
    templates_service,
)
from zou.app.stores import queue_store
from zou.app.utils import chats, date_helpers, emails
from zou.app.utils.email_i18n import get_email_translation
from zou.app.utils.string import mask_secret

# Chat channels on which a person can get notifications. Each item has:
# - the suffix of the person columns, the message keys and the chats
#   sender.
# - the organisation field that holds the credential.
# The service finds the sender when it calls it, and does not store it
# here. Because of this, a patch of zou.app.utils.chats still intercepts it.
CHAT_CHANNELS = [
    ("slack", "chat_token_slack"),
    ("mattermost", "chat_webhook_mattermost"),
    ("discord", "chat_token_discord"),
]

# An SMTP failure fails the email job: RQ sends it again after 1, 5 and
# 15 minutes, then keeps it in the failed registry.
EMAIL_RETRY = Retry(max=3, interval=[60, 300, 900])


def _is_notified(person):
    """
    Return True if the person wants a notification on one channel or more.
    """
    return (
        person["notifications_enabled"]
        or person["notifications_slack_enabled"]
        or person["notifications_mattermost_enabled"]
        or person["notifications_discord_enabled"]
    )


def _get_locale(person):
    """
    Return the locale to use when the service writes to the person.
    """
    return person.get("locale") or organisation_service.get_default_locale()


def _build_messages(
    email_message, chat_message, project, link_url, link_name, **texts
):
    """
    Build the message map per channel that send_notification expects. The
    chat message is a template: {link} and the given texts replace its
    fields. The users write these texts. Thus, escape them for each channel:
    a comment must not make the bot of the studio send a misleading link.
    The mattermost payload has the project name in addition to the text.
    """
    markdown_message = chat_message.format(
        link=f"[{chats.escape_markdown(link_name)}]({link_url})",
        **{key: chats.escape_markdown(text) for key, text in texts.items()},
    )
    return {
        "email_message": email_message,
        "slack_message": chat_message.format(
            link=f"<{link_url}|{chats.escape_slack(link_name)}>",
            **{key: chats.escape_slack(text) for key, text in texts.items()},
        ),
        "mattermost_message": {
            "message": markdown_message,
            "project_name": project["name"],
        },
        "discord_message": markdown_message,
    }


def send_notification(
    person_id, subject, messages, title="", force_email=False
):
    """
    Send a notification to the given person:

    - by email, if the person enabled email notifications or if force_email
      is set.
    - on each chat channel (Slack, Mattermost, Discord) that the person
      enabled.

    If the job queue is active, use it. The email Content-Language header
    is the locale of the person, or the default locale.
    """
    person = persons_service.get_person(person_id)
    email_message = messages["email_message"]
    chat_messages = {
        channel: messages[f"{channel}_message"] for channel, _ in CHAT_CHANNELS
    }
    email_locale = _get_locale(person)
    email_html_body = templates_service.generate_html_body(
        title, email_message, locale=email_locale
    )

    if person["notifications_enabled"] or force_email:
        if config.ENABLE_JOB_QUEUE:
            queue_store.job_queue.enqueue(
                emails.send_email,
                args=(
                    subject,
                    email_html_body,
                    person["email"],
                ),
                kwargs={"locale": email_locale, "raise_errors": True},
                retry=EMAIL_RETRY,
            )
        else:
            emails.send_email(
                subject, email_html_body, person["email"], locale=email_locale
            )

    for channel, credential_field in CHAT_CHANNELS:
        if not person[f"notifications_{channel}_enabled"]:
            continue
        organisation = organisation_service.get_organisation(sensitive=True)
        send_to_chat = getattr(chats, f"send_to_{channel}")
        args = (
            organisation.get(credential_field, ""),
            person[f"notifications_{channel}_userid"],
            chat_messages[channel],
        )
        if config.ENABLE_JOB_QUEUE:
            # RQ logs and stores the job description. By default, the
            # description is the call with its arguments: keep the
            # credential out of it.
            description = (
                f"{send_to_chat.__module__}.{send_to_chat.__name__}("
                f"{mask_secret(args[0])!r}, {args[1]!r}, ...)"
            )
            queue_store.job_queue.enqueue(
                send_to_chat, args=args, description=description
            )
        else:
            send_to_chat(*args)

    return True


def send_comment_notification(person_id, author_id, comment, task):
    """
    Send a notification email to the person that has the given person ID.
    The email says that a new comment was posted. The email content uses
    the locale of the recipient.
    """
    person = persons_service.get_person(person_id)
    project = projects_service.get_project(task["project_id"])
    locale = _get_locale(person)
    if _is_notified(person):
        task_status = task_types_service.get_task_status(
            task["task_status_id"]
        )
        task_status_name = task_status["short_name"].upper()
        author, task_name, task_url = get_task_descriptors(author_id, task)
        subject = get_email_translation(
            locale,
            "comment_subject",
            task_status_name=task_status_name,
            author_first_name=author["first_name"],
            task_name=task_name,
        )
        email_params = {
            "author_full_name": author["full_name"],
            "task_url": task_url,
            "task_name": task_name,
            "task_status_name": task_status_name,
        }
        if len(comment["text"]) > 0:
            email_message = get_email_translation(
                locale,
                "comment_body_with_text",
                comment_text=comment["text"],
                **email_params,
            )
            chat_message = (
                "*{author}* wrote a comment on {link} and set the status to "
                "*{status}*.\n\n_{text}_\n"
            )
        else:
            email_message = get_email_translation(
                locale, "comment_body_status_only", **email_params
            )
            chat_message = (
                "*{author}* changed status of {link} to *{status}*.\n"
            )

        title = get_email_translation(locale, "comment_title")
        messages = _build_messages(
            email_message,
            chat_message,
            project,
            task_url,
            task_name,
            author=author["full_name"],
            status=task_status_name,
            text=comment["text"],
        )
        send_notification(person_id, subject, messages, title)

    return True


def send_mention_notification(person_id, author_id, comment, task):
    """
    Send a notification email to the person that has the given person ID.
    The email says that someone mentioned this person. The email content
    uses the locale of the recipient.
    """
    person = persons_service.get_person(person_id)
    project = projects_service.get_project(task["project_id"])
    locale = _get_locale(person)
    if _is_notified(person):
        author, task_name, task_url = get_task_descriptors(author_id, task)
        subject = get_email_translation(
            locale,
            "mention_subject",
            author_first_name=author["first_name"],
            task_name=task_name,
        )
        email_message = get_email_translation(
            locale,
            "mention_body",
            author_full_name=author["full_name"],
            task_url=task_url,
            task_name=task_name,
            comment_text=comment["text"],
        )
        title = get_email_translation(locale, "mention_title")
        messages = _build_messages(
            email_message,
            "*{author}* mentioned you in a comment on {link}.\n\n_{text}_\n",
            project,
            task_url,
            task_name,
            author=author["full_name"],
            text=comment["text"],
        )
        return send_notification(person_id, subject, messages, title)
    else:
        return True


def send_assignation_notification(person_id, author_id, task):
    """
    Send a notification email to the person that has the given person ID.
    The email says that someone assigned this person to a task. The email
    content uses the locale of the recipient.
    """
    person = persons_service.get_person(person_id)
    project = projects_service.get_project(task["project_id"])
    locale = _get_locale(person)
    if _is_notified(person):
        author, task_name, task_url = get_task_descriptors(author_id, task)
        subject = get_email_translation(
            locale, "assignation_subject", task_name=task_name
        )
        email_message = get_email_translation(
            locale,
            "assignation_body",
            author_full_name=author["full_name"],
            task_url=task_url,
            task_name=task_name,
        )
        title = get_email_translation(locale, "assignation_title")
        messages = _build_messages(
            email_message,
            "*{author}* assigned you to {link}.\n",
            project,
            task_url,
            task_name,
            author=author["full_name"],
        )
        return send_notification(person_id, subject, messages, title)
    return True


def get_task_descriptors(person_id, task):
    """
    Build the task data that the notification emails need: the author
    object, the full task name and the task URL.
    """
    author = persons_service.get_person(person_id)
    project = projects_service.get_project(task["project_id"])
    task_type = task_types_service.get_task_type(task["task_type_id"])
    entity = entities_service.get_entity(task["entity_id"])
    entity_name, episode_id, _ = entities_service.get_full_entity_name(
        entity["id"]
    )

    episode_segment = ""
    entity_type = "assets"
    if task_type["for_entity"] == "Shot":
        entity_type = "shots"
    elif task_type["for_entity"] == "Edit":
        entity_type = "edits"
    if project["production_type"] == "tvshow":
        # An asset of a tv show has no episode. Kitsu reads "main" as the
        # pseudo episode that holds these assets. The playlist url below
        # already uses it. Without it, each mail about such a task had a
        # link to /episodes/None/.
        episode_segment = f"/episodes/{episode_id or 'main'}"

    task_name = f"{project['name']} / {entity_name} / {task_type['name']}"
    task_url = (
        f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}/productions/"
        f"{task['project_id']}{episode_segment}/{entity_type}/tasks/{task['id']}"
    )
    return author, task_name, task_url


def send_reply_notification(person_id, author_id, task, reply):
    """
    Send a notification email to the person that has the given person ID.
    The email says that a new reply was posted. The email content uses the
    locale of the recipient.
    """
    person = persons_service.get_person(person_id)
    locale = _get_locale(person)
    if _is_notified(person):
        task_types_service.get_task_status(task["task_status_id"])
        project = projects_service.get_project(task["project_id"])
        author, task_name, task_url = get_task_descriptors(author_id, task)
        subject = get_email_translation(
            locale,
            "reply_subject",
            author_first_name=author["first_name"],
            task_name=task_name,
        )
        email_message = get_email_translation(
            locale,
            "reply_body",
            author_full_name=author["full_name"],
            task_url=task_url,
            task_name=task_name,
            reply_text=reply["text"],
        )
        title = get_email_translation(locale, "reply_title")
        messages = _build_messages(
            email_message,
            "*{author}* wrote a reply on {link}.\n\n_{text}_\n",
            project,
            task_url,
            task_name,
            author=author["full_name"],
            text=reply["text"],
        )
        send_notification(person_id, subject, messages, title)
    return True


def send_playlist_ready_notification(person_id, author_id, playlist):
    """
    Send a notification email to the person that has the given person ID.
    The email says that a new playlist is ready. The email content uses the
    locale of the recipient.
    """
    person = persons_service.get_person(person_id)
    author = persons_service.get_person(author_id)
    project = projects_service.get_project(playlist["project_id"])
    locale = _get_locale(person)
    # A playlist can have no episode, or an episode that does not exist
    # any more.
    episode = None
    try:
        episode = shots_service.get_episode(playlist["episode_id"])
    except EpisodeNotFoundException:
        pass

    if _is_notified(person):
        playlist_url = f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}/productions/{playlist['project_id']}/"

        if episode is not None:
            playlist_url += (
                f"episodes/{episode['id']}/playlists/{playlist['id']}"
            )
        elif (
            project["production_type"] == "tvshow"
            and playlist["for_entity"] == "asset"
        ):
            if playlist["is_for_all"]:
                playlist_url += f"episodes/all/playlists/{playlist['id']}"
            else:
                playlist_url += f"episodes/main/playlists/{playlist['id']}"
        else:
            playlist_url += f"playlists/{playlist['id']}"

        if episode is not None:
            episode_segment = get_email_translation(
                locale,
                "playlist_episode_segment",
                episode_name=episode["name"],
            )
        else:
            episode_segment = ""

        title = get_email_translation(locale, "playlist_title")
        subject = get_email_translation(
            locale,
            "playlist_subject",
            playlist_name=playlist["name"],
            project_name=project["name"],
        )

        email_message = get_email_translation(
            locale,
            "playlist_body",
            author_full_name=author["full_name"],
            playlist_url=playlist_url,
            playlist_name=playlist["name"],
            episode_segment=episode_segment,
            project_name=project["name"],
        )

        if len(playlist["shots"]) > 1:
            email_message += get_email_translation(
                locale,
                "playlist_elements_count",
                count=len(playlist["shots"]),
            )

        messages = _build_messages(
            email_message,
            "*{author}* notifies you that a playlist {link} is ready for a "
            "review under {episode}the project {project_name}.",
            project,
            playlist_url,
            playlist["name"],
            author=author["full_name"],
            episode=episode_segment,
            project_name=project["name"],
        )
        send_notification(
            person_id, subject, messages, title, force_email=True
        )


def send_share_invitation(
    recipient_email,
    author,
    playlist,
    project,
    share_url,
    message=None,
    locale=None,
):
    """
    Send a shared-playlist review invitation by email. The recipients are
    raw email addresses, not ``Person`` entries. Because of this, guests
    without a Kitsu account can also get an invitation. The service keeps
    no trace of the invitation: no DB record and no new Person.
    """
    email_locale = locale or organisation_service.get_default_locale()
    title = get_email_translation(email_locale, "share_invitation_title")
    subject = get_email_translation(
        email_locale,
        "share_invitation_subject",
        author_full_name=author["full_name"],
        playlist_name=playlist["name"],
    )
    email_message = get_email_translation(
        email_locale,
        "share_invitation_body",
        author_full_name=author["full_name"],
        playlist_name=playlist["name"],
        project_name=project["name"],
        share_url=share_url,
    )
    if message:
        email_message += get_email_translation(
            email_locale,
            "share_invitation_message_segment",
            message=message,
        )
    email_html_body = templates_service.generate_html_body(
        title, email_message, locale=email_locale
    )
    if config.ENABLE_JOB_QUEUE:
        queue_store.job_queue.enqueue(
            emails.send_email,
            args=(subject, email_html_body, recipient_email),
            kwargs={"locale": email_locale, "raise_errors": True},
            retry=EMAIL_RETRY,
        )
    else:
        emails.send_email(
            subject, email_html_body, recipient_email, locale=email_locale
        )


def send_password_changed_by_admin_email(person, person_IP=None):
    """
    Send an email to the person to say that an admin changed their
    password.
    """
    _send_admin_action_email(
        person, "auth_password_changed_by_admin", person_IP=person_IP
    )


def send_2fa_disabled_by_admin_email(person, person_IP=None):
    """
    Send an email to the person to say that an admin disabled their 2FA.
    """
    _send_admin_action_email(
        person, "auth_2fa_disabled_by_admin", person_IP=person_IP
    )


def _send_admin_action_email(person, translation_prefix, person_IP=None):
    """
    Tell a person that an admin did an action on their account. The prefix
    gives the three translation keys (_subject, _title, _body).
    """
    organisation = organisation_service.get_organisation()
    locale = persons_service.get_email_locale(person)
    time_string = format_datetime(
        date_helpers.get_utc_now_datetime(),
        tzinfo=person.get("timezone"),
        locale=person.get("locale"),
    )
    subject = get_email_translation(
        locale,
        f"{translation_prefix}_subject",
        organisation_name=organisation["name"],
    )
    title = get_email_translation(locale, f"{translation_prefix}_title")
    html = get_email_translation(
        locale,
        f"{translation_prefix}_body",
        first_name=person["first_name"],
        time_string=time_string,
        person_IP=person_IP or "",
    )
    email_html_body = templates_service.generate_html_body(
        title, html, locale=locale
    )
    emails.send_email(subject, email_html_body, person["email"], locale=locale)
