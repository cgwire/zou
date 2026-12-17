from sqlalchemy import and_, func, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import aliased, selectinload

from zou.app import db
from zou.app.exceptions import (
    NotificationNotFoundException,
    PersonNotFoundException,
    WrongParameterException,
)
from zou.app.models.comment import Comment
from zou.app.models.notification import Notification
from zou.app.models.person import DepartmentLink, Person
from zou.app.models.playlist import Playlist
from zou.app.models.project import Project, ProjectPersonLink
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.services import (
    emails_service,
    entities_service,
    permissions_service,
    persons_service,
    projects_service,
    subscriptions_service,
    tasks_service,
    user_service,
)
from zou.app.utils import events, fields, query as query_utils


def _emit_notification(notification, recipient_id, project_id):
    """
    Tell the client of the recipient that a notification arrived. This event is
    not persisted: the notification row is the record, and the event is only
    the live signal.
    """
    events.emit(
        "notification:new",
        {"notification_id": notification["id"], "person_id": recipient_id},
        project_id=project_id,
        persist=False,
    )


def create_notification(
    person_id,
    comment_id=None,
    author_id=None,
    task_id=None,
    reply_id=None,
    read=False,
    change=False,
    type="comment",
    created_at=None,
    playlist_id=None,
):
    """
    Create a new notification for the given person and return it as a dict.
    """
    creation_date = fields.get_default_date_object(created_at)
    notification = Notification.create(
        read=read,
        change=change,
        person_id=person_id,
        author_id=author_id,
        task_id=task_id,
        comment_id=comment_id,
        reply_id=reply_id,
        playlist_id=playlist_id,
        type=type,
        created_at=creation_date,
    )
    return notification.serialize()


def _create_notifications(recipient_ids, **data):
    """
    Create the same notification for each of the given persons, in one
    commit. Return the list of the (person id, notification dict) pairs.
    """
    if not recipient_ids:
        return []
    notifications = [
        (
            recipient_id,
            Notification.create_no_commit(person_id=recipient_id, **data),
        )
        for recipient_id in recipient_ids
    ]
    db.session.flush()
    # Before the commit: it expires the rows, and each one reads itself again.
    pairs = [
        (recipient_id, notification.serialize())
        for recipient_id, notification in notifications
    ]
    Notification.commit()
    return pairs


def get_notification_recipients(task, replies=None):
    """
    Return the set of the ids of the notification recipients for the given
    task:
    - the assignees,
    - the people subscribed to the task or to its sequence,
    - the authors of the given replies.
    """
    if replies is None:
        replies = []
    recipients = set(task["assignees"])
    for subscription in subscriptions_service.get_task_subscriptions(task):
        recipients.add(str(subscription.person_id))
    for (
        subscription
    ) in subscriptions_service.get_sequence_subscriptions_for_task(task):
        recipients.add(str(subscription.person_id))
    for reply in replies:
        recipients.add(reply["person_id"])
    return recipients


def _with_task_access(person_ids, task):
    """
    Keep only the people who can access the given task. Whatever made them a
    recipient, nobody gets a notification about a comment on a task that the
    API refuses to them.
    """
    kept = []
    for person_id in person_ids:
        try:
            if permissions_service.can_access_task(person_id, task):
                kept.append(person_id)
        except PersonNotFoundException:
            pass
    return kept


def create_notifications_for_task_and_comment(task, comment, change=False):
    """
    For the given task and comment, create a notification for each assignee and
    subscriber of the task. Create a mention notification for each person
    mentioned in the comment. Only the people who can access the task get a
    notification. Send the emails, emit notification:new for each notification
    and return the ids of the recipients that are not mentions.
    """
    recipient_ids = get_notification_recipients(task)
    if comment["person_id"] in recipient_ids:
        recipient_ids.remove(comment["person_id"])
    author_id = comment["person_id"]
    task = tasks_service.get_task(comment["object_id"])
    recipient_ids = _with_task_access(recipient_ids, task)

    for recipient_id, notification in _create_notifications(
        recipient_ids,
        comment_id=comment["id"],
        author_id=author_id,
        task_id=task["id"],
        change=change,
        type="comment",
    ):
        try:
            if permissions_service.can_read_comment(
                recipient_id, comment, task["project_id"]
            ):
                emails_service.send_comment_notification(
                    recipient_id, author_id, comment, task
                )
            _emit_notification(notification, recipient_id, task["project_id"])
        except PersonNotFoundException:
            pass

    mentions = get_mentioned_people(task["project_id"], comment)
    for recipient_id, notification in _create_notifications(
        _with_task_access(mentions - {author_id}, task),
        comment_id=comment["id"],
        author_id=author_id,
        task_id=task["id"],
        type="mention",
    ):
        if permissions_service.can_read_comment(
            recipient_id, comment, task["project_id"]
        ):
            emails_service.send_mention_notification(
                recipient_id, author_id, comment, task
            )
        _emit_notification(notification, recipient_id, task["project_id"])

    return recipient_ids


def get_mentioned_people(project_id, comment):
    """
    Return all people mentioned in the comment: the people mentioned with their
    name, and the people mentioned with their department.
    """
    # A set: a person can be named and be in one or more of the departments.
    # No unique constraint refuses the second notification.
    mentions = set(comment["mentions"])
    for department_id in comment["department_mentions"]:
        persons = projects_service.get_department_team(
            project_id, department_id
        )
        for person in persons:
            mentions.add(str(person.id))
    return mentions


def create_notifications_for_task_and_reply(task, comment, reply):
    """
    For the given task, comment and reply, create a notification for:
    - each assignee and subscriber of the task,
    - the author of the comment,
    - the authors of its replies.

    Create a mention notification for each person mentioned in the reply. Only
    the people who can access the task get a notification. Send the emails,
    emit notification:new for each notification and return the ids of the
    recipients that are not mentions.
    """
    if comment.get("is_draft", False):
        # A draft notifies nobody, and the replies under it are part of it.
        return []
    recipient_ids = get_notification_recipients(task, comment["replies"])
    if reply["person_id"] in recipient_ids:
        recipient_ids.remove(reply["person_id"])
    author_id = reply["person_id"]
    if author_id != comment["person_id"]:
        recipient_ids.add(comment["person_id"])
    task = tasks_service.get_task(comment["object_id"])
    recipient_ids = _with_task_access(recipient_ids, task)
    for recipient_id, notification in _create_notifications(
        recipient_ids,
        comment_id=comment["id"],
        author_id=author_id,
        task_id=task["id"],
        reply_id=reply["id"],
        type="reply",
        created_at=fields.get_default_date_object(reply["created_at"]),
    ):
        try:
            if permissions_service.can_read_reply(
                recipient_id, comment, author_id, task["project_id"]
            ):
                emails_service.send_reply_notification(
                    recipient_id, author_id, task, reply
                )
            _emit_notification(notification, recipient_id, task["project_id"])
        except PersonNotFoundException:
            pass

    mentions = get_mentioned_people(task["project_id"], reply)
    for recipient_id, notification in _create_notifications(
        _with_task_access(mentions - {author_id}, task),
        comment_id=comment["id"],
        author_id=author_id,
        task_id=task["id"],
        reply_id=reply["id"],
        type="reply-mention",
    ):
        if permissions_service.can_read_reply(
            recipient_id, comment, author_id, task["project_id"]
        ):
            emails_service.send_mention_notification(
                recipient_id, author_id, comment, task
            )
        _emit_notification(notification, recipient_id, task["project_id"])

    return recipient_ids


def reset_notifications_for_mentions(comment, editor_id, previous_mentions):
    """
    Align the mention notifications of the given comment with an edit of its
    text. previous_mentions contains the mentions of the text before the edit.
    They are read in the production as it is now, as the mentions of the new
    text are.

    - The people who are not mentioned anymore lose their notification.
    - The people that the text did not name before get one, if they did not
      make the edit.
    - The other people keep their notification as it is, with its read status,
      or still have none.

    The people with no notification can be the author, an editor who named
    themselves, or a person named before they joined the production. They can
    also have a row that the removal of old data deleted. Return the created
    notifications.
    """
    if comment.get("is_draft", False):
        # A draft notifies nobody: its release is the post moment, and the
        # normal post path then creates the notifications of its final text.
        return []
    task = tasks_service.get_task(comment["object_id"])
    # Use the author of the comment, also when another person adds the mention.
    # The listing uses the role of this author to hide the text of a client
    # comment from artists.
    author_id = comment["person_id"]
    mentions = set(get_mentioned_people(task["project_id"], comment))
    named_before = set(
        get_mentioned_people(task["project_id"], previous_mentions)
    )
    # Delete only the mention notifications: this function aligns only them.
    # The notifications that the replies of that comment created belong to the
    # replies. delete_reply removes them, and nothing here can create them
    # again.
    Notification.delete_all_by(
        Notification.person_id.not_in(list(mentions)),
        type="mention",
        comment_id=comment["id"],
    )
    notified_ids = {
        str(notification.person_id)
        for notification in Notification.get_all_by(
            type="mention", comment_id=comment["id"]
        )
    }
    notifications = []
    for recipient_id, notification in _create_notifications(
        _with_task_access(
            mentions - named_before - notified_ids - {str(editor_id)}, task
        ),
        comment_id=comment["id"],
        author_id=author_id,
        task_id=comment["object_id"],
        type="mention",
    ):
        if permissions_service.can_read_comment(
            recipient_id, comment, task["project_id"]
        ):
            emails_service.send_mention_notification(
                recipient_id, author_id, comment, task
            )
        notifications.append(notification)
        _emit_notification(notification, recipient_id, task["project_id"])
    return notifications


def create_assignation_notification(task_id, person_id, author_id=None):
    """
    Create a notification after a task assignment, send the email and emit
    notification:new. If the author assigned the task to themselves, return
    None.
    """
    task = tasks_service.get_task_raw(task_id)
    if author_id is None:
        author_id = task.assigner_id

    if str(author_id) == person_id:
        return None

    notification = create_notification(
        person_id, author_id=author_id, task_id=task_id, type="assignation"
    )
    emails_service.send_assignation_notification(
        person_id, author_id, task.serialize()
    )
    _emit_notification(notification, person_id, str(task.project_id))
    return notification


def get_notifications_for_project(
    project_id, page=0, limit=None, cursor_id=None
):
    """
    Return all notifications of the given project, a page of them, or the
    notifications after a cursor (see query_utils.get_paginated_results).
    """
    query = (
        Notification.query.join(Task)
        .filter(Task.project_id == project_id)
        .order_by(Notification.updated_at.desc())
    )
    return query_utils.get_paginated_results(
        query, page, limit, cursor_id=cursor_id
    )


def notify_clients_playlist_ready(
    playlist, studio_id=None, department_id=None
):
    """
    Tell the clients that the given playlist is ready. For each client of the
    project, create a notification, send an email and emit notification:new.
    Skip the bots and the preview accounts. If a studio or a department is
    given, it limits the recipients.
    """
    author = persons_service.get_current_user()
    project_id = playlist["project_id"]
    query = (
        Person.query.join(ProjectPersonLink)
        .filter(Person.is_bot == False)
        .filter(Person.preview_project_id.is_(None))
        .filter(func.coalesce(ProjectPersonLink.role, Person.role) == "client")
        .filter(ProjectPersonLink.project_id == project_id)
    )

    if studio_id is not None and studio_id != "":
        query = query.filter(Person.studio_id == studio_id)

    if department_id is not None and department_id != "":
        query = (
            query.join(DepartmentLink)
            .filter(DepartmentLink.department_id == department_id)
            .distinct()
        )

    author_id = author["id"]
    for recipient_id, notification in _create_notifications(
        [str(client.id) for client in query.all()],
        author_id=author_id,
        playlist_id=playlist["id"],
        type="playlist-ready",
    ):
        emails_service.send_playlist_ready_notification(
            recipient_id, author_id, playlist
        )
        _emit_notification(notification, recipient_id, playlist["project_id"])


def get_notification(notification_id):
    """
    Return the notification that has the given ID as a dict.
    """
    notifications = get_last_notifications(notification_id)

    if len(notifications) == 0:
        raise NotificationNotFoundException

    return notifications[0]


def update_notification(notification_id, read):
    """
    Update the read status of the given notification. Emit
    notification:read or notification:unread. If the notification does not
    belong to the current user, raise NotificationNotFoundException.
    """
    current_user = persons_service.get_current_user()
    notification = Notification.get_by(
        id=notification_id, person_id=current_user["id"]
    )
    if notification is None:
        raise NotificationNotFoundException
    notification.update({"read": read})
    if read:
        events.emit(
            "notification:read",
            {
                "person_id": current_user["id"],
                "notification_id": notification_id,
            },
        )
    else:
        events.emit(
            "notification:unread",
            {
                "person_id": current_user["id"],
                "notification_id": notification_id,
            },
        )
    return notification.serialize()


def get_last_notifications(
    notification_id=None,
    after=None,
    before=None,
    task_type_id=None,
    task_status_id=None,
    notification_type=None,
    read=None,
    watching=None,
):
    """
    Return the last 100 notifications of the user.
    """
    # These values go to the query as raw values. Thus, the driver refuses
    # them: a malformed id raises a StatementError at bind time, and a
    # malformed date raises a DataError at execution. Both gave a 500.
    for id_field, value in (
        ("notification_id", notification_id),
        ("task_type_id", task_type_id),
        ("task_status_id", task_status_id),
    ):
        if value is not None and not fields.is_valid_id(value):
            raise WrongParameterException(
                f"Invalid UUID format for {id_field}: {value}"
            )

    current_user = persons_service.get_current_user()
    Author = aliased(Person, name="author")
    is_current_user_artist = current_user["role"] == "user"
    result = []
    query = (
        Notification.query.filter_by(person_id=current_user["id"])
        .order_by(Notification.created_at.desc())
        .join(Author, Author.id == Notification.author_id)
        .outerjoin(Task, Task.id == Notification.task_id)
        .outerjoin(Project, Project.id == Task.project_id)
        .outerjoin(
            Subscription,
            and_(
                Subscription.task_id == Task.id,
                Subscription.person_id == current_user["id"],
            ),
        )
        .outerjoin(Comment, Comment.id == Notification.comment_id)
        .add_columns(
            Project.id,
            Project.name,
            Task.task_type_id,
            Comment.id,
            Comment.task_status_id,
            Comment.text,
            Comment.replies,
            Task.entity_id,
            Subscription.id,
            Author.role,
        )
    )

    query = _filter_notifications(
        query,
        notification_id,
        after,
        before,
        task_type_id,
        task_status_id,
        notification_type,
        read,
        watching,
    )

    try:
        # The query is lazy. If the driver refuses a date, the error occurs
        # here, not when the filters above are added.
        notifications = query.limit(100).all()
    except DataError:
        raise WrongParameterException("Wrong date format for after or before.")

    context = _load_notification_context(notifications)
    project_roles = user_service.get_team_project_roles()
    for row in notifications:
        result.append(
            _serialize_notification(
                row, is_current_user_artist, project_roles, context
            )
        )

    return result


def _load_notification_context(notifications):
    """
    Load the targets of the notification rows with a fixed number of
    queries:
    - the comments with their previews and mentions
    - the playlists with their project
    - the full names of the entities.
    A read per row used up to five queries for each notification. The
    clients poll this list.
    """
    comment_ids = set()
    playlist_ids = set()
    entity_ids = set()
    for row in notifications:
        notification = row[0]
        comment_id = row[4]
        task_entity_id = row[8]
        if comment_id is not None:
            comment_ids.add(comment_id)
        if notification.playlist_id is not None:
            playlist_ids.add(notification.playlist_id)
        elif task_entity_id is not None:
            entity_ids.add(task_entity_id)

    comments = {}
    if comment_ids:
        comments = {
            str(comment.id): comment
            for comment in Comment.query.options(
                selectinload(Comment.previews),
                selectinload(Comment.mentions),
                selectinload(Comment.department_mentions),
            ).filter(Comment.id.in_(list(comment_ids)))
        }

    playlists = {}
    if playlist_ids:
        for playlist, project_name in (
            Playlist.query.join(Project, Project.id == Playlist.project_id)
            .filter(Playlist.id.in_(list(playlist_ids)))
            .with_entities(Playlist, Project.name)
            .all()
        ):
            playlists[str(playlist.id)] = (playlist, project_name)

    return {
        "comments": comments,
        "playlists": playlists,
        "entity_names": entities_service.get_full_entity_names(
            [str(entity_id) for entity_id in entity_ids]
        ),
    }


def _filter_notifications(
    query,
    notification_id,
    after,
    before,
    task_type_id,
    task_status_id,
    notification_type,
    read,
    watching,
):
    """
    Limit the notification list to the criteria that the caller gave.
    """
    if notification_id is not None:
        query = query.filter(Notification.id == notification_id)

    if after is not None:
        query = query.filter(
            Notification.created_at
            > func.cast(after, Notification.created_at.type)
        )

    if before is not None:
        query = query.filter(
            Notification.created_at
            < func.cast(before, Notification.created_at.type)
        )

    if task_type_id is not None:
        query = query.filter(Task.task_type_id == task_type_id)

    if task_status_id is not None:
        query = query.filter(Task.task_status_id == task_status_id)

    if notification_type is not None:
        query = query.filter(Notification.type == notification_type)

    if read is not None:
        query = query.filter(Notification.read == read)

    if watching is not None:
        if watching:
            query = query.filter(Subscription.id != None)
        else:
            query = query.filter(Subscription.id == None)
    return query


def _serialize_notification(
    row, is_current_user_artist, project_roles, context
):
    """
    Build the notification dict of one row of the list query. Add the
    entity or playlist of the notification, and the text of the comment or
    reply that caused it. Read them from the context that
    _load_notification_context built. For an artist, make a client comment
    blank. If the notification has a project, read the two roles on it.
    """
    (
        notification,
        project_id,
        project_name,
        task_type_id,
        comment_id,
        task_status_id,
        comment_text,
        comment_replies,
        task_entity_id,
        subscription_id,
        role,
    ) = row

    full_entity_name, episode_id, entity_preview_file_id = "", None, None
    playlist_id = notification.playlist_id
    playlist_name = ""
    playlist_for_entity = ""
    playlist_is_for_all = False
    if notification.playlist_id is None:
        full_entity_name, episode_id, entity_preview_file_id = context[
            "entity_names"
        ].get(str(task_entity_id), ("", None, None))
    else:
        playlist, project_name = context["playlists"][
            str(notification.playlist_id)
        ]
        episode_id = playlist.episode_id
        project_id = playlist.project_id
        playlist_name = playlist.name
        playlist_for_entity = playlist.for_entity
        playlist_is_for_all = playlist.is_for_all

    preview_file_id = None
    mentions = []
    department_mentions = []
    reply_mentions = []
    reply_department_mentions = []
    comment = context["comments"].get(str(comment_id))
    if comment is not None:
        if len(comment.previews) > 0:
            preview_file_id = comment.previews[0].id
        mentions = comment.mentions or []
        department_mentions = comment.department_mentions or []

    reply_text = ""
    if notification.type in ["reply", "reply-mention"]:
        reply = next(
            (
                reply
                for reply in comment_replies
                if reply["id"] == str(notification.reply_id)
            ),
            None,
        )
        if reply is not None:
            reply_text = reply["text"]
            reply_mentions = reply.get("mentions", []) or []
            reply_department_mentions = (
                reply.get("department_mentions", []) or []
            )
        else:
            reply_mentions = []
            reply_department_mentions = []

    if project_id is not None:
        role = permissions_service.get_project_role(
            str(notification.author_id), str(project_id)
        )
        reader_role = project_roles.get(str(project_id))
        if reader_role is not None:
            is_current_user_artist = reader_role == "user"
    if role == "client" and is_current_user_artist:
        comment_text = ""
        reply_text = ""
    # The author of the notification is the author of the reply. If there
    # is no reply, it is the author of the comment.
    if (
        comment is not None
        and project_id is not None
        and not permissions_service.can_read_reply(
            str(notification.person_id),
            {
                "person_id": str(comment.person_id),
                "for_client": comment.for_client,
                "is_draft": comment.is_draft,
            },
            notification.author_id,
            str(project_id),
        )
    ):
        comment_text = ""
        reply_text = ""

    return fields.serialize_dict(
        {
            "id": notification.id,
            "type": "Notification",
            "notification_type": notification.type,
            "author_id": notification.author_id,
            "comment_id": notification.comment_id,
            "task_id": notification.task_id,
            "task_type_id": task_type_id,
            "task_status_id": task_status_id,
            "mentions": mentions,
            "department_mentions": department_mentions,
            "reply_mentions": reply_mentions,
            "reply_department_mentions": reply_department_mentions,
            "preview_file_id": preview_file_id,
            "project_id": project_id,
            "project_name": project_name,
            "comment_text": comment_text,
            "reply_text": reply_text,
            # Keep the exact value. The clients send it again as "before" for
            # the next page. If you cut it to the second, the next page skips
            # the rest of that second.
            "created_at": fields.serialize_value(
                notification.created_at, milliseconds=True
            ),
            "read": notification.read,
            "change": notification.change,
            "full_entity_name": full_entity_name,
            "episode_id": episode_id,
            "entity_preview_file_id": entity_preview_file_id,
            "subscription_id": subscription_id,
            "playlist_id": playlist_id,
            "playlist_name": playlist_name,
            "playlist_for_entity": playlist_for_entity,
            "playlist_is_for_all": playlist_is_for_all,
        }
    )


def mark_notifications_as_read():
    """
    Mark all the unread notifications of current_user as read and emit
    notification:all-read. Use it to mark a list of notifications as read
    after a user got them.
    """
    current_user = persons_service.get_current_user()
    update_stmt = (
        update(Notification)
        .where(Notification.person_id == current_user["id"])
        .where(Notification.read == False)
        .values(read=True)
    )

    db.session.execute(update_stmt)
    db.session.commit()
    events.emit("notification:all-read", {"person_id": current_user["id"]})
    return True
