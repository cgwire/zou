"""
Functions for the command line operations (zou <command>): LDAP sync, instance
sync, dumps, preview renormalization and plugin management. The CLI in
zou/cli.py parses the arguments and calls these functions. The functions
contain the application logic and print their progress.
"""

import datetime
import os
import shutil
import tempfile

import click
import meteorjson as json
from ldap3.core.exceptions import (
    LDAPAttributeError,
    LDAPBindError,
    LDAPException,
    LDAPInvalidCredentialsResult,
    LDAPInvalidFilterError,
    LDAPReferralResult,
    LDAPSizeLimitExceededResult,
    LDAPSocketOpenError,
    LDAPSocketReceiveError,
    LDAPSSLConfigurationError,
    LDAPStartTLSError,
    LDAPTimeLimitExceededResult,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.expression import not_
from tabulate import tabulate

from zou.app import app, config
from zou.app.commands import (
    backup_service,
    sync_files_service,
    sync_service,
    sync_verify_service,
)
from zou.app.exceptions import (
    IsUserLimitReachedException,
    LdapAmbiguousGroupException,
    LdapConfigurationException,
    LdapGroupNotFoundException,
    LdapUnreadableGroupException,
    PersonNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.models.person import Person
from zou.app.models.plugin import Plugin
from zou.app.models.preview_file import PreviewFile
from zou.app.models.project import Project
from zou.app.models.task import Task
from zou.app.services import (
    breakdown_service,
    deletion_service,
    departments_service,
    entity_types_service,
    index_service,
    ldap_service,
    organisation_service,
    persons_service,
    preview_annotations_service,
    preview_file_states_service,
    preview_files_service,
    preview_maintenance_service,
    projects_service,
    task_types_service,
    tasks_service,
)
from zou.app.stores import auth_tokens_store, file_store
from zou.app.utils import (
    auth,
    cli_output as output,
    fs,
    thumbnail as thumbnail_utils,
)
from zou.app.utils.progress import NullProgress

# The departments (name, color) and the task types (department, name,
# color, priority, for_entity) that init-data creates for each studio
# domain. The "default" entry is the 3d pipeline.
DOMAIN_TASK_TYPES = {
    "2d": {
        "departments": [
            ("Concept", "#8D6E63"),
            ("Layout", "#7CB342"),
            ("Animation", "#009688"),
            ("Compositing", "#F06292"),
        ],
        "task_types": [
            ("Concept", "Concept", "#8D6E63", 1, "Asset"),
            ("Concept", "Storyboard", "#43A047", 1, "Shot"),
            ("Layout", "Layout", "#7CB342", 2, "Shot"),
            ("Animation", "Animation", "#009688", 3, "Shot"),
            ("Animation", "Clean-up", "#4DB6AC", 4, "Shot"),
            ("Compositing", "Color", "#F9A825", 5, "Shot"),
            ("Compositing", "Compositing", "#ff5252", 6, "Shot"),
            ("Compositing", "Edit", "#9b298c", 7, "Edit"),
            ("Concept", "Concept", "#8D6E63", 1, "Concept"),
        ],
    },
    "vfx": {
        "departments": [
            ("Modeling", "#78909C"),
            ("Animation", "#009688"),
            ("FX", "#26C6DA"),
            ("Compositing", "#F06292"),
            ("Concept", "#8D6E63"),
            ("Layout", "#7CB342"),
            ("Matchmove", "#5C6BC0"),
            ("DMP", "#8D6E63"),
        ],
        "task_types": [
            ("Concept", "Concept", "#8D6E63", 1, "Asset"),
            ("Modeling", "Modeling", "#78909C", 2, "Asset"),
            ("Modeling", "Shading", "#64B5F6", 3, "Asset"),
            ("Animation", "Rigging", "#9CCC65", 4, "Asset"),
            ("Matchmove", "Matchmove", "#5C6BC0", 1, "Shot"),
            ("Matchmove", "Rotomation", "#7986CB", 2, "Shot"),
            ("Concept", "Storyboard", "#43A047", 1, "Shot"),
            ("Layout", "Layout", "#7CB342", 2, "Shot"),
            ("Animation", "Animation", "#009688", 3, "Shot"),
            ("Compositing", "Lighting", "#F9A825", 4, "Shot"),
            ("FX", "FX", "#26C6DA", 5, "Shot"),
            ("Compositing", "Rendering", "#F06292", 6, "Shot"),
            ("Compositing", "Compositing", "#ff5252", 7, "Shot"),
            ("DMP", "DMP", "#A1887F", 8, "Shot"),
            ("Compositing", "Edit", "#9b298c", 9, "Edit"),
            ("Concept", "Concept", "#8D6E63", 1, "Concept"),
        ],
    },
    "games": {
        "departments": [
            ("Game Design", "#7B1FA2"),
            ("Level Design", "#00897B"),
            ("Character Art", "#78909C"),
            ("Environment Art", "#43A047"),
            ("Animation", "#009688"),
            ("VFX", "#26C6DA"),
            ("QA", "#E53935"),
        ],
        "task_types": [
            ("Game Design", "Game Design", "#7B1FA2", 1, "Asset"),
            ("Level Design", "Level Design", "#00897B", 2, "Asset"),
            ("Character Art", "Character Art", "#78909C", 3, "Asset"),
            ("Environment Art", "Environment Art", "#43A047", 4, "Asset"),
            ("Animation", "Animation", "#009688", 5, "Asset"),
            ("VFX", "VFX", "#26C6DA", 6, "Asset"),
            ("Character Art", "Concept", "#8D6E63", 1, "Concept"),
            ("QA", "QA", "#E53935", 1, "Shot"),
        ],
    },
    "default": {
        "departments": [
            ("Modeling", "#78909C"),
            ("Animation", "#009688"),
            ("FX", "#26C6DA"),
            ("Compositing", "#F06292"),
            ("Concept", "#8D6E63"),
            ("Layout", "#7CB342"),
        ],
        "task_types": [
            ("Concept", "Concept", "#8D6E63", 1, "Asset"),
            ("Modeling", "Modeling", "#78909C", 2, "Asset"),
            ("Modeling", "Shading", "#64B5F6", 3, "Asset"),
            ("Animation", "Rigging", "#9CCC65", 4, "Asset"),
            ("Concept", "Storyboard", "#43A047", 1, "Shot"),
            ("Layout", "Layout", "#7CB342", 2, "Shot"),
            ("Animation", "Animation", "#009688", 3, "Shot"),
            ("Compositing", "Lighting", "#F9A825", 4, "Shot"),
            ("FX", "FX", "#26C6DA", 5, "Shot"),
            ("Compositing", "Rendering", "#F06292", 6, "Shot"),
            ("Compositing", "Compositing", "#ff5252", 7, "Shot"),
            ("Compositing", "Edit", "#9b298c", 8, "Edit"),
            ("Concept", "Concept", "#8D6E63", 1, "Concept"),
        ],
    },
}


def clean_auth_tokens():
    """
    Do nothing: the revoked tokens leave the blocklist when they expire.
    Deleting them earlier makes them valid again.
    """
    print("Nothing to clean: revoked tokens leave the store when they expire.")


def clear_all_auth_tokens():
    """
    Remove all authentication tokens from the key value store.
    """
    for key in auth_tokens_store.keys():
        auth_tokens_store.delete(key)


def _init_asset_types_for_domain(domain):
    """
    Initialize the asset types for the given domain (2d, 3d, vfx or games).
    """
    if domain == "2d":
        for name in ("Character", "Prop", "Background", "FX"):
            entity_types_service.get_or_create_asset_type(name)
    elif domain == "vfx":
        for name in ("Character", "Prop", "Environment", "FX", "Vehicle"):
            entity_types_service.get_or_create_asset_type(name)
    elif domain == "games":
        for name in ("Character", "Prop", "Environment", "FX", "UI"):
            entity_types_service.get_or_create_asset_type(name)
    else:
        # 3d (default)
        for name in ("Character", "Prop", "Environment", "FX"):
            entity_types_service.get_or_create_asset_type(name)


def _init_task_types_for_domain(domain):
    """
    Initialize the departments and the task types for the given domain.
    """
    setup = DOMAIN_TASK_TYPES.get(domain, DOMAIN_TASK_TYPES["default"])
    departments = {}
    for name, color in setup["departments"]:
        departments[name] = departments_service.get_or_create_department(
            name, color
        )
    for department, name, color, priority, for_entity in setup["task_types"]:
        task_types_service.get_or_create_task_type(
            departments[department],
            name,
            color,
            priority=priority,
            for_entity=for_entity,
        )


def init_data(domain="3d"):
    """
    Add to the database the minimum data that it must have to start.

    domain: "2d" (2D production), "3d" (3D animation), "vfx" or "games".
    """
    with app.app_context():
        projects_service.get_open_status()
        projects_service.get_closed_status()
        output.info("The project statuses are ready.")

        _init_asset_types_for_domain(domain)
        output.info(f"The asset types of the {domain} domain are ready.")

        entity_types_service.get_episode_type()
        entity_types_service.get_sequence_type()
        entity_types_service.get_shot_type()
        output.info("The shot types are ready.")

        entity_types_service.get_edit_type()
        output.info("The edit type is ready.")

        _init_task_types_for_domain(domain)
        output.info("The task types are ready.")

        task_types_service.get_default_task_status()
        task_types_service.get_or_create_task_status(
            "Work In Progress", "wip", "#3273dc", is_wip=True
        )
        task_types_service.get_or_create_task_status(
            "Waiting For Approval", "wfa", "#ab26ff", is_feedback_request=True
        )
        task_types_service.get_or_create_task_status(
            "Retake", "retake", "#ff3860", is_retake=True
        )
        task_types_service.get_or_create_task_status(
            "Done", "done", "#22d160", is_done=True
        )
        task_types_service.get_or_create_task_status(
            "Ready To Start", "ready", "#fbc02d"
        )

        task_types_service.get_or_create_task_status(
            "Neutral",
            "neutral",
            "#CCCCCC",
            is_default=True,
            for_concept=True,
            is_artist_allowed=True,
            is_client_allowed=True,
        )

        task_types_service.get_or_create_task_status(
            "Approved",
            "approved",
            "#66BB6A",
            for_concept=True,
            is_artist_allowed=True,
            is_client_allowed=True,
        )

        task_types_service.get_or_create_task_status(
            "Rejected",
            "rejected",
            "#E81123",
            for_concept=True,
            is_artist_allowed=True,
            is_client_allowed=True,
        )

        output.success("The task statuses are ready.")


def _ldap_update_persons(users, skipped_entries):
    """
    Align the persons with the users of the directory:

    - disable the persons whose user is not in the directory,
    - leave the persons whose directory entry is skipped untouched,
    - leave the protected and local accounts untouched,
    - update the persons whose user is in the directory,
    - create a person for each active user that has no person,
    - store the directory photos as avatars.

    Return the number of users that Zou cannot update or create.
    """
    left_ids, persons_to_update, persons_to_create = _ldap_match_persons(
        users
    )
    found_ids = left_ids + [p[0]["id"] for p in persons_to_update]
    _ldap_disable_missing_persons(found_ids, skipped_entries)

    failures = 0
    for person, user in persons_to_update:
        failures += _ldap_update_person(person, user)
    for user in persons_to_create:
        failures += _ldap_create_person(user)
    return failures


def _ldap_find_person(user):
    """
    Return the person of the given directory user, found by LDAP uid, then
    by desktop login, then by email. Return None if no person matches.
    """
    try:
        return persons_service.get_person_by_ldap_uid(user["ldap_uid"])
    except PersonNotFoundException:
        pass
    try:
        return persons_service.get_person_by_desktop_login(
            user["desktop_login"]
        )
    except PersonNotFoundException:
        pass
    for mail in user["emails"]:
        try:
            return persons_service.get_person_by_email(mail)
        except PersonNotFoundException:
            pass
    return None


def _ldap_match_persons(users):
    """
    Sort the directory users. Return the ids of the protected and local
    persons that match a user, the (person, user) pairs to update and the
    users that have no person.
    """
    left_ids = []
    persons_to_update = []
    persons_to_create = []
    for user in sorted(users, key=lambda k: k["active"]):
        person = _ldap_find_person(user)
        if person is None:
            persons_to_create.append(user)
            continue
        conflict = ldap_service.get_sync_conflict(person)
        if conflict is None:
            persons_to_update.append((person, user))
        else:
            left_ids.append(person["id"])
            _ldap_alert(
                f"User {user['desktop_login']} left untouched: {conflict}."
            )
    return left_ids, persons_to_update, persons_to_create


def _ldap_disable_missing_persons(found_ids, skipped_entries):
    """
    Disable the active LDAP persons whose id is not in found_ids. A person
    whose directory entry is skipped or that the sync must leave alone
    stays untouched.
    """
    for person in (
        Person.query.filter_by(is_generated_from_ldap=True, active=True)
        .filter(not_(Person.id.in_(found_ids)))
        .all()
    ):
        serialized_person = person.serialize()
        conflict = ldap_service.get_sync_conflict(serialized_person)
        if conflict is not None:
            _ldap_alert(
                f"User {person.desktop_login} not found in LDAP, left "
                f"untouched: {conflict}."
            )
            continue
        skipped_entry = ldap_service.find_skipped_entry(
            serialized_person, skipped_entries
        )
        if skipped_entry is not None:
            _ldap_alert(
                f"User {person.desktop_login} left untouched: the entry "
                f"{skipped_entry['dn']} has no "
                f"{skipped_entry['missing_attribute']} attribute."
            )
            continue
        persons_service.update_person(
            person.id, {"active": False}, bypass_protected_accounts=True
        )
        output.info(
            f"The user {person.desktop_login} is disabled: "
            "the LDAP server does not have this user."
        )


def _ldap_update_person(person, user):
    """
    Update the person from the directory user if a field changed, then
    store the user photo. Return the number of failures (0, 1 or 2).
    """
    failures = 0
    try:
        if (
            not person["active"]
            and user["active"]
            and persons_service.is_user_limit_reached()
        ):
            raise IsUserLimitReachedException

        fields = {
            "email": user["email"],
            "first_name": user["first_name"],
            "last_name": user["last_name"],
            "active": user["active"],
            "is_generated_from_ldap": True,
            "desktop_login": user["desktop_login"],
            "ldap_uid": user["ldap_uid"],
        }
        if ldap_service.is_role_managed(user, person):
            fields["role"] = user["role"]
        if any(person[key] != value for key, value in fields.items()):
            persons_service.update_person(
                person["id"], fields, bypass_protected_accounts=True
            )
            output.info(f"The user {user['desktop_login']} is updated.")
    except Exception as e:
        failures += 1
        _ldap_print_failure("update", user, e)

    if user["thumbnail"] is not None:
        failures += not _ldap_save_thumbnail(person, user)
    return failures


def _ldap_alert(message):
    """
    Report a problem of the directory sync that needs an admin.
    """
    output.warning(message)


def _ldap_create_person(user):
    """
    Create a person for the directory user if the user is active, then
    store the user photo. Return the number of failures (0, 1 or 2).
    """
    if not user["active"]:
        return 0
    try:
        if persons_service.is_user_limit_reached():
            raise IsUserLimitReachedException
        person = persons_service.create_person(
            user["email"],
            "default".encode("utf-8"),
            user["first_name"],
            user["last_name"],
            role=user.get("role", "user"),
            desktop_login=user["desktop_login"],
            is_generated_from_ldap=True,
            ldap_uid=user["ldap_uid"],
        )
        output.info(f"The user {user['desktop_login']} is created.")
    except Exception as e:
        _ldap_print_failure("create", user, e)
        # A failed entry must not get a thumbnail.
        return 1

    if user["thumbnail"] is not None:
        return int(not _ldap_save_thumbnail(person, user))
    return 0


def _ldap_print_failure(action, user, error):
    """
    Print why Zou cannot update or create (action) the directory user.
    """
    prefix = f"Zou cannot {action} the user {user['desktop_login']}"
    if isinstance(error, IsUserLimitReachedException):
        limit = organisation_service.get_user_limit()
        output.error(f"{prefix}: the user limit ({limit}) is reached.")
    elif isinstance(error, IntegrityError):
        output.error(f"{prefix}: another user possibly has the same email.")
    else:
        output.error(f"{prefix}: {output.describe_exception(error)}")


def _ldap_save_thumbnail(person, user):
    """
    Store the directory photo of the user as the avatar of the given
    person. Return False if the photo is not usable.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        thumbnail_path = os.path.join(tmp_dir, "photo.jpg")
        with open(thumbnail_path, "wb") as th_file:
            th_file.write(user["thumbnail"])
        try:
            thumbnail_png_path = thumbnail_utils.convert_jpg_to_png(
                thumbnail_path
            )
            thumbnail_utils.turn_into_thumbnail(
                thumbnail_png_path, size=thumbnail_utils.BIG_SQUARE_SIZE
            )
            file_store.add_picture(
                "thumbnails", person["id"], thumbnail_png_path
            )
            persons_service.update_person(
                person["id"],
                {"has_avatar": True},
                bypass_protected_accounts=True,
            )
        except Exception as e:
            output.error(
                f"Zou cannot store the photo of the user "
                f"{user['desktop_login']}: {output.describe_exception(e)}"
            )
            return False
    return True


def sync_with_ldap_server():
    """
    Connect to the LDAP server and align the persons with its users. If the
    directory returns no user, exit with code 1 and change no account.
    Return the number of users that Zou cannot update or create.
    """
    settings = ldap_service.get_settings()
    skipped_entries = []
    try:
        conn = ldap_service.open_service_connection(settings)
        users = ldap_service.search_users(conn, settings, skipped_entries)
    except (
        LDAPException,
        LdapConfigurationException,
        LdapGroupNotFoundException,
    ) as exception:
        _ldap_sync_error(settings, exception)
    if len(users) == 0:
        # An empty list deactivates every LDAP person. A wrong base DN or
        # group filter is more likely than an empty directory.
        output.fail(
            "The directory has no user. Examine LDAP_BASE_DN and "
            "LDAP_GROUP. Zou did not change an account."
        )
    return _ldap_update_persons(users, skipped_entries)


def _ldap_sync_error(settings, exception):
    """
    Explain why the sync stopped before any change, then exit.
    """
    server = f"{settings['LDAP_HOST']}:{settings['LDAP_PORT']}"
    if isinstance(exception, LdapConfigurationException):
        reason = f"{exception}."
    elif isinstance(exception, LdapAmbiguousGroupException):
        reason = f"{exception}"
    elif isinstance(exception, LdapUnreadableGroupException):
        reason = (
            f"{exception}: let LDAP_USER read this attribute, or add a "
            "member to the group."
        )
    elif isinstance(exception, LdapGroupNotFoundException):
        reason = (
            f"{exception}. Check LDAP_GROUP, the LDAP_*_GROUP settings and "
            "LDAP_BASE_DN."
        )
    elif isinstance(exception, LDAPSocketReceiveError):
        reason = (
            f"{server} did not answer within LDAP_TIMEOUT "
            f"({settings['LDAP_TIMEOUT']} s)."
        )
    elif isinstance(
        exception, (LDAPSizeLimitExceededResult, LDAPTimeLimitExceededResult)
    ):
        reason = (
            f"{server} cut a search short ({exception.description}): raise "
            "its size and time limits for LDAP_USER."
        )
    elif isinstance(exception, LDAPReferralResult):
        reason = (
            f"{server} refers the search to another server that cannot be "
            "followed: check LDAP_BASE_DN, LDAP_FOLLOW_REFERRALS and "
            "LDAP_ALLOWED_REFERRAL_HOSTS."
        )
    elif isinstance(exception, LDAPStartTLSError):
        reason = (
            f"StartTLS failed on {server}: check LDAP_START_TLS, "
            f"LDAP_VERIFY_CERTIFICATES and LDAP_CA_FILE ({exception})."
        )
    elif isinstance(exception, LDAPSSLConfigurationError):
        reason = f"TLS configuration error: {exception}."
    elif isinstance(exception, LDAPSocketOpenError):
        reason = (
            f"cannot connect to {server} within LDAP_CONNECT_TIMEOUT "
            f"({settings['LDAP_CONNECT_TIMEOUT']} s), or TLS failed: "
            f"{exception}."
        )
    elif isinstance(exception, (LDAPBindError, LDAPInvalidCredentialsResult)):
        reason = "the service account bind failed: check LDAP_USER and LDAP_PASSWORD."
    elif isinstance(exception, (LDAPAttributeError, LDAPInvalidFilterError)):
        reason = (
            "check LDAP_USER_FILTER and the LDAP_*_ATTRIBUTE settings "
            f"({exception})."
        )
    else:
        reason = f"{type(exception).__name__}: {exception}."
    output.fail(f"LDAP sync stopped, no account was changed: {reason}")


def import_data_from_another_instance(
    source,
    login,
    password,
    project=None,
    with_events=False,
    no_projects=False,
    only_projects=False,
):
    """
    Get and save all the data from another API instance. The IDs do not change.
    """
    with app.app_context():
        sync_service.init(source, login, password)
        if not only_projects:
            sync_service.run_main_data_sync(project=project)
        if not no_projects:
            sync_service.run_project_data_sync(project=project)
            sync_service.run_other_sync(
                project=project, with_events=with_events
            )


def verify_project_against_source(source, login, password, project_name):
    """
    Connect to the source instance and compare the row counts for each
    project-scoped model. Print the two counts side by side. Return True
    when all the counts match.
    """
    with app.app_context():
        sync_service.init(source, login, password)
        return sync_verify_service.verify_project_sync(
            project_name, direction="pull"
        )


def verify_project_against_target(target, login, password, project_name):
    """
    Do the same check as :func:`verify_project_against_source` for the
    sync-push direction. Connect to the target instance that received the push
    and compare its row counts with the local row counts.
    """
    with app.app_context():
        sync_service.init(target, login, password)
        return sync_verify_service.verify_project_sync(
            project_name, direction="push"
        )


def push_project_to_target(
    target,
    login,
    password,
    project_name,
    batch_size=200,
    throttle=0.0,
    silent=True,
):
    """
    Push the project named ``project_name`` from the local instance to
    ``target`` through the /import/kitsu/* routes. Return the number of
    rows that the target refused.
    """
    with app.app_context():
        return sync_service.push_project_data(
            target,
            login,
            password,
            project_name,
            batch_size=batch_size,
            throttle=throttle,
            silent=silent,
        )


def run_sync_change_daemon(event_source, source, login, password, logs_dir):
    """
    Listen to the event websocket. For each change, get the related data and
    save it in the current instance.
    """
    with app.app_context():
        event_client = sync_service.init_events_listener(
            source, event_source, login, password, logs_dir
        )
        sync_service.add_main_sync_listeners(event_client)
        sync_service.add_project_sync_listeners(event_client)
        sync_service.add_special_sync_listeners(event_client)
        output.info("Zou listens to the events.")
        sync_service.run_listeners(event_client)


def run_sync_file_change_daemon(
    event_source, source, login, password, logs_dir
):
    """
    Listen to the event websocket. For each change, get the related file and
    save it in the storage of the current instance.
    """
    with app.app_context():
        event_client = sync_service.init_events_listener(
            source, event_source, login, password, logs_dir
        )
        sync_files_service.add_file_listeners(event_client)
        output.info("Zou listens to the events.")
        sync_service.run_listeners(event_client)


def import_last_changes_from_another_instance(
    source, login, password, minutes=0, limit=300
):
    """
    Get and save all the data related to the most recent events of another API
    instance. The IDs do not change.
    """
    with app.app_context():
        sync_service.init(source, login, password)
        output.info("The sync of the last events starts.")
        sync_service.run_last_events_sync(minutes=minutes, limit=limit)
        output.success("The sync of the last events is complete.")


def import_last_file_changes_from_another_instance(
    source, login, password, minutes=20, limit=50
):
    """
    Get and save the files related to the most recent file events of another
    API instance (new previews and thumbnails). The IDs do not change.
    """
    with app.app_context():
        sync_service.init(source, login, password)
        output.info("The sync of the last files starts.")
        sync_files_service.run_last_events_files(minutes=minutes, limit=limit)
        output.success("The sync of the last files is complete.")


def import_files_from_another_instance(
    source,
    login,
    password,
    project=None,
    multithreaded=False,
    number_workers=30,
    number_attemps=3,
    force_resync=False,
    include_broken=True,
    include_missing=True,
):
    """
    Download the thumbnails and the preview files of another API instance into
    the local storage. If a project is given, download only the project files
    of that project. Return the download errors.
    """
    with app.app_context():
        sync_service.init(
            source, login, password, multithreaded, number_workers
        )
        return sync_files_service.download_files_from_another_instance(
            project=project,
            multithreaded=multithreaded,
            number_workers=number_workers,
            number_attemps=number_attemps,
            force_resync=force_resync,
            include_broken=include_broken,
            include_missing=include_missing,
        )


def download_file_from_storage():
    """
    Download the entity thumbnails and preview files from the object
    storage into the local storage.
    """
    with app.app_context():
        sync_files_service.download_entity_thumbnails_from_storage()
        sync_files_service.download_preview_files_from_storage()


def dump_database(store=False):
    """
    Write a gzipped Postgres dump in the current directory. If ``store`` is
    set, upload the dump to the files bucket and delete the local copy.
    """
    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    filename = f"zou-db-backup-{now}.sql.gz"
    if store:
        # A private folder: the other accounts of the host can read /tmp.
        filename = os.path.join(tempfile.mkdtemp(), filename)

    filename = backup_service.generate_db_backup(
        app.config["DATABASE"]["host"],
        app.config["DATABASE"]["port"],
        app.config["DATABASE"]["username"],
        app.config["DATABASE"]["password"],
        app.config["DATABASE"]["database"],
        filename,
    )

    if store:
        backup_service.store_db_backup(os.path.basename(filename), filename)
        shutil.rmtree(os.path.dirname(filename))
        output.success(
            "The Postgres dump is in the store: "
            f"dbbackup/{os.path.basename(filename)}"
        )
    else:
        output.success(
            f"The Postgres dump is created: {os.path.realpath(filename)}"
        )


def upload_files_to_cloud_storage(days):
    """
    Upload the local thumbnails and preview files to the object storage. If
    ``days`` is set, upload only the files updated in the last ``days`` days.
    """
    with app.app_context():
        backup_service.upload_entity_thumbnails_to_storage(days)
        backup_service.upload_preview_files_to_storage(days)


def reset_tasks_data(project_id):
    """
    Calculate again the status, the retake count and the dates of the tasks of
    the given project from their comments and time spents.
    """
    with app.app_context():
        tasks_service.reset_tasks_data(project_id)


def remove_old_data(days_old=90):
    """
    Delete the events, login logs and notifications older than
    ``days_old`` days.
    """
    with app.app_context():
        output.info(
            f"Zou removes the non-critical data older than {days_old} days."
        )
        output.info("Zou removes the old events...")
        deletion_service.remove_old_events(days_old)
        output.info("Zou removes the old login logs...")
        deletion_service.remove_old_login_logs(days_old)
        output.info("Zou removes the old notifications...")
        deletion_service.remove_old_notifications(days_old)
        output.success("The old data is removed.")


def remove_old_cache_files(days):
    """
    Remove the local copies of the stored files that nobody read for
    ``days`` days. Each host has its own copies.
    """
    count, size = fs.remove_old_cache_files(config.TMP_DIR, days)
    output.success(
        f"{count} cache files are removed ({size / 1024**2:.0f} MB)."
    )


def reset_search_index():
    """
    Delete the asset, person and shot indexes and rebuild them from the
    database.
    """
    with app.app_context():
        output.info("Zou resets the search index...")
        index_service.reset_index()
        output.success("The search index is reset.")


def search_asset(query):
    """
    Search the assets in the index, print their name and ID and return
    them.
    """
    with app.app_context():
        assets = index_service.search_assets(query)
        if len(assets) == 0:
            output.info("No asset matches the query.")
        for asset in assets:
            click.echo(f"{asset['name']} {asset['id']}")
        return assets


def generate_preview_extra(
    project=None,
    entity_id=None,
    episodes=None,
    only_shots=False,
    only_assets=False,
    force_regenerate_tiles=False,
    with_tiles=False,
    with_metadata=False,
    with_thumbnails=False,
    progress=False,
):
    """
    Make the tiles, the size data and the thumbnails of the selected previews
    of the open projects. The with_* flags select which ones to make.
    """
    if episodes is None:
        episodes = []
    with app.app_context():
        preview_maintenance_service.generate_preview_extra(
            preview_maintenance_service.PreviewExtraOptions(
                project=project,
                entity_id=entity_id,
                episodes=episodes,
                only_shots=only_shots,
                only_assets=only_assets,
                force_regenerate_tiles=force_regenerate_tiles,
                with_thumbnails=with_thumbnails,
                with_metadata=with_metadata,
                with_tiles=with_tiles,
            ),
            progress=get_progress("Generating preview extras", progress),
        )


class ClickProgress:
    """
    A progress bar for a long command. Outside an interactive terminal, click
    hides the bar, so the output of a cron or a redirected run stays readable.
    """

    def __init__(self, label):
        self.label = label
        self.bar = None

    def start(self, total):
        # stderr, so the bar does not mix with the data on stdout.
        self.bar = click.progressbar(
            length=total,
            label=self.label,
            file=click.get_text_stream("stderr"),
        )
        self.bar.__enter__()

    def advance(self):
        if self.bar is not None:
            self.bar.update(1)

    def stop(self):
        if self.bar is not None:
            self.bar.__exit__(None, None, None)
            self.bar = None


def get_progress(label, enabled):
    """
    Return the reporter that a command gives to its service: a bar if the
    caller asks for one, else the silent reporter.
    """
    return ClickProgress(label) if enabled else NullProgress()


def queue_missing_tiles(
    project=None,
    entity_id=None,
    episodes=None,
    only_shots=False,
    only_assets=False,
    limit=None,
    force=False,
    progress=False,
):
    """
    Queue the tile build of the movies without tiles and print a summary.
    """
    with app.app_context():
        summary = preview_maintenance_service.queue_missing_tiles(
            project=project,
            entity_id=entity_id,
            episodes=episodes,
            only_shots=only_shots,
            only_assets=only_assets,
            limit=limit,
            force=force,
            progress=get_progress("Queueing tiles", progress),
        )
    print(
        f"{summary['checked']} movies checked: "
        f"{summary['queued']} queued, "
        f"{summary['stored']} already there, "
        f"{summary['recently_attempted']} skipped "
        "(attempt within the hour), "
        f"{summary['storage_errors']} storage errors"
    )


def reset_movie_files_metadata():
    """
    Calculate again and save the metadata of the mp4 previews of the open
    projects.
    """
    with app.app_context():
        preview_maintenance_service.reset_movie_files_metadata()


def reset_picture_files_metadata():
    """
    Calculate again and save the metadata of the png previews of the open
    projects.
    """
    with app.app_context():
        preview_maintenance_service.reset_picture_files_metadata()


def probe_preview_files(
    project_id=None,
    only_unknown=False,
    limit=None,
    dry_run=False,
    progress=False,
):
    """
    Examine the storage for the files of the ready previews. Print the number
    of missing files for each "bucket/prefix".
    """
    with app.app_context():
        summary = preview_file_states_service.probe_preview_files(
            project_id=project_id,
            only_unknown=only_unknown,
            limit=limit,
            dry_run=dry_run,
            progress=get_progress("Probing previews", progress),
        )
    # Show the movies without a tile sheet first: a hover rebuilds it.
    keys = sorted(summary, key=lambda key: (key != "pictures/tiles", key))
    for key in keys:
        if summary[key] > 0:
            print(f"{key}: {summary[key]} missing")


def reset_breakdown_data():
    """
    Calculate again the casting stats of the shots of all open projects.
    """
    with app.app_context():
        output.info(
            "Zou resets the breakdown data of all the open projects..."
        )
        breakdown_service.refresh_all_shot_casting_stats()
        output.success("The breakdown data is reset.")


def create_bot(
    email,
    name,
    expiration_date,
    role,
):
    """
    Create a bot account and print its access token.
    """
    with app.app_context():
        # Allow "admin@example.com" to be invalid.
        if email != "admin@example.com":
            auth.validate_email(email)
        bot = persons_service.create_person(
            email=email,
            password=None,
            first_name=name,
            last_name="",
            expiration_date=expiration_date,
            role=role,
            is_bot=True,
        )
        click.echo(bot["access_token"])


class _SourceMovieMissing(RuntimeError):
    """
    The renormalize pass raises this exception if the binary of the source
    movie is not in the storage. It lets the pass set the 'missing' status, not
    the 'broken' status.
    """


def renormalize_movie_preview_files(
    preview_file_id=None,
    project_id=None,
    all_broken=None,
    all_processing=None,
    all_missing=None,
    days=None,
    hours=None,
    minutes=None,
):
    """
    Normalize again the selected movie previews from their stored source movie.
    If the source of a preview is not in the storage, mark the preview as
    missing. If the run fails, mark it as broken. If no preview matches,
    exit with code 1. Return the number of preview files that failed.
    """
    with app.app_context():
        if isinstance(preview_file_id, str):
            preview_file_id = [preview_file_id]
        selected_statuses = []
        if all_broken:
            selected_statuses.append("broken")
        if all_missing:
            selected_statuses.append("missing")
        if all_processing:
            selected_statuses.append("processing")

        preview_files = _select_movie_preview_files(
            preview_file_id,
            project_id,
            selected_statuses,
            days=days,
            hours=hours,
            minutes=minutes,
        )
        len_preview_files = len(preview_files)
        if len_preview_files == 0:
            output.fail("No preview file matches the options.")
        failures = 0
        for i, preview_file in enumerate(preview_files):
            try:
                preview_file_id = str(preview_file.id)
                output.info(
                    f"Zou renormalizes the preview file {preview_file_id} "
                    f"({i + 1}/{len_preview_files})..."
                )
                _renormalize_movie_preview_file(
                    preview_file_id, preview_file.extension
                )
            except Exception as e:
                failures += 1
                _mark_renormalization_failure(preview_file_id, e)
        return failures


def _select_movie_preview_files(
    preview_file_ids, project_id, statuses, days=None, hours=None, minutes=None
):
    """
    Return the preview files to renormalize, oldest first. Without ids,
    select only the mp4 previews.
    """
    query = PreviewFile.query.order_by(PreviewFile.created_at.asc())

    if not preview_file_ids:
        query = query.filter(PreviewFile.extension == "mp4")

    if any((minutes, hours, days)):
        since_date = datetime.datetime.now() - datetime.timedelta(
            days=days or 0,
            hours=hours or 0,
            minutes=minutes or 0,
        )
        query = query.filter(PreviewFile.created_at >= since_date)

    if preview_file_ids:
        query = query.filter(PreviewFile.id.in_(preview_file_ids))

    if project_id is not None:
        query = query.join(Task).filter(Task.project_id == project_id)

    if statuses:
        query = query.filter(PreviewFile.status.in_(statuses))

    return query.all()


def _renormalize_movie_preview_file(preview_file_id, extension):
    """
    Copy the stored source movie of the preview file to a local temporary
    file and send it to the movie processing. If the storage does not have
    the source movie, raise _SourceMovieMissing.
    """
    uploaded_movie_path = os.path.join(
        config.TMP_DIR,
        f"{preview_file_id}.{extension}.tmp",
    )
    if not file_store.exists_movie("source", preview_file_id):
        raise _SourceMovieMissing(
            "The storage does not have the source movie."
        )
    if config.FS_BACKEND == "local":
        shutil.copyfile(
            file_store.get_local_movie_path("source", preview_file_id),
            uploaded_movie_path,
        )
    else:
        sync_files_service.download_file(
            uploaded_movie_path,
            "source",
            file_store.open_movie,
            str(preview_file_id),
        )
    if (
        not os.path.exists(uploaded_movie_path)
        or os.path.getsize(uploaded_movie_path) == 0
    ):
        raise RuntimeError(
            "The local copy of the source movie is missing "
            f"or empty: {uploaded_movie_path}"
        )
    preview_files_service.dispatch_movie_processing(
        preview_file_id,
        uploaded_movie_path,
        normalize=True,
        add_source_to_file_store=False,
    )


def _mark_renormalization_failure(preview_file_id, error):
    """
    Print the error and set the preview file as missing if the source movie
    is not in the storage, else as broken.
    """
    status = "missing" if isinstance(error, _SourceMovieMissing) else "broken"
    output.error(
        "The renormalization of the preview file "
        f"{preview_file_id} failed: {error}"
    )
    try:
        if status == "missing":
            preview_files_service.set_preview_file_as_missing(preview_file_id)
        else:
            preview_files_service.set_preview_file_as_broken(preview_file_id)
    except Exception as mark_err:
        output.error(
            f"Zou cannot set the preview file "
            f"{preview_file_id} as {status}: {mark_err}"
        )


def normalize_annotation_times(project_id=None, dry_run=False):
    """
    For each preview file, merge the annotation entries that are on the same
    frame. Move their times to the frame grid of the Kitsu player. Old Kitsu
    versions stored times that were not rounded. This made duplicate entries,
    and the player cannot show their drawings. Return the number of preview
    files that failed.
    """
    failures = 0
    with app.app_context():
        query = PreviewFile.query.filter(
            PreviewFile.annotations.isnot(None)
        ).order_by(PreviewFile.created_at.asc())
        if project_id is not None:
            query = query.join(Task).filter(Task.project_id == project_id)
        # Load the previews one at a time: their annotations can have a size
        # of many megabytes.
        preview_file_ids = query.with_entities(PreviewFile.id).all()
        changed_count = 0
        scanned_count = 0
        for (preview_file_id,) in preview_file_ids:
            preview_file = PreviewFile.get(preview_file_id)
            if preview_file is None or not preview_file.annotations:
                continue
            scanned_count += 1
            try:
                if dry_run:
                    task = Task.get(preview_file.task_id)
                    project = Project.get(task.project_id).serialize()
                    entity = Entity.get(task.entity_id)
                    fps = float(
                        preview_files_service.get_preview_file_fps(
                            project,
                            entity.serialize() if entity is not None else None,
                        )
                    )
                    _, changed = (
                        preview_annotations_service.normalize_annotation_times(
                            preview_file.annotations, fps
                        )
                    )
                else:
                    changed = preview_annotations_service.normalize_preview_file_annotation_times(
                        preview_file
                    )
                if changed:
                    changed_count += 1
                    state = (
                        "needs normalization" if dry_run else "is normalized"
                    )
                    output.info(f"The preview file {preview_file_id} {state}.")
            except Exception as e:
                failures += 1
                output.error(
                    "The normalization of the preview file "
                    f"{preview_file_id} failed: {e}"
                )
        state = "need normalization" if dry_run else "are normalized"
        output.success(
            f"{changed_count} of {scanned_count} annotated preview files "
            f"{state}."
        )
    return failures


def list_plugins(output_format, verbose, filter_field, filter_value):
    """
    Print the installed plugins as a table or as JSON. If a field and a value
    are given, show only the plugins whose field contains the value (the match
    ignores the case).
    """
    with app.app_context():
        query = Plugin.query

        if filter_field and filter_value:
            if filter_field == "maintainer":
                query = query.filter(
                    Plugin.maintainer_name.ilike(f"%{filter_value}%")
                )
            else:
                model_field = getattr(Plugin, filter_field)
                query = query.filter(model_field.ilike(f"%{filter_value}%"))

        plugins = query.order_by(Plugin.name).all()

        if not plugins:
            if output_format == "json":
                click.echo("[]")
            else:
                output.info("No plugin matches the criteria.")
            return

        plugin_list = []
        for plugin in plugins:
            maintainer = (
                f"{plugin.maintainer_name} <{plugin.maintainer_email}>"
                if plugin.maintainer_email
                else plugin.maintainer_name
            )
            plugin_data = {
                "Plugin ID": plugin.plugin_id,
                "Name": plugin.name,
                "Version": plugin.version,
                "Maintainer": maintainer,
                "License": plugin.license,
            }
            if verbose:
                plugin_data["Description"] = plugin.description or "-"
                plugin_data["Website"] = plugin.website or "-"
                plugin_data["Icon"] = plugin.icon or "-"
                plugin_data["Revision"] = plugin.revision or "-"
                plugin_data["Installation Date"] = plugin.created_at
                plugin_data["Last Update"] = plugin.updated_at
            plugin_list.append(plugin_data)

        if output_format == "table":
            headers = plugin_list[0].keys()
            rows = [p.values() for p in plugin_list]
            click.echo(tabulate(rows, headers, tablefmt="fancy_grid"))
        elif output_format == "json":
            click.echo(
                json.dumps(plugin_list, option=json.OPT_INDENT_2).decode(
                    "utf-8"
                )
            )
