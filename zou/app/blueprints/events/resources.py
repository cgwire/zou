from flask.views import MethodView
from flask_jwt_extended import jwt_required

from zou.app.exceptions import (
    ProjectNotFoundException,
    WrongParameterException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import events_service, permissions_service, user_service
from zou.app.utils import fields, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


def get_limit(args):
    """
    Return the limit parameter, capped. PostgreSQL refuses a negative one.
    """
    if args["limit"] < 0:
        raise WrongParameterException("limit must be a positive integer.")
    return min(args["limit"], 1000)


class EventsResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EventsResource_get"])
    def get(self):
        """
        Get events
        """
        args = self.get_args(
            [
                ("after", None, False),
                ("before", None, False),
                ("only_files", False, False),
                ("cursor_event_id", None, False),
                ("limit", 100, False, int),
                ("project_id", None, False),
                ("name", None, False),
                ("name_prefixes", [], False, str, "append"),
                ("name_suffixes", [], False, str, "append"),
                ("person_ids", [], False, str, "append"),
            ],
        )

        project_id = args.get("project_id", None)
        if project_id is not None and not fields.is_valid_id(project_id):
            raise WrongParameterException(
                "The project_id parameter is not a valid id"
            )

        # A person can have a manager role per production. Thus, resolve the
        # role before the role check reads it. Otherwise the global role
        # applies without a warning. For an unknown project, send a denial,
        # not a 404: the caller has no right to know if the project exists.
        # Keep this check before all the other parameters. Then an
        # unauthorized caller always gets a denial, never a validation
        # error.
        if (
            project_id is not None
            and not permissions.has_manager_permissions()
        ):
            try:
                permissions_service.resolve_project_role(project_id)
            except ProjectNotFoundException:
                raise permissions.PermissionDenied
        permissions.check_manager_permissions()

        before = self.parse_date_parameter(args["before"], "before")
        after = self.parse_date_parameter(args["after"], "after")
        cursor_event_id = args["cursor_event_id"]
        limit = get_limit(args)
        only_files = args["only_files"] == "true"
        name = args["name"]
        if cursor_event_id is not None and not fields.is_valid_id(
            cursor_event_id
        ):
            raise WrongParameterException(
                "The cursor_event_id parameter is not a valid id"
            )

        # Admins read the full log. Managers only read the productions that
        # they manage. This scope also hides the events without a project
        # (persons, organisation, settings).
        project_ids = None
        if not permissions.has_admin_permissions():
            project_ids = user_service.get_project_ids_with_roles("manager")
            if project_id is not None and project_id not in project_ids:
                raise permissions.PermissionDenied

        return events_service.get_last_events(
            after=after,
            before=before,
            cursor_event_id=cursor_event_id,
            limit=limit,
            only_files=only_files,
            project_id=project_id,
            project_ids=project_ids,
            name=name,
            name_prefixes=args["name_prefixes"],
            name_suffixes=args["name_suffixes"],
            person_ids=args["person_ids"],
        )


class LoginLogsResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["LoginLogsResource_get"])
    def get(self):
        """
        Get login logs
        """
        args = self.get_args(
            [
                ("after", None, False),
                ("before", None, False),
                ("cursor_login_log_id", None, False),
                ("limit", 100, False, int),
                ("person_ids", [], False, str, "append"),
            ],
        )

        # Login logs contain the IP address of each person and cover all the
        # studio. They have no production for a scope, so only admins can
        # read them.
        permissions.check_admin_permissions()
        before = self.parse_date_parameter(args["before"], "before")
        after = self.parse_date_parameter(args["after"], "after")
        cursor_login_log_id = args["cursor_login_log_id"]
        limit = get_limit(args)
        if cursor_login_log_id is not None and not fields.is_valid_id(
            cursor_login_log_id
        ):
            raise WrongParameterException(
                "The cursor_login_log_id parameter is not a valid id"
            )
        return events_service.get_last_login_logs(
            after=after,
            before=before,
            cursor_login_log_id=cursor_login_log_id,
            limit=limit,
            person_ids=args["person_ids"],
        )


class EventNamesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["EventNamesResource_get"])
    def get(self):
        """
        Get event names
        """
        permissions.check_manager_permissions()
        return events_service.get_event_names()
