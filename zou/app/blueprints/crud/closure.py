from flask_jwt_extended import jwt_required

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.closure import Closure
from zou.app.services import closures_service
from zou.app.utils import date_helpers
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/closure.yml")


MAX_DAYS = 366


def read_days(data, closure=None):
    """
    Turn the dates of the payload into days. PostgreSQL would store
    infinity and the years after 9999, which Python cannot read back: the
    context of every user would then fail.

    A closure lasts 366 days at most: Zou and every Kitsu tab list its days
    one by one, and a typo in a year would make them list centuries of
    days. On a creation without an end date, the closure lasts one day. On
    an update, a date left out of the payload is the one of the stored
    closure. An end before the start gets its own message: the
    constraint of the table would only name a conflict.
    """
    if not isinstance(data, dict):
        return data
    for key in ["date", "end_date"]:
        if key in data:
            value = data[key]
            try:
                data[key] = date_helpers.get_date_from_string(value).date()
            except (TypeError, ValueError):
                raise WrongParameterException(
                    f"Invalid date for '{key}': '{value}'. Expected a day "
                    "as YYYY-MM-DD."
                )
    if closure is None and "end_date" not in data and "date" in data:
        data["end_date"] = data["date"]
    date = data.get("date", getattr(closure, "date", None))
    end_date = data.get("end_date", getattr(closure, "end_date", None))
    if date and end_date and end_date < date:
        raise WrongParameterException(
            "The end date cannot come before the start date."
        )
    if date and end_date and (end_date - date).days >= MAX_DAYS:
        raise WrongParameterException(
            f"A closure lasts {MAX_DAYS} days at most."
        )
    return data


class ClosuresResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, Closure)

    def check_read_permissions(self, options=None):
        return True

    @jwt_required()
    @swag_from(SPECS["ClosuresResource_get"])
    def get(self):
        """
        Get closures
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["ClosuresResource_post"])
    def post(self):
        """
        Create closure
        """
        return super().post()

    def update_data(self, data):
        return super().update_data(read_days(data))

    def post_creation(self, instance):
        closures_service.clear_closure_cache()
        return instance.serialize(relations=True)


class ClosureResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, Closure)

    def check_read_permissions(self, instance):
        return True

    @jwt_required()
    @swag_from(SPECS["ClosureResource_get"])
    def get(self, instance_id):
        """
        Get closure
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["ClosureResource_put"])
    def put(self, instance_id):
        """
        Update closure
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["ClosureResource_delete"])
    def delete(self, instance_id):
        """
        Delete closure
        """
        return super().delete(instance_id)

    def update_data(self, data, instance_id):
        return super().update_data(read_days(data, self.instance), instance_id)

    def post_update(self, instance_dict, data):
        closures_service.clear_closure_cache()
        return instance_dict

    def post_delete(self, instance_dict):
        closures_service.clear_closure_cache()
        return instance_dict
