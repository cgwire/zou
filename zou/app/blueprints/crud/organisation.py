from flask_jwt_extended import jwt_required
from sqlalchemy.inspection import inspect

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.organisation import SENSITIVE_FIELDS, Organisation
from zou.app.services import (
    organisation_service,
)
from zou.app.utils.openapi import load_specs, swag_from
from zou.app.utils.permissions import has_admin_permissions

SPECS = load_specs(__file__, "openapi/organisation.yml")


def parse_working_days(working_days):
    """
    Return the working days of a studio as floats. The week has 7 values,
    from Monday to Sunday: 1 for a working day and 0 for a day off. A week
    without a working day is not valid. JSON lets a week mix 1 and 1.0, and
    the database driver refuses a list of mixed types: floats give it one.
    Booleans are refused: Python takes True for 1.
    """
    if (
        not isinstance(working_days, list)
        or len(working_days) != 7
        or any(
            isinstance(day, bool) or day not in (0, 1) for day in working_days
        )
        or 1 not in working_days
    ):
        raise WrongParameterException(
            "working_days must be 7 values of 0 or 1, with at least one 1."
        )
    return [float(day) for day in working_days]


class OrganisationsResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, Organisation)

    def check_read_permissions(self, options=None):
        return True

    def get_filterable_column_names(self):
        """
        Return the filter names without the chat tokens. The payload does
        not show the chat tokens to users who are not admins. Thus a filter
        must not give them either.
        """
        names = inspect(self.model).all_orm_descriptors.keys()
        if has_admin_permissions():
            return names
        return [name for name in names if name not in SENSITIVE_FIELDS]

    def serialize_list(self, entries, relations=False):
        if has_admin_permissions():
            return [entry.present(relations=relations) for entry in entries]
        return [
            entry.present_minimal(relations=relations) for entry in entries
        ]

    @jwt_required()
    @swag_from(SPECS["OrganisationsResource_get"])
    def get(self):
        """
        Get organisations
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["OrganisationsResource_post"])
    def post(self):
        """
        Create organisation
        """
        return super().post()

    def check_creation_integrity(self, data):
        if "working_days" in data:
            data["working_days"] = parse_working_days(data["working_days"])
        return data


class OrganisationResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, Organisation)

    def check_read_permissions(self, instance):
        return True

    @jwt_required()
    @swag_from(SPECS["OrganisationResource_get"])
    def get(self, instance_id):
        """
        Get organisation
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["OrganisationResource_put"])
    def put(self, instance_id):
        """
        Update organisation
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["OrganisationResource_delete"])
    def delete(self, instance_id):
        """
        Delete organisation
        """
        return super().delete(instance_id)

    def pre_update(self, instance_dict, data):
        if "hours_by_day" in data:
            try:
                data["hours_by_day"] = float(data["hours_by_day"])
            except (TypeError, ValueError):
                raise WrongParameterException("hours_by_day must be a number.")
        if "working_days" in data:
            data["working_days"] = parse_working_days(data["working_days"])
        return data

    def serialize_instance(self, data, relations=True):
        if has_admin_permissions():
            return data.present(relations=relations)
        return data.present_minimal(relations=relations)

    def post_update(self, instance_dict, data):
        organisation_service.clear_organisation_cache()
        return instance_dict
