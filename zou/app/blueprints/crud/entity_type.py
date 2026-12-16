from flask_jwt_extended import jwt_required

from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import WrongParameterException
from zou.app.models.entity_type import EntityType
from zou.app.services import (
    entity_types_service,
    index_service,
)
from zou.app.utils import events
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/entity_type.yml")


class EntityTypesResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, EntityType)

    @jwt_required()
    @swag_from(SPECS["EntityTypesResource_get"])
    def get(self):
        """
        Get entity types
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["EntityTypesResource_post"])
    def post(self):
        """
        Create entity type
        """
        return super().post()

    def all_entries(self, query=None, relations=False):
        if query is None:
            query = self.model.query

        return [
            asset_type.serialize(relations=relations)
            for asset_type in query.all()
        ]

    def check_read_permissions(self, options=None):
        return True

    def emit_create_event(self, instance_dict):
        events.emit("asset-type:new", {"asset_type_id": instance_dict["id"]})

    def post_creation(self, instance):
        entity_types_service.clear_asset_type_cache()
        return instance.serialize(relations=True)

    def check_creation_integrity(self, data):
        entity_type = entity_types_service.find_entity_type_by_name(
            str(data.get("name", ""))
        )
        if entity_type is not None:
            raise WrongParameterException(
                "Entity type with this name already exists"
            )
        return data


class EntityTypeResource(BaseModelResource):
    def __init__(self):
        BaseModelResource.__init__(self, EntityType)
        self.is_renamed = False

    def check_read_permissions(self, instance):
        return True

    @jwt_required()
    @swag_from(SPECS["EntityTypeResource_get"])
    def get(self, instance_id):
        """
        Get entity type
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["EntityTypeResource_put"])
    def put(self, instance_id):
        """
        Update entity type
        """
        return super().put(instance_id)

    @jwt_required()
    @swag_from(SPECS["EntityTypeResource_delete"])
    def delete(self, instance_id):
        """
        Delete entity type
        """
        return super().delete(instance_id)

    def pre_update(self, instance_dict, data):
        self.is_renamed = data.get("name", instance_dict["name"]) != (
            instance_dict["name"]
        )
        if self.is_renamed:
            self.check_is_not_temporal_type(instance_dict)
        return data

    def pre_delete(self, instance_dict):
        self.check_is_not_temporal_type(instance_dict)
        return instance_dict

    def check_is_not_temporal_type(self, instance_dict):
        """
        Refuse to rename or delete the type of the shots, sequences, etc. Zou
        would create an empty type with this name, and all the entities of
        the former type would disappear from the lists.
        """
        if instance_dict["name"] in entity_types_service.TEMPORAL_TYPE_NAMES:
            raise WrongParameterException(
                f"The entity type {instance_dict['name']} is built-in: it "
                "cannot be renamed or deleted."
            )

    def emit_update_event(self, instance_dict):
        events.emit(
            "asset-type:update", {"asset_type_id": instance_dict["id"]}
        )

    def emit_delete_event(self, instance_dict):
        events.emit(
            "asset-type:delete", {"asset_type_id": instance_dict["id"]}
        )

    def post_update(self, instance_dict, data):
        entity_types_service.clear_entity_type_cache(instance_dict["id"])
        entity_types_service.clear_asset_type_cache(instance_dict["id"])
        if self.is_renamed:
            index_service.index_assets_of_type(instance_dict["id"])
        instance_dict["task_types"] = [
            str(task_types.id) for task_types in self.instance.task_types
        ]
        return instance_dict

    def post_delete(self, instance_dict):
        entity_types_service.clear_entity_type_cache(instance_dict["id"])
        entity_types_service.clear_asset_type_cache(instance_dict["id"])
        return instance_dict
