from flask import current_app, request
from flask.views import MethodView
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import DataError, IntegrityError

from zou.app.blueprints.crud.base import build_db_error_message
from zou.app.blueprints.source.shotgun.exception import (
    ShotgunEntryImportFailed,
)
from zou.app.exceptions import (
    AssetNotFoundException,
    EpisodeNotFoundException,
    ModelWithRelationsDeletionException,
    SceneNotFoundException,
    SequenceNotFoundException,
    ShotNotFoundException,
    TaskNotFoundException,
)
from zou.app.models.entity import Entity
from zou.app.services import (
    assets_service,
    index_service,
    shots_service,
    tasks_service,
)
from zou.app.utils import fields, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class BaseImportShotgunResource(MethodView):
    def __init__(self):
        MethodView.__init__(self)

    @jwt_required()
    @swag_from(SPECS["BaseImportShotgunResource_post"])
    def post(self):
        """
        Import shotgun resource
        """
        results = []
        self.sg_entries = request.json

        self.check_permissions()
        self.prepare_import()

        for sg_entry in self.filtered_entries():
            try:
                data = self.extract_data(sg_entry)
                result_entry = self.import_entry(data)
                results.append(result_entry)
            except ShotgunEntryImportFailed as exception:
                current_app.logger.warning(exception)
            # The previous entries are stored. An error that stops the import
            # here would stop it at the same entry at each try.
            # The logs name the entry by its id: an entry can hold personal
            # data (emails, logins), and the database errors carry the
            # bound values.
            except (KeyError, TypeError, AttributeError):
                current_app.logger.error(
                    f"Shotgun entry {sg_entry.get('id')} is not properly "
                    "formatted",
                    exc_info=True,
                )
            except IntegrityError as exception:
                current_app.logger.error(
                    f"Shotgun entry {sg_entry.get('id')} is duplicated or "
                    f"wrong: {build_db_error_message(exception)}"
                )
            except DataError as exception:
                current_app.logger.error(
                    f"Shotgun entry {sg_entry.get('id')} cannot be stored "
                    f"(schema error): {build_db_error_message(exception)}"
                )

        self.post_processing()
        index_service.index_entities(
            [entry.id for entry in results if isinstance(entry, Entity)]
        )

        return fields.serialize_models(results), 200

    def filtered_entries(self):
        return self.sg_entries

    def check_permissions(self):
        return permissions.check_admin_permissions()

    def prepare_import(self):
        pass

    def extract_data(self, sg_entry):
        pass

    def import_entry(self, data):
        pass

    def post_processing(self):
        pass

    def get_instance_id(self, get_by_sg_id_func, sg_id, exception):
        try:
            return get_by_sg_id_func(sg_id)["id"]
        except exception:
            return None

    def get_task_id(self, task_sg_id):
        return self.get_instance_id(
            tasks_service.get_task_by_shotgun_id,
            task_sg_id,
            TaskNotFoundException,
        )

    def get_asset_id(self, asset_sg_id):
        return self.get_instance_id(
            assets_service.get_asset_by_shotgun_id,
            asset_sg_id,
            AssetNotFoundException,
        )

    def get_shot_id(self, shot_sg_id):
        return self.get_instance_id(
            shots_service.get_shot_by_shotgun_id,
            shot_sg_id,
            ShotNotFoundException,
        )

    def get_scene_id(self, scene_sg_id):
        return self.get_instance_id(
            shots_service.get_scene_by_shotgun_id,
            scene_sg_id,
            SceneNotFoundException,
        )

    def get_sequence_id(self, sequence_sg_id):
        return self.get_instance_id(
            shots_service.get_sequence_by_shotgun_id,
            sequence_sg_id,
            SequenceNotFoundException,
        )

    def get_episode_id(self, episode_sg_id):
        return self.get_instance_id(
            shots_service.get_episode_by_shotgun_id,
            episode_sg_id,
            EpisodeNotFoundException,
        )

    def extract_custom_data(self, sg_shot):
        return {
            k: v
            for k, v in sg_shot.items()
            if self.is_custom_field(k) and v is not None
        }

    def is_custom_field(self, name):
        return name[:3] == "sg_"


class ImportRemoveShotgunBaseResource(MethodView):
    def __init__(self, model, delete_func=None, entity_type_id=None):
        MethodView.__init__(self)
        self.model = model
        self.delete_func = delete_func
        self.entity_type_id = entity_type_id

    def check_permissions(self):
        return permissions.check_admin_permissions()

    @jwt_required()
    @swag_from(SPECS["ImportRemoveShotgunBaseResource_post"])
    def post(self):
        """
        Remove shotgun resource
        """
        self.check_permissions()
        sg_model = request.json
        instance = self.get_instance(sg_model)

        if instance is not None:
            result = {}
            # A bare link table such as ProjectPersonLink has no id.
            if hasattr(instance, "id"):
                result["removed_instance_id"] = str(instance.id)
            result["success"] = self.delete_instance(instance)
        else:
            result = {"success": True}

        return result

    def get_instance(self, sg_model):
        if self.entity_type_id is not None:
            instance = self.model.get_by(
                shotgun_id=sg_model["id"], entity_type_id=self.entity_type_id
            )
        else:
            instance = self.model.get_by(shotgun_id=sg_model["id"])
        return instance

    def delete_instance(self, instance):
        is_success = True
        # The rollback of a failed delete expires the instance: read the ID
        # before the delete.
        sg_id = instance.shotgun_id
        try:
            if self.delete_func is not None:
                self.delete_func(instance)
            else:
                instance.delete()
        except IntegrityError as exception:
            current_app.logger.error(str(exception))
            current_app.logger.error(
                f"An error occured while deleting model {sg_id}."
            )
            is_success = False
        except ModelWithRelationsDeletionException:
            current_app.logger.warning(
                f"Model {sg_id} is kept: it has related data."
            )
            is_success = False
        return is_success
