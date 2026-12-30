import uuid

from sqlalchemy import column, delete, inspect, or_, select, table
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlalchemy_utils import UUIDType

from zou.app import config, db
from zou.app.exceptions import (
    CommentNotFoundException,
    EntityNotFoundException,
    ModelWithRelationsDeletionException,
    PersonInProtectedAccounts,
    ProjectNotFoundException,
)
from zou.app.models.budget import Budget
from zou.app.models.budget_entry import BudgetEntry
from zou.app.models.build_job import BuildJob
from zou.app.models.chat import ChatParticipant
from zou.app.models.chat_message import ChatMessage
from zou.app.models.comment import Comment, mentions_table
from zou.app.models.day_off import DayOff
from zou.app.models.desktop_login_log import DesktopLoginLog
from zou.app.models.entity import (
    Entity,
    EntityConceptLink,
    EntityLink,
    EntityVersion,
)
from zou.app.models.event import ApiEvent
from zou.app.models.login_log import LoginLog
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.milestone import Milestone
from zou.app.models.news import News
from zou.app.models.notification import Notification
from zou.app.models.output_file import OutputFile
from zou.app.models.person import Person
from zou.app.models.playlist import Playlist
from zou.app.models.playlist_share_link import PlaylistShareLink
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.models.schedule_item import ScheduleItem
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.working_file import WorkingFile
from zou.app.services import (
    assets_service,
    base_service,
    breakdown_service,
    chats_service,
    concepts_service,
    deletion_service,
    edits_service,
    entities_service,
    entity_types_service,
    index_service,
    persons_service,
    playlist_builds_service,
    playlists_service,
    search_filters_service,
    shots_service,
    time_spents_service,
)
from zou.app.utils import events


def remove_playlist_dependents(playlist_dict):
    """
    Delete the dependents of the given playlist:
    - its notifications
    - its build jobs, with their movie files
    - its share links.
    The service and the CRUD route both use this one cascade. Thus both
    remove a dependent that you add here.
    """
    playlist_id = playlist_dict["id"]
    notifications = Notification.query.filter_by(playlist_id=playlist_id).all()
    for notification in notifications:
        notification.delete()
    jobs = BuildJob.query.filter_by(playlist_id=playlist_id).all()
    for job in jobs:
        playlist_builds_service.remove_build_job_impl(
            playlist_dict, job.serialize()
        )
    share_links = PlaylistShareLink.query.filter_by(
        playlist_id=playlist_id
    ).all()
    for share_link in share_links:
        share_link.delete()


def remove_playlist(playlist_id):
    """
    Remove the given playlist from the database, with its notifications,
    build jobs and share links. Then emit a playlist:delete event.
    """
    playlist = playlists_service.get_playlist_raw(playlist_id)
    playlist_dict = playlist.serialize()
    remove_playlist_dependents(playlist_dict)
    playlist.delete()
    events.emit(
        "playlist:delete",
        {"playlist_id": playlist_dict["id"]},
        project_id=playlist_dict["project_id"],
    )
    return playlist_dict


def remove_entities(project_id, entity_ids, force=False):
    """
    Delete a list of entities of a project. Send each entity to the correct
    removal function for its type: asset, shot, edit or concept.
    - Without force, cancel the entities with tasks on the first deletion.
      If they are already canceled, remove them for real. Always remove
      the concepts.
    - With force, remove each entity for real with its tasks.
    Skip the entities that do not exist, that are not in the project or
    that are not one of these types. Return the IDs of the removed
    entities.
    """

    shot_type_id = entity_types_service.get_shot_type()["id"]
    edit_type_id = entity_types_service.get_edit_type()["id"]
    concept_type_id = entity_types_service.get_concept_type()["id"]

    to_remove = []
    for entity_id in entity_ids:
        try:
            entity = entities_service.get_entity(entity_id)
        except EntityNotFoundException:
            # The entity does not exist (for example, another user deleted
            # it). The deletion is idempotent: skip it, as remove_tasks
            # ignores unknown IDs.
            continue
        if entity["project_id"] != project_id:
            continue
        entity_type_id = entity["entity_type_id"]
        entity_force = force or entity["canceled"]
        if entity_type_id == shot_type_id:
            remove = remove_shot
        elif entity_type_id == edit_type_id:
            remove = remove_edit
        elif entity_type_id == concept_type_id:
            remove = remove_concept
            entity_force = True
        elif entity_types_service.is_asset_dict(entity):
            remove = remove_asset
        else:
            continue
        to_remove.append((entity_id, remove, entity_force))

    for entity_id, remove, entity_force in to_remove:
        remove(entity_id, force=entity_force)
    return [entity_id for entity_id, _, _ in to_remove]


def _remove_entity_dependents(entity_id):
    """
    Remove the rows that point to the given entity and that go with it:
    tasks, versions, subscriptions, links, output files and asset instances.
    All the entity removals use it, so that none of them forgets a table.
    """
    deletion_service.remove_tasks_for_entity(entity_id)
    EntityVersion.delete_all_by(entity_id=entity_id)
    Subscription.delete_all_by(entity_id=entity_id)
    EntityLink.delete_all_by(entity_in_id=entity_id)
    EntityLink.delete_all_by(entity_out_id=entity_id)
    EntityConceptLink.delete_all_by(entity_in_id=entity_id)
    EntityConceptLink.delete_all_by(entity_out_id=entity_id)
    deletion_service.remove_output_files_for_entity(entity_id)
    deletion_service.remove_asset_instances([entity_id])


def remove_episode(episode_id, force=False):
    """
    Remove an episode. With force, first remove all related sequences,
    shots, assets, tasks and links. If data is still linked to the episode,
    raise ModelWithRelationsDeletionException.
    """

    episode = shots_service.get_episode_raw(episode_id)
    if force:
        # Edits are also children of an episode.
        for sequence in Entity.get_all_by(
            parent_id=episode_id,
            entity_type_id=entity_types_service.get_sequence_type()["id"],
        ):
            remove_sequence(sequence.id, force=True)
        for edit in Entity.get_all_by(
            parent_id=episode_id,
            entity_type_id=entity_types_service.get_edit_type()["id"],
        ):
            remove_edit(edit.id, force=True)
        for asset in Entity.get_all_by(source_id=episode_id):
            remove_asset(asset.id, force=True)
        _remove_entity_dependents(episode_id)
        for playlist in Playlist.get_all_by(episode_id=episode_id):
            remove_playlist(playlist.id)
        ScheduleItem.delete_all_by(object_id=episode_id)
    try:
        if force:
            deletion_service.delete_despite_plugins(episode)
        else:
            episode.delete()
        events.emit(
            "episode:delete",
            {"episode_id": episode_id},
            project_id=str(episode.project_id),
        )
    except IntegrityError:
        raise ModelWithRelationsDeletionException(
            "Some data are still linked to this episode."
        )
    shots_service.clear_episode_cache(episode_id)
    return episode.serialize(obj_type="Episode")


def remove_project(project_id):
    """
    Remove a project and all the data that it owns:
    - rows of the plugins
    - previews
    - tasks
    - budgets
    - entity links
    - playlists
    - events
    - output files
    - entities
    - metadata
    - milestones
    - schedule
    - search filters
    - news
    - the preview account of the project.
    """

    # First, because each step below commits: if a plugin table refuses the
    # removal, the project must still be complete.
    _remove_plugin_rows(project_id)

    # Load the previews one at a time: their annotations can have a size of
    # many megabytes.
    preview_file_ids = (
        PreviewFile.query.join(Task)
        .filter(Task.project_id == project_id)
        .with_entities(PreviewFile.id)
        .all()
    )
    for (preview_file_id,) in preview_file_ids:
        preview_file = PreviewFile.get(preview_file_id)
        if preview_file is not None:
            deletion_service.remove_preview_file(
                preview_file, force=True, restore_main=False
            )

    for task_id in deletion_service.get_task_ids(project_id=project_id):
        deletion_service.remove_task(task_id, force=True, restore_main=False)

    budgets = Budget.get_all_by(project_id=project_id)
    for budget in budgets:
        BudgetEntry.delete_all_by(budget_id=budget.id)
        budget.delete()

    entity_ids = select(Entity.id).where(Entity.project_id == project_id)
    # The shots of other projects that cast a shared asset of this one.
    casting_shots = _get_shots_casting(entity_ids, project_id)
    EntityLink.query.filter(
        or_(
            EntityLink.entity_in_id.in_(entity_ids),
            EntityLink.entity_out_id.in_(entity_ids),
        )
    ).delete()
    Subscription.query.filter(Subscription.entity_id.in_(entity_ids)).delete()
    EntityConceptLink.query.filter(
        EntityConceptLink.entity_in_id == Entity.id,
        Entity.project_id == project_id,
    ).delete()
    EntityConceptLink.query.filter(
        EntityConceptLink.entity_out_id == Entity.id,
        Entity.project_id == project_id,
    ).delete()
    EntityVersion.query.filter(
        EntityVersion.entity_id == Entity.id, Entity.project_id == project_id
    ).delete()
    playlists = Playlist.query.filter_by(project_id=project_id)
    for playlist in playlists:
        remove_playlist(playlist.id)

    ApiEvent.delete_all_by(project_id=project_id)
    deletion_service.remove_output_files_for_project(project_id)
    deletion_service.remove_asset_instances(entity_ids)
    try:
        deletion_service.delete_rows_despite_plugins(
            "entity",
            entity_ids,
            lambda: Entity.delete_all_by_no_commit(project_id=project_id),
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    for shot in casting_shots:
        breakdown_service.refresh_shot_casting_stats(shot)

    descriptors = MetadataDescriptor.query.filter_by(project_id=project_id)
    for descriptor in descriptors:
        descriptor.departments = []
        descriptor.save()
    MetadataDescriptor.delete_all_by(project_id=project_id)
    Milestone.delete_all_by(project_id=project_id)
    ScheduleItem.delete_all_by(project_id=project_id)
    deletion_service.remove_production_schedule_versions_for_project(
        project_id
    )
    search_filters_service.remove_search_filters(project_id=project_id)
    News.query.filter(
        News.task_id == Task.id, Task.project_id == project_id
    ).delete()
    project = base_service.get_instance(
        Project, project_id, ProjectNotFoundException
    )
    remove_preview_account(project_id)
    project.delete()
    events.emit("project:delete", {"project_id": project.id})
    return project_id


def _remove_plugin_rows(project_id):
    """
    Remove the rows of the plugin tables that reference the given project,
    with the plugin rows that need them. Zou does not know these tables, but
    their foreign keys block the removal of the project. Read them from the
    database: the models of a plugin that failed to load are absent, but its
    tables are still there.
    """
    inspector = inspect(db.session.connection())
    # The tables that reference other tables come first.
    for name, _ in reversed(inspector.get_sorted_table_and_fkc_names()):
        if name is None or not name.startswith("plugin_"):
            continue
        for foreign_key in inspector.get_foreign_keys(name):
            if foreign_key["referred_table"] == "project":
                project_column = column(
                    foreign_key["constrained_columns"][0],
                    UUIDType(binary=False),
                )
                plugin_table = table(name, column("id"), project_column)
                is_concerned = project_column == project_id
                deletion_service.delete_rows_despite_plugins(
                    name,
                    select(plugin_table.c.id).where(is_concerned),
                    lambda: db.session.execute(
                        delete(plugin_table).where(is_concerned)
                    ),
                )
    db.session.commit()


def remove_empty_project(project_id):
    """
    Remove a project that has no task and no entity, with its preview
    account. If other data is still linked to the project, remove nothing
    and raise ModelWithRelationsDeletionException.
    """
    project = base_service.get_instance(
        Project, project_id, ProjectNotFoundException
    )
    preview_account = Person.get_by(preview_project_id=project_id)
    if preview_account is not None:
        # The removal of a person commits. Unlink the account first, so that
        # a refused project removal also keeps the account.
        preview_account.preview_project_id = None
        db.session.flush()
    try:
        project.delete()
    except IntegrityError:
        raise ModelWithRelationsDeletionException(
            "Some data are still linked to this project, use the force "
            "parameter to delete them with the project."
        )
    if preview_account is not None:
        remove_person(str(preview_account.id), force=True)
        persons_service.clear_person_cache()
    events.emit("project:delete", {"project_id": project_id})


def _get_shots_casting(asset_ids, project_id):
    """
    Return the shots out of the given project that cast one of the given
    assets.
    """
    return [
        {"id": str(shot.id), "project_id": str(shot.project_id)}
        for shot in Entity.query.join(
            EntityLink, EntityLink.entity_in_id == Entity.id
        )
        .filter(EntityLink.entity_out_id.in_(asset_ids))
        .filter(Entity.project_id != project_id)
        .filter(
            Entity.entity_type_id == entity_types_service.get_shot_type()["id"]
        )
        .distinct()
    ]


def remove_preview_account(project_id):
    """
    Remove the preview account of the given project, if it exists.
    """
    preview_account = Person.get_by(preview_project_id=project_id)
    if preview_account is not None:
        remove_person(str(preview_account.id), force=True)
        # Else, the cached person can authenticate until its TTL ends.
        persons_service.clear_person_cache()


def remove_person(person_id, force=True):
    """
    Remove a person. With force, first delete or detach all the data that
    the person owns:
    - comments
    - notifications
    - logs
    - subscriptions
    - time spents
    - team memberships
    - task assignations
    - files
    - rows of the plugins.
    If the account is protected, raise PersonInProtectedAccounts. If data
    is still linked to the person, raise
    ModelWithRelationsDeletionException.
    """
    person = Person.get(person_id)
    if person.email in config.PROTECTED_ACCOUNTS:
        raise PersonInProtectedAccounts(
            "Can't delete this person it's a protected account."
        )
    if force:
        # Each removal commits, and this expires the loaded comments. If
        # another removal deleted a comment, a read of its id raises.
        comment_ids = [
            comment.id for comment in Comment.get_all_by(person_id=person_id)
        ]
        for comment_id in comment_ids:
            try:
                deletion_service.remove_comment(comment_id)
            except CommentNotFoundException:
                pass
        comments = Comment.query.filter(
            Comment.acknowledgements.contains(person)
        )
        for comment in comments:
            comment.acknowledgements = [
                member
                for member in comment.acknowledgements
                if str(member.id) != person_id
            ]
            comment.save()
        ApiEvent.delete_all_by(user_id=person_id)
        Notification.delete_all_by(person_id=person_id)
        Notification.delete_all_by(author_id=person_id)
        search_filters_service.remove_search_filters(person_id=person_id)
        DesktopLoginLog.delete_all_by(person_id=person_id)
        LoginLog.delete_all_by(person_id=person_id)
        Subscription.delete_all_by(person_id=person_id)
        time_spents_service.remove_time_spents(person_id=person_id)
        for project in Project.query.options(
            selectinload(Project.team)
        ).filter(Project.team.contains(person)):
            project.team = [
                member
                for member in project.team
                if str(member.id) != person_id
            ]
            project.save()
        for task in Task.query.options(selectinload(Task.assignees)).filter(
            Task.assignees.contains(person)
        ):
            task.assignees = [
                assignee
                for assignee in task.assignees
                if str(assignee.id) != person_id
            ]
            task.save()
        for task in Task.get_all_by(assigner_id=person_id):
            task.update({"assigner_id": None})
        _detach_person(person_id)
        for output_file in OutputFile.get_all_by(person_id=person_id):
            output_file.update({"person_id": None})
        for working_file in WorkingFile.get_all_by(person_id=person_id):
            working_file.update({"person_id": None})
        for preview_file in PreviewFile.get_all_by(person_id=person_id):
            preview_file.update({"person_id": None})
    try:
        if force:
            deletion_service.delete_despite_plugins(person)
        else:
            person.delete()
        events.emit("person:delete", {"person_id": person.id})
    except IntegrityError:
        raise ModelWithRelationsDeletionException(
            "Some data are still linked to given person."
        )

    return person.serialize_safe()


def _detach_person(person_id):
    """
    Remove the rows that have no meaning without the person (news, chat
    messages, days off, mentions, share links), and clear the references to
    the person in the rows that stay.
    """
    for message in ChatMessage.get_all_by(person_id=person_id):
        chats_service.delete_chat_message(str(message.id))
    ChatParticipant.query.filter_by(person_id=person_id).delete()
    db.session.execute(
        mentions_table.delete().where(mentions_table.c.person == person_id)
    )
    News.delete_all_by(author_id=person_id)
    DayOff.delete_all_by(person_id=person_id)
    PlaylistShareLink.delete_all_by(created_by=person_id)
    for model, field in [
        (BudgetEntry, "person_id"),
        (Comment, "editor_id"),
        (Entity, "created_by"),
        (EntityVersion, "person_id"),
        (Playlist, "created_by"),
    ]:
        model.query.filter_by(**{field: person_id}).update({field: None})
    db.session.commit()


def remove_asset(asset_id, force=False):
    """
    Remove the given asset. If the asset has tasks and force is not set,
    only mark the asset as canceled. With force, delete the asset and all
    the data linked to it.
    """
    asset = assets_service.get_asset_raw(asset_id)
    is_tasks_related = Task.query.filter_by(entity_id=asset_id).count() > 0

    if is_tasks_related and not force:
        asset.update({"canceled": True})
        assets_service.clear_asset_cache(str(asset_id))
        events.emit(
            "asset:update",
            {"asset_id": asset_id},
            project_id=str(asset.project_id),
        )
        breakdown_service.refresh_casting_stats(
            asset.serialize(obj_type="Asset")
        )
    else:
        # Before the deletion of the EntityLinks, get the IDs of the
        # related shots. We refresh their casting stats after the deletion.
        cast_in = breakdown_service.get_cast_in(asset_id)
        affected_shot_ids = {
            entity["shot_id"] for entity in cast_in if "shot_id" in entity
        }
        # An episode or a parent asset also counts the assets cast in it.
        affected_parent_ids = {
            link.entity_in_id
            for link in EntityLink.get_all_by(entity_out_id=asset_id)
        } - {uuid.UUID(shot_id) for shot_id in affected_shot_ids}

        _remove_entity_dependents(asset_id)
        index_service.remove_asset_index(str(asset_id))
        events.emit(
            "asset:delete",
            {"asset_id": asset_id},
            project_id=str(asset.project_id),
        )
        for child in Entity.get_all_by(parent_id=asset_id):
            child.update({"parent_id": None})
        deletion_service.delete_despite_plugins(asset, force)
        assets_service.clear_asset_cache(str(asset_id))

        for shot_id in affected_shot_ids:
            shot = shots_service.get_shot(shot_id)
            breakdown_service.refresh_shot_casting_stats(shot)
        for parent_id in affected_parent_ids:
            breakdown_service.refresh_casting_count(parent_id)
    deleted_asset = asset.serialize(obj_type="Asset")
    return deleted_asset


def remove_shot(shot_id, force=False):
    """
    Remove the given shot from the database. If the shot has tasks, mark
    it as canceled. Use force to delete it.
    """
    shot = shots_service.get_shot_raw(shot_id)
    is_tasks_related = Task.query.filter_by(entity_id=shot_id).count() > 0

    if is_tasks_related and not force:
        shot.update({"canceled": True})
        shots_service.clear_shot_cache(shot_id)
        events.emit(
            "shot:update",
            {"shot_id": shot_id},
            project_id=str(shot.project_id),
        )
    else:
        _remove_entity_dependents(shot_id)
        deletion_service.delete_despite_plugins(shot, force)
        events.emit(
            "shot:delete",
            {"shot_id": shot_id},
            project_id=str(shot.project_id),
        )
        index_service.remove_shot_index(shot_id)
        shots_service.clear_shot_cache(shot_id)

    deleted_shot = shot.serialize(obj_type="Shot")
    return deleted_shot


def remove_scene(scene_id, force=False):
    """
    Remove the given scene from the database and emit scene:delete. If the
    deletion fails because data is still linked to the scene, mark the
    scene as canceled and emit scene:update. With force, first remove the
    data linked to the scene.
    """
    scene = shots_service.get_scene_raw(scene_id)
    if force:
        _remove_entity_dependents(scene_id)
    try:
        if force:
            deletion_service.delete_despite_plugins(scene)
        else:
            scene.delete()
        event_name = "scene:delete"
    except IntegrityError:
        scene.update({"canceled": True})
        event_name = "scene:update"
    deleted_scene = scene.serialize(obj_type="Scene")
    events.emit(
        event_name,
        {"scene_id": scene_id},
        project_id=str(scene.project_id),
    )
    return deleted_scene


def remove_sequence(sequence_id, force=False):
    """
    Remove a sequence. With force, first remove all related shots, scenes,
    tasks and links. If data is still linked to the sequence, raise
    ModelWithRelationsDeletionException.
    """
    sequence = shots_service.get_sequence_raw(sequence_id)
    if force:
        # Scenes are also children of a sequence. remove_shot raises on a
        # scene, after it removed a part of the sequence.
        for shot in Entity.get_all_by(
            parent_id=sequence_id,
            entity_type_id=entity_types_service.get_shot_type()["id"],
        ):
            remove_shot(shot.id, force=True)
        for scene in Entity.get_all_by(
            parent_id=sequence_id,
            entity_type_id=entity_types_service.get_scene_type()["id"],
        ):
            remove_scene(scene.id, force=True)
        ScheduleItem.delete_all_by(object_id=sequence_id)
        _remove_entity_dependents(sequence_id)
    try:
        if force:
            deletion_service.delete_despite_plugins(sequence)
        else:
            sequence.delete()
        events.emit(
            "sequence:delete",
            {"sequence_id": sequence_id},
            project_id=str(sequence.project_id),
        )
    except IntegrityError:
        raise ModelWithRelationsDeletionException(
            "Some data are still linked to this sequence."
        )
    shots_service.clear_sequence_cache(sequence_id)
    return sequence.serialize(obj_type="Sequence")


def remove_edit(edit_id, force=False):
    """
    Remove the given edit from the database. If the edit has tasks, mark
    it as canceled. Use force to delete it.
    """
    edit = edits_service.get_edit_raw(edit_id)
    is_tasks_related = Task.query.filter_by(entity_id=edit_id).count() > 0

    if is_tasks_related and not force:
        edit.update({"canceled": True})
        edits_service.clear_edit_cache(edit_id)
        events.emit(
            "edit:update",
            {"edit_id": edit_id},
            project_id=str(edit.project_id),
        )
    else:
        ScheduleItem.delete_all_by(object_id=edit_id)
        _remove_entity_dependents(edit_id)
        deletion_service.delete_despite_plugins(edit, force)
        edits_service.clear_edit_cache(edit_id)
        events.emit(
            "edit:delete",
            {"edit_id": edit_id},
            project_id=str(edit.project_id),
        )

    return edit.serialize(obj_type="Edit")


def remove_concept(concept_id, force=False):
    """
    Remove the given concept from the database. If the concept has tasks,
    mark it as canceled. Use force to delete it.
    """
    concept = concepts_service.get_concept_raw(concept_id)
    is_tasks_related = Task.query.filter_by(entity_id=concept_id).count() > 0

    if is_tasks_related and not force:
        concept.update({"canceled": True})
        concepts_service.clear_concept_cache(concept_id)
        events.emit(
            "concept:update",
            {"concept_id": concept_id},
            project_id=str(concept.project_id),
        )
    else:
        _remove_entity_dependents(concept_id)
        deletion_service.delete_despite_plugins(concept, force)
        events.emit(
            "concept:delete",
            {"concept_id": concept_id},
            project_id=str(concept.project_id),
        )
        concepts_service.clear_concept_cache(concept_id)

    return concept.serialize(obj_type="Concept")
