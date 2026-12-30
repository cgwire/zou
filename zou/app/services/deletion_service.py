"""
Cascade removals: the items that go with a task, a preview, an entity, an
episode or a whole project.

This service is at the top of the service layers. It is above the entity
services (assets, shots, edits, concepts), which call remove_task for
their force branch. This module imports those services inside the
functions that need them, not at module level. Those services import
this module, so a module-level import here makes an import cycle.
"""

import datetime
import logging

from sqlalchemy import (
    column,
    delete,
    null,
    or_,
    select,
    table,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from sqlalchemy_utils import UUIDType

from zou.app import db
from zou.app.exceptions import (
    CommentNotFoundException,
    ModelWithRelationsDeletionException,
    PreviewFileNotFoundException,
)
from zou.app.models.asset_instance import AssetInstance
from zou.app.models.comment import Comment
from zou.app.models.entity import AssetInstanceLink, Entity
from zou.app.models.event import ApiEvent
from zou.app.models.login_log import LoginLog
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.output_file import OutputFile
from zou.app.models.preview_background_file import PreviewBackgroundFile
from zou.app.models.preview_file import PreviewFile
from zou.app.models.production_schedule_version import (
    ProductionScheduleVersion,
    ProductionScheduleVersionTaskLink,
)
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.time_spent import TimeSpent
from zou.app.models.working_file import WorkingFile
from zou.app.services import (
    attachment_files_service,
    entities_service,
    files_service,
    news_service,
    projects_service,
    tasks_service,
)
from zou.app.stores import file_store
from zou.app.utils import date_helpers, events, fields

logger = logging.getLogger(__name__)

# The previews that have a thumbnail. The service stores pictures as png
# and movies as mp4. The other files keep their own extension.
THUMBNAIL_EXTENSIONS = ("png", "mp4")

TASK_WITH_RELATIONS_MESSAGE = (
    "The task has comments, files, or other related data. "
    "Pass force=true to delete them with the task."
)

# The foreign keys of the plugin tables to the ID of a table. The last column
# tells if the plugin row goes with its target: its column is not nullable, or
# its key has ON DELETE CASCADE. The database applies SET DEFAULT.
PLUGIN_FOREIGN_KEYS = text("""
    SELECT source.relname, source_column.attname,
        source_column.attnotnull OR pg_constraint.confdeltype = 'c'
    FROM pg_constraint
    JOIN pg_class source ON source.oid = pg_constraint.conrelid
    JOIN pg_class target ON target.oid = pg_constraint.confrelid
    JOIN pg_attribute source_column ON source_column.attrelid = source.oid
        AND source_column.attnum = pg_constraint.conkey[1]
    JOIN pg_attribute target_column ON target_column.attrelid = target.oid
        AND target_column.attnum = pg_constraint.confkey[1]
    WHERE pg_constraint.contype = 'f'
        AND pg_constraint.confdeltype <> 'd'
        AND starts_with(source.relname, 'plugin_')
        AND pg_table_is_visible(source.oid)
        AND target.relname = :table_name
        AND target_column.attname = 'id'
""")


def _remove_older_than(model, date_column, days_old):
    """
    Delete all the rows of the given model that are older than *days_old*.
    """
    limit_date = date_helpers.get_utc_now_datetime() - datetime.timedelta(
        days=days_old
    )
    model.query.filter(date_column < limit_date).delete()
    model.commit()


def delete_despite_plugins(instance, force=True):
    """
    Delete the row of the given person, task or entity, then commit. If plugin
    rows block this deletion, clear their references and try again (see
    delete_rows_despite_plugins).
    """
    try:
        delete_rows_despite_plugins(
            instance.__tablename__,
            [instance.id],
            instance.delete_no_commit,
            force,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def delete_rows_despite_plugins(table_name, row_ids, delete_rows, force=True):
    """
    Call delete_rows to delete the given rows (a list or a subquery of IDs).
    If the database refuses, clear the references of the plugin tables to
    these rows, then call it again.

    The database decides first: if it accepts the deletion, only the delete
    rules of the plugins apply.

    This function does not commit. If the second call fails too, the rollback
    restores the plugin rows.
    """
    try:
        with db.session.begin_nested():
            delete_rows()
    except IntegrityError:
        clear_plugin_references(table_name, row_ids, force)
        # The first call can load plugin rows through a relationship. The
        # second one must read them again: some of them are gone.
        db.session.expire_all()
        delete_rows()


def clear_plugin_references(table_name, row_ids, force=True, parent_names=()):
    """
    Clear the references of the plugin tables to the given rows. A plugin row
    that cannot stay without its reference goes too, with the plugin rows
    that need it. Without force, leave it to its foreign key.

    Zou does not know these tables. Read their keys from the database: the
    models of a plugin that failed to load are absent, but its tables are
    still there.
    """
    foreign_keys = db.session.execute(
        PLUGIN_FOREIGN_KEYS, {"table_name": table_name}
    ).all()
    for plugin_table_name, column_name, is_row_removed in foreign_keys:
        reference = column(column_name, UUIDType(binary=False))
        plugin_table = table(plugin_table_name, column("id"), reference)
        is_concerned = reference.in_(row_ids)
        if plugin_table_name == table_name:
            # The given rows go together: their own references can stay.
            is_concerned &= plugin_table.c.id.not_in(row_ids)
        if not is_row_removed:
            db.session.execute(
                update(plugin_table)
                .where(is_concerned)
                .values({column_name: null()})
            )
        elif force:
            # Do not follow a table two times: its rows can form a loop. The
            # database refuses the deletion if a deeper row still blocks it.
            if plugin_table_name not in parent_names:
                clear_plugin_references(
                    plugin_table_name,
                    select(plugin_table.c.id).where(is_concerned),
                    parent_names=[*parent_names, plugin_table_name],
                )
            db.session.execute(delete(plugin_table).where(is_concerned))


def get_task_ids(*criterions, **kw):
    """
    Return the IDs of the tasks that match the given filters, as strings.
    The removal loops use these IDs, not ORM instances. Each removal does a
    commit, which expires the remaining instances. If another request
    deleted one of them, a read of its ID raises ObjectDeletedError.
    remove_task skips a task that does not exist any more.
    """
    return [
        str(row[0])
        for row in Task.query.with_entities(Task.id)
        .filter(*criterions)
        .filter_by(**kw)
        .all()
    ]


def remove_comment(comment_id):
    """
    Remove a comment and all the related data from the database:
    notifications, news, preview files and attachment files. Then emit a
    comment:delete event.
    """
    comment = Comment.get(comment_id)
    if comment is None:
        raise CommentNotFoundException

    task = Task.get(comment.object_id)
    notifications = Notification.query.filter_by(comment_id=comment.id)
    for notification in notifications:
        notification.delete()

    news_service.delete_news(
        News.get_all_by(comment_id=comment.id),
        str(task.project_id) if task is not None else None,
    )

    if comment.preview_file_id is not None:
        preview_file = PreviewFile.get(comment.preview_file_id)
        comment.preview_file_id = None
        comment.save()
        remove_preview_file(preview_file)

    previews = [preview for preview in comment.previews]
    attachments = [attachment for attachment in comment.attachment_files]
    comment.delete()

    for preview in previews:
        remove_preview_file(preview)

    for attachment in attachments:
        attachment_files_service.remove_attachment_file(attachment)

    if task is not None:
        events.emit(
            "comment:delete",
            {"comment_id": comment.id, "task_id": str(task.id)},
            project_id=str(task.project_id),
        )
    else:
        # The task can be already deleted. Notify the listeners all the
        # same, so that they remove the comment from their state.
        events.emit("comment:delete", {"comment_id": comment.id})
    return comment.serialize()


def remove_task(task_id, force=False, restore_main=True):
    """
    Remove the given task. If the task has related comments and files, force
    the deletion. This deletes all of them. Without force, a task with
    comments raises ModelWithRelationsDeletionException, and the foreign
    keys refuse the other related rows.

    If an entity showed a preview of the task, the entity gets the newest
    main preview of its other tasks (see _restore_entity_main_preview). The
    entity removal and the project removal pass restore_main=False, because
    the entity also goes. _remove_task_batch also passes it, and restores
    the preview once at the end.

    If another request deletes the task during the removal, return None,
    as for a task that does not exist.
    """
    try:
        return _remove_task(task_id, force, restore_main)
    except (ObjectDeletedError, StaleDataError):
        # Each removal of a related row commits and expires the task. The
        # next read of the task, or its DELETE, then finds no row.
        db.session.rollback()
        return None


def _remove_task(task_id, force, restore_main):
    task = Task.get(task_id)
    if task is None:
        return None
    # A comment points to its task without a foreign key. Without this
    # check, a task with comments and no other related row goes, and its
    # comments stay.
    if not force and Comment.query.filter_by(object_id=task_id).first():
        raise ModelWithRelationsDeletionException(TASK_WITH_RELATIONS_MESSAGE)
    project_id = str(task.project_id)
    if force:
        working_files = WorkingFile.query.filter_by(task_id=task_id)
        for working_file in working_files:
            output_files = OutputFile.query.filter_by(
                source_file_id=working_file.id
            )
            for output_file in output_files:
                _remove_output_file(output_file)
            working_file.delete()
            remove_working_file_content(str(working_file.id))

        comments = Comment.query.filter_by(object_id=task_id)
        for comment in comments:
            Notification.delete_all_by(comment_id=comment.id)
            news_service.delete_news(
                News.get_all_by(comment_id=comment.id), project_id
            )
            for attachment in list(comment.attachment_files):
                attachment_files_service.remove_attachment_file(attachment)
            comment.delete()

        preview_files = PreviewFile.query.filter_by(task_id=task_id).all()
        entity = Entity.get(task.entity_id)
        is_entity_main = any(
            preview_file.id == entity.preview_file_id
            for preview_file in preview_files
        )
        # A restore after each removal announces previews that go next.
        # The service tells the entity once, after the last removal.
        for preview_file in preview_files:
            remove_preview_file(preview_file, restore_main=False)
        if restore_main and is_entity_main:
            _restore_entity_main_preview(entity)

        news_service.delete_news(News.get_all_by(task_id=task.id), project_id)

        # These rows go with the task, in one commit: an error must not leave
        # a task without its time spents.
        Subscription.delete_all_by_no_commit(task_id=task_id)
        TimeSpent.delete_all_by_no_commit(task_id=task_id)
        Notification.delete_all_by_no_commit(task_id=task_id)
        delete_despite_plugins(task)
    else:
        task.delete()
    tasks_service.clear_task_cache(task_id)
    task_serialized = task.serialize()
    events.emit(
        "task:delete",
        {
            "task_id": task_id,
            "entity_id": task_serialized["entity_id"],
            "task_type_id": task_serialized["task_type_id"],
        },
        project_id=task_serialized["project_id"],
    )
    return task_serialized


def _remove_output_file(output_file):
    """
    Remove the given output file and its stored content. Before this, clear
    the PreviewFile source_file_id references to it.
    """
    PreviewFile.query.filter_by(source_file_id=output_file.id).update(
        {"source_file_id": None}
    )
    output_file.delete()
    remove_output_file_content(str(output_file.id))


def remove_output_file_content(output_file_id):
    """
    Remove the cache and the stored content of a deleted output file.
    """
    files_service.clear_output_file_cache(output_file_id)
    files_service.remove_quietly(
        file_store.remove_file, "output", output_file_id
    )


def remove_working_file_content(working_file_id):
    """
    Remove the cache and the stored content of a deleted working file.
    """
    files_service.clear_working_file_cache(working_file_id)
    files_service.remove_quietly(
        file_store.remove_file, "working", working_file_id
    )


def remove_output_files_for_entity(entity_id):
    """
    Remove all the OutputFile rows that reference the given entity
    (entity_id, or temporal_entity_id for the output files of an asset
    instance). This prevents an FK violation when the entity is deleted.
    """
    output_files = OutputFile.query.filter(
        or_(
            OutputFile.entity_id == entity_id,
            OutputFile.temporal_entity_id == entity_id,
        )
    ).all()
    for output_file in output_files:
        _remove_output_file(output_file)
    return output_files


def remove_asset_instances(entity_ids):
    """
    Remove the asset instances of the given entities (a list or a subquery
    of IDs): the instances of an asset, and the instances in a scene, a shot
    or a target asset. The output files of these instances stay.
    """
    instance_ids = [
        row[0]
        for row in AssetInstance.query.with_entities(AssetInstance.id).filter(
            or_(
                AssetInstance.asset_id.in_(entity_ids),
                AssetInstance.scene_id.in_(entity_ids),
                AssetInstance.target_asset_id.in_(entity_ids),
                AssetInstance.entity_id.in_(entity_ids),
            )
        )
    ]
    OutputFile.query.filter(
        OutputFile.asset_instance_id.in_(instance_ids)
    ).update({"asset_instance_id": None}, synchronize_session=False)
    AssetInstanceLink.query.filter(
        or_(
            AssetInstanceLink.entity_id.in_(entity_ids),
            AssetInstanceLink.asset_instance_id.in_(instance_ids),
        )
    ).delete(synchronize_session=False)
    AssetInstance.delete_all_by(AssetInstance.id.in_(instance_ids))


def remove_output_files_for_project(project_id):
    """
    Remove all the OutputFile rows that reference an entity of the project.
    """
    output_files = (
        OutputFile.query.join(Entity, OutputFile.entity_id == Entity.id)
        .filter(Entity.project_id == project_id)
        .all()
    )
    for output_file in output_files:
        _remove_output_file(output_file)
    return output_files


def remove_preview_file_by_id(preview_file_id, force=False):
    """
    Remove all the files related to the preview file that has the given ID.
    Then remove the preview file entry from the database.
    """
    preview_file = PreviewFile.get(preview_file_id)
    if preview_file is None:
        raise PreviewFileNotFoundException
    return remove_preview_file(preview_file, force=force)


def remove_preview_file(preview_file, force=False, restore_main=True):
    """
    Remove all the files related to the given preview file. Then remove the
    preview file entry from the database.

    The task and the entity that showed it as their main preview get back
    the previous one (see _restore_task_main_preview and
    _restore_entity_main_preview). The bulk removals pass
    restore_main=False, because they remove all the previews of the task or
    of the project. A restore there can select a preview that goes next and
    announce it.
    """
    task = Task.get(preview_file.task_id)
    entity = Entity.get(task.entity_id)
    news = News.get_by(preview_file_id=preview_file.id)
    is_task_main = task.last_preview_file_id == preview_file.id
    is_entity_main = entity.preview_file_id == preview_file.id

    if is_entity_main:
        entity.update({"preview_file_id": None})

    if news is not None:
        news.update({"preview_file_id": None})
        news_service.clear_news_cache([news], task.project_id)
    # The news of a comment lists all the preview files of its revision,
    # also the preview files that it does not point to.
    for comment in preview_file.comments:
        news_service.clear_comment_news_cache(comment.id, task.project_id)

    preview_file_id = str(preview_file.id)
    extension = preview_file.extension

    preview_file.comments = []
    preview_file.save()
    preview_file.delete()
    # The download routes get all their authorization data from the
    # memoized serialization. If the serialization stays, it continues
    # to give the task that the permission check uses. Then the service
    # continues to serve the file.
    files_service.clear_preview_file_cache(preview_file_id)

    # Mark the physical files as deleted only after the DB row is
    # deleted. If the delete fails, the row must not point to missing
    # files. The service always marks them. REMOVE_FILES and force only
    # decide if the purge removes them.
    if extension == "png":
        clear_picture_files(preview_file_id, force=force)
    elif extension == "mp4":
        clear_movie_files(preview_file_id, force=force)
    else:
        clear_generic_files(preview_file_id, force=force)

    if restore_main:
        if is_task_main:
            _restore_task_main_preview(task)
        if is_entity_main:
            _restore_entity_main_preview(entity)
    elif is_entity_main:
        entities_service.clear_entity_cache(entity.id)

    return preview_file.serialize()


def _get_last_main_preview_file(*criterions):
    """
    Return the newest main preview (position 1) that matches the given
    criterions, or None. The search is only on the ready pictures and
    movies, because only these get a thumbnail and become current after an
    upload.
    """
    return (
        PreviewFile.query.join(Task, PreviewFile.task_id == Task.id)
        .filter(PreviewFile.position == 1)
        .filter(PreviewFile.status == "ready")
        .filter(PreviewFile.extension.in_(THUMBNAIL_EXTENSIONS))
        .filter(*criterions)
        .order_by(PreviewFile.created_at.desc())
        .first()
    )


def _restore_task_main_preview(task):
    """
    For a removed preview, undo what its upload did to the task (see
    tasks_service.update_preview_file_info). The task gets back its newest
    remaining main preview. The service tells the clients, so that they
    drop the removed preview.
    """
    last_preview_file = _get_last_main_preview_file(
        PreviewFile.task_id == task.id
    )
    last_preview_file_id = None
    if last_preview_file is not None:
        last_preview_file_id = last_preview_file.id
    task.update({"last_preview_file_id": last_preview_file_id})
    tasks_service.clear_task_cache(task.id)
    events.emit(
        "task:update",
        {"task_id": str(task.id)},
        project_id=str(task.project_id),
    )


def _restore_entity_main_preview(entity):
    """
    For a removed preview, undo what its upload did to the entity. If the
    project sets the preview automatically, the entity gets back the newest
    main preview of all its tasks. An upload on any of these tasks sets it.
    If the project sets it manually, or if no such preview remains, the
    entity has no preview. In all cases, the service tells the clients, so
    that they drop the removed thumbnail.
    """
    main_preview_file = None
    project = projects_service.get_project(str(entity.project_id))
    if project["is_set_preview_automated"]:
        main_preview_file = _get_last_main_preview_file(
            Task.entity_id == entity.id
        )
    if main_preview_file is not None:
        try:
            tasks_service.update_entity_preview(
                entity.id, str(main_preview_file.id)
            )
        except PreviewFileNotFoundException:
            # Another deletion removed the preview file before this call.
            main_preview_file = None
    if main_preview_file is None:
        tasks_service.unset_entity_main_preview(entity.id)


def remove_empty_preview_background_file(preview_background_file_id):
    """
    Remove the preview background file that has the given ID if it never got a
    file, and its cached copies. After a refused upload, a background that
    already has a valid file keeps it, and so does one that a production or a
    project template uses, without the files the upload stored.
    """
    preview_background_file = PreviewBackgroundFile.get(
        preview_background_file_id
    )
    if (
        preview_background_file is not None
        and not preview_background_file.extension
    ):
        try:
            remove_preview_background_file(preview_background_file, force=True)
        except IntegrityError:
            logger.info(
                "Preview background file %s kept: a production or a project "
                "template uses it.",
                preview_background_file_id,
            )
            # It has no file: what the failed upload stored is a leftover.
            clear_preview_background_files(
                preview_background_file_id, force=True
            )
        else:
            files_service.clear_preview_background_file_cache(
                preview_background_file_id
            )


def remove_preview_background_file(preview_background_file, force=False):
    """
    Remove the given preview background file entry from the database. Then
    remove all the files related to it.
    """
    # The row first: if its removal fails, its files must still be there.
    preview_background_file_dict = preview_background_file.serialize()
    preview_background_file.delete()
    clear_preview_background_files(
        preview_background_file_dict["id"], force=force
    )
    return preview_background_file_dict


def _remove_files_quietly(files, force=False):
    """
    Mark all the given (bucket, prefix, id) stored files as deleted in one
    operation. If this fails, log a warning and continue.
    """
    try:
        file_store.remove_files(files, force=force)
    except Exception:
        logger.warning(
            f"Stored files {files} could not be removed.", exc_info=1
        )


def clear_preview_background_files(preview_background_id, force=False):
    """
    Mark as deleted all the files related to the given preview background
    file.
    """
    _remove_files_quietly(
        [
            ("pictures", image_type, str(preview_background_id))
            for image_type in ["thumbnails", "preview-backgrounds"]
        ],
        force=force,
    )


def clear_picture_files(preview_file_id, force=False):
    """
    Mark as deleted all the files related to the given preview file. This
    function supposes that the original file was a picture.
    """
    _remove_files_quietly(
        [
            ("pictures", image_type, str(preview_file_id))
            for image_type in [
                "original",
                "thumbnails",
                "thumbnails-square",
                "previews",
            ]
        ],
        force=force,
    )


def clear_movie_files(preview_file_id, force=False):
    """
    Mark as deleted all the files related to the given preview file. This
    function supposes that the original file was a movie.
    """
    files = [
        ("movies", movie_type, str(preview_file_id))
        for movie_type in files_service.MOVIE_PREFIXES
    ]
    # The movie pipeline also stores the first frame as the "original"
    # picture, with the thumbnails made from it.
    files += [
        ("pictures", image_type, str(preview_file_id))
        for image_type in [
            "original",
            "thumbnails",
            "thumbnails-square",
            "previews",
            "tiles",
        ]
    ]
    _remove_files_quietly(files, force=force)


def clear_generic_files(preview_file_id, force=False):
    """
    Mark as deleted all the files related to the given preview file. This
    function supposes that the original file was a generic file.
    """
    _remove_files_quietly(
        [("files", "previews", str(preview_file_id))], force=force
    )


def _remove_task_batch(task_ids):
    """
    Fully remove the given tasks. If an entity showed a preview of one of
    them, the entity gets its main preview back once, after the last task.
    A restore after each task can select the preview of a task that goes
    next and announce it.
    """
    entity_ids = [
        str(row[0])
        for row in Entity.query.with_entities(Entity.id)
        .join(PreviewFile, Entity.preview_file_id == PreviewFile.id)
        .filter(PreviewFile.task_id.in_(task_ids))
        .all()
    ]
    for task_id in task_ids:
        remove_task(task_id, force=True, restore_main=False)
    for entity_id in entity_ids:
        _restore_entity_main_preview(Entity.get(entity_id))


def remove_tasks(project_id, task_ids):
    """
    Fully remove the given tasks and the related data for the given project.
    The project ID filter makes the permission management easier. Return the
    IDs of the removed tasks: the given IDs of tasks of another project are
    not in the result.
    """
    task_ids = [task_id for task_id in task_ids if fields.is_valid_id(task_id)]
    task_ids = get_task_ids(
        Task.project_id == project_id, Task.id.in_(task_ids)
    )
    _remove_task_batch(task_ids)
    for task_id in task_ids:
        tasks_service.clear_task_cache(task_id)
    return task_ids


def remove_tasks_for_entity(entity_id):
    """
    Fully remove all the tasks and the related data for the given entity.
    The caller deletes the entity next.
    """
    for task_id in get_task_ids(entity_id=entity_id):
        remove_task(task_id, force=True, restore_main=False)


def remove_tasks_for_project_and_task_type(project_id, task_type_id):
    """
    Fully remove all the tasks and the related data for the given project
    and task type.
    """
    task_ids = get_task_ids(project_id=project_id, task_type_id=task_type_id)
    _remove_task_batch(task_ids)
    for task_id in task_ids:
        tasks_service.clear_task_cache(task_id)
    return task_ids


def remove_production_schedule_versions_for_project(project_id):
    """
    Delete the production schedule versions of a project and their task
    links. This function does it explicitly for these reasons:

    - Until migration d7a3e5b1c9f2, the databases initialized from the
      squashed migration had no delete rule on the keys of these tables.
    - The table references itself through ``production_schedule_from``.
    """
    version_ids = [
        str(row[0])
        for row in ProductionScheduleVersion.query.with_entities(
            ProductionScheduleVersion.id
        )
        .filter_by(project_id=project_id)
        .all()
    ]
    if not version_ids:
        return

    # Remove the self-references, so that the rows can be deleted in any
    # order.
    ProductionScheduleVersion.query.filter(
        ProductionScheduleVersion.production_schedule_from.in_(version_ids)
    ).update({"production_schedule_from": None}, synchronize_session=False)
    ProductionScheduleVersionTaskLink.query.filter(
        ProductionScheduleVersionTaskLink.production_schedule_version_id.in_(
            version_ids
        )
    ).delete(synchronize_session=False)
    ProductionScheduleVersion.delete_all_by(project_id=project_id)


def remove_old_events(days_old=90):
    """
    Remove the events that are older than *days_old*.
    """
    _remove_older_than(ApiEvent, ApiEvent.created_at, days_old)


def remove_old_login_logs(days_old=90):
    """
    Remove the login logs that are older than *days_old*.
    """
    _remove_older_than(LoginLog, LoginLog.created_at, days_old)


def remove_old_notifications(days_old=90):
    """
    Remove the notifications that are older than *days_old*.
    """
    _remove_older_than(Notification, Notification.created_at, days_old)
