import os
import uuid

from flask import current_app, request, send_file as flask_send_file
from flask.views import MethodView
from flask_fs.errors import FileNotFound
from flask_jwt_extended import jwt_required

from zou.app import config
from zou.app.blueprints.files.schemas import (
    GuessFilePathSchema,
    NewOutputFileSchema,
    NewWorkingFileSchema,
    NextRevisionSchema,
    OutputFilePathSchema,
    WorkingFileCommentSchema,
    WorkingFilePathSchema,
)
from zou.app.exceptions import (
    EntryAlreadyExistsException,
    MalformedFileTreeException,
    OutputTypeNotFoundException,
    PersonNotFoundException,
    WorkingFileNotFoundException,
    WrongParameterException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    assets_service,
    breakdown_service,
    entities_service,
    file_tree_service,
    files_service,
    permissions_service,
    persons_service,
    task_types_service,
    tasks_service,
)
from zou.app.stores import file_store
from zou.app.utils import (
    date_helpers,
    fs,
    http_cache,
    permissions,
    validation,
)
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


def send_storage_file(
    working_file_id,
    as_attachment=False,
    max_age=config.CLIENT_CACHE_MAX_AGE,
    last_modified=None,
    prefix="working",
    uploaded_at=None,
):
    """
    Send a file from the storage. If the storage is not local, put the file
    in a temporary cache folder before the send. If the cached copy is older
    than uploaded_at, download it again. The function accepts conditional
    headers.
    """
    extension = "tmp"
    get_local_path = file_store.get_local_file_path
    open_file = file_store.open_file
    mimetype = "application/octet-stream"

    download_name = ""
    if as_attachment:
        download_name = working_file_id

    try:
        # The lookup raises FileNotFound: it must be inside the try. Else a
        # missing binary gives a 500 and not a 404.
        if uploaded_at is not None:
            fs.remove_stale_cache_file(
                config, prefix, working_file_id, extension, uploaded_at
            )
        file_path = fs.get_file_path_and_file(
            config,
            get_local_path,
            open_file,
            prefix,
            working_file_id,
            extension,
        )
        return http_cache.make_private(
            flask_send_file(
                file_path,
                conditional=True,
                mimetype=mimetype,
                as_attachment=as_attachment,
                download_name=download_name,
                max_age=max_age,
                last_modified=last_modified,
            )
        )
    except IOError as e:
        current_app.logger.error(e)
        return (
            {
                "error": True,
                "message": f"File not found for: {working_file_id}",
            },
            404,
        )
    except FileNotFound:
        return (
            {
                "error": True,
                "message": f"File not found for: {working_file_id}",
            },
            404,
        )


class WorkingFileFileResource(MethodView):

    def save_uploaded_file_in_temporary_folder(self, working_file_id):
        """
        Save the uploaded file in the temporary folder and return its path.
        """
        uploaded_file = request.files["file"]
        tmp_folder = current_app.config["TMP_DIR"]
        # Unique: two uploads of the same file can run at the same time.
        file_name = f"working-file-{working_file_id}-{uuid.uuid4().hex}"
        file_path = os.path.join(tmp_folder, file_name)
        uploaded_file.save(file_path)
        return file_path

    @jwt_required()
    @swag_from(SPECS["WorkingFileFileResource_get"])
    def get(self, working_file_id):
        """
        Download working file
        """
        working_file = files_service.get_working_file(working_file_id)
        task = tasks_service.get_task(working_file["task_id"])
        permissions_service.check_project_access(task["project_id"])
        permissions_service.check_file_download_access(task["entity_id"])
        return send_storage_file(
            working_file_id,
            last_modified=date_helpers.get_datetime_from_string(
                working_file["updated_at"]
            ),
            uploaded_at=files_service.get_working_file_raw(
                working_file_id
            ).uploaded_at,
        )

    @jwt_required()
    @swag_from(SPECS["WorkingFileFileResource_post"])
    def post(self, working_file_id):
        """
        Store working file
        """
        working_file = files_service.get_working_file(working_file_id)
        permissions_service.check_task_work_access(working_file["task_id"])
        file_path = self.save_uploaded_file_in_temporary_folder(
            working_file_id
        )
        working_file = files_service.store_working_file_content(
            working_file_id, file_path
        )
        return working_file, 201


class OutputFileFileResource(MethodView):

    def check_access(self, output_file_id):
        """
        If the user has no access to the project of the output file, raise
        PermissionDenied. Return the output file and its entity.
        """
        output_file = files_service.get_output_file(output_file_id)
        entity = entities_service.get_entity(output_file["entity_id"])
        permissions_service.check_project_access(entity["project_id"])
        return output_file, entity

    def check_upload_access(self, output_file_id):
        """
        Make sure that the user can store the content of an output file. A
        manager of the project or an assignee of the entity can do it. A
        client never can.
        """
        _, entity = self.check_access(output_file_id)
        if permissions.has_client_permissions():
            raise permissions.PermissionDenied
        if not permissions_service.has_manager_project_access(
            entity["project_id"]
        ):
            permissions_service.check_working_on_entity(entity["id"])

    @jwt_required()
    @swag_from(SPECS["OutputFileFileResource_get"])
    def get(self, output_file_id):
        """
        Download output file
        """
        output_file, entity = self.check_access(output_file_id)
        permissions_service.check_file_download_access(entity["id"])
        return send_storage_file(
            output_file_id,
            last_modified=date_helpers.get_datetime_from_string(
                output_file["updated_at"]
            ),
            prefix="output",
            uploaded_at=files_service.get_output_file_raw(
                output_file_id
            ).uploaded_at,
        )

    @jwt_required()
    @swag_from(SPECS["OutputFileFileResource_post"])
    def post(self, output_file_id):
        """
        Store output file
        """
        self.check_upload_access(output_file_id)
        uploaded_file = request.files["file"]
        file_path = os.path.join(
            current_app.config["TMP_DIR"],
            f"output-file-{output_file_id}-{uuid.uuid4().hex}",
        )
        uploaded_file.save(file_path)
        output_file = files_service.store_output_file_content(
            output_file_id, file_path
        )
        return output_file, 201


class WorkingFilePathResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["WorkingFilePathResource_post"])
    def post(self, task_id):
        """
        Generate working file path
        """
        (
            name,
            mode,
            software_id,
            revision,
            separator,
        ) = self.get_arguments()

        try:
            task = tasks_service.get_task(task_id)
            permissions_service.check_project_access(task["project_id"])
            permissions_service.check_entity_access(task["entity_id"])

            if not software_id:
                software_id = files_service.get_or_create_software(
                    "3ds Max", "max", ".max"
                )["id"]
            software = files_service.get_software(software_id)
            is_revision_set_by_user = revision != 0
            if not is_revision_set_by_user:
                revision = files_service.get_next_working_file_revision(
                    task_id, name
                )
            file_path = file_tree_service.get_working_folder_path(
                task,
                mode=mode,
                software=software,
                name=name,
                sep=separator,
                revision=revision,
            )
            file_name = file_tree_service.get_working_file_name(
                task,
                mode=mode,
                revision=revision,
                software=software,
                name=name,
            )
        except MalformedFileTreeException as exception:
            return (
                {"message": str(exception), "received_data": request.json},
                400,
            )

        return {"path": file_path, "name": file_name}, 200

    def get_arguments(self):
        body = validation.validate_request_body(WorkingFilePathSchema)
        return (
            body.name,
            body.mode,
            body.software_id,
            body.revision,
            body.sep,
        )


class EntityOutputFilePathResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["EntityOutputFilePathResource_post"])
    def post(self, entity_id):
        """
        Generate entity output file path
        """
        args = self.get_arguments()
        try:
            entity = entities_service.get_entity(entity_id)
            permissions_service.check_project_access(entity["project_id"])
            permissions_service.check_entity_access(entity_id)
            output_type = files_service.get_output_type(args["output_type_id"])
            task_type = task_types_service.get_task_type(args["task_type_id"])
            is_revision_set_by_user = args["revision"] != 0
            if not is_revision_set_by_user:
                revision = files_service.get_next_output_file_revision(
                    entity_id,
                    args["output_type_id"],
                    args["task_type_id"],
                    args["name"],
                )
            else:
                revision = args["revision"]

            folder_path = file_tree_service.get_output_folder_path(
                entity,
                mode=args["mode"],
                output_type=output_type,
                task_type=task_type,
                name=args["name"],
                representation=args["representation"],
                sep=args["separator"],
                revision=revision,
            )
            file_name = file_tree_service.get_output_file_name(
                entity,
                mode=args["mode"],
                revision=revision,
                output_type=output_type,
                task_type=task_type,
                name=args["name"],
            )
        except MalformedFileTreeException as exception:
            return (
                {"message": str(exception), "received_data": request.json},
                400,
            )

        return {"folder_path": folder_path, "file_name": file_name}, 200

    def get_arguments(self):
        body = validation.validate_request_body(OutputFilePathSchema)
        return body.model_dump()


class InstanceOutputFilePathResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["InstanceOutputFilePathResource_post"])
    def post(self, asset_instance_id, temporal_entity_id):
        """
        Generate instance output file path
        """
        args = self.get_arguments()

        try:
            asset_instance = breakdown_service.get_asset_instance(
                asset_instance_id
            )
            entity = entities_service.get_entity(temporal_entity_id)
            asset = assets_service.get_asset(asset_instance["asset_id"])
            output_type = files_service.get_output_type(args["output_type_id"])
            task_type = task_types_service.get_task_type(args["task_type_id"])
            permissions_service.check_project_access(asset["project_id"])
            permissions_service.check_entities_belong_to_project(
                [entity["id"]], asset["project_id"]
            )
            permissions_service.check_entity_access(asset["id"])

            folder_path = file_tree_service.get_instance_folder_path(
                asset_instance,
                entity,
                output_type=output_type,
                task_type=task_type,
                mode=args["mode"],
                name=args["name"],
                representation=args["representation"],
                revision=args["revision"],
                sep=args["separator"],
            )
            file_name = file_tree_service.get_instance_file_name(
                asset_instance,
                entity,
                output_type=output_type,
                task_type=task_type,
                mode=args["mode"],
                name=args["name"],
                revision=args["revision"],
            )
        except MalformedFileTreeException as exception:
            return (
                {"message": str(exception), "received_data": request.json},
                400,
            )

        return {"folder_path": folder_path, "file_name": file_name}, 200

    def get_arguments(self):
        body = validation.validate_request_body(OutputFilePathSchema)
        return body.model_dump()


class LastWorkingFilesResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["LastWorkingFilesResource_get"])
    def get(self, task_id):
        """
        Get last working files
        """
        permissions_service.check_task_access(task_id)
        result = files_service.get_last_working_files_for_task(task_id)

        return result


class TaskWorkingFilesResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["TaskWorkingFilesResource_get"])
    def get(self, task_id):
        """
        Get task working files
        """
        permissions_service.check_task_access(task_id)
        result = files_service.get_working_files_for_task(task_id)

        return result


class NewWorkingFileResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["NewWorkingFileResource_post"])
    def post(self, task_id):
        """
        Create new working file
        """
        (
            name,
            mode,
            description,
            comment,
            person_id,
            software_id,
            revision,
            sep,
        ) = self.get_arguments()

        try:
            task = tasks_service.get_task(task_id)
            permissions_service.check_project_access(task["project_id"])
            permissions_service.check_entity_access(task["entity_id"])
            permissions_service.block_access_to_client()
            # Only a manager of the project can create a file for another
            # person.
            if not permissions.has_manager_permissions():
                person_id = persons_service.get_current_user()["id"]
            if software_id is None:
                software_id = files_service.get_or_create_software(
                    "Blender", "blender", ".blend"
                )["id"]
            software = files_service.get_software(software_id)

            if revision == 0:
                revision = files_service.get_next_working_revision(
                    task_id, name
                )

            path = self.build_path(task, name, revision, software, sep, mode)

            tasks_service.assign_task(
                task_id, persons_service.get_current_user()["id"]
            )
            working_file = files_service.create_new_working_revision(
                task_id,
                person_id,
                software_id,
                name=name,
                path=path,
                comment=comment,
                revision=revision,
                description=description,
            )
        except EntryAlreadyExistsException:
            return {"error": "The given working file already exists."}, 400

        return working_file, 201

    def build_path(self, task, name, revision, software, sep, mode):
        folder_path = file_tree_service.get_working_folder_path(
            task,
            name=name,
            software=software,
            mode=mode,
            revision=revision,
            sep=sep,
        )
        file_name = file_tree_service.get_working_file_name(
            task, name=name, software=software, revision=revision, mode=mode
        )
        return f"{folder_path}{sep}{file_name}"

    def get_arguments(self):
        person = persons_service.get_current_user()
        body = validation.validate_request_body(NewWorkingFileSchema)

        person_id = body.person_id if body.person_id else person["id"]

        return (
            body.name,
            body.mode,
            body.description,
            body.comment,
            person_id,
            body.software_id,
            body.revision,
            body.sep,
        )


class ModifiedFileResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["ModifiedFileResource_put"])
    def put(self, working_file_id):
        """
        Update working file modification date
        """
        working_file = files_service.get_working_file(working_file_id)
        permissions_service.check_task_work_access(working_file["task_id"])
        working_file = files_service.update_working_file(
            working_file_id,
            {"updated_at": date_helpers.get_utc_now_datetime()},
        )
        return working_file


class CommentWorkingFileResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["CommentWorkingFileResource_put"])
    def put(self, working_file_id):
        """
        Update working file comment
        """
        body = validation.validate_request_body(WorkingFileCommentSchema)

        working_file = files_service.get_working_file(working_file_id)
        permissions_service.check_task_work_access(working_file["task_id"])
        return files_service.update_working_file(
            working_file_id, {"comment": body.comment}
        )


class NewEntityOutputFileResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["NewEntityOutputFileResource_post"])
    def post(self, entity_id):
        """
        Create new entity output file
        """
        args = self.get_arguments()

        try:
            revision = int(args["revision"])

            try:
                working_file = files_service.get_working_file(
                    args["working_file_id"]
                )
                working_file_id = working_file["id"]
            except WorkingFileNotFoundException:
                working_file_id = None

            entity = entities_service.get_entity(entity_id)
            permissions_service.check_project_access(entity["project_id"])
            permissions_service.block_access_to_client()
            permissions_service.check_entity_access(entity_id)
            if (
                working_file_id is not None
                and working_file["entity_id"] != entity["id"]
            ):
                raise WrongParameterException(
                    "The working file does not belong to this entity."
                )
            output_type = files_service.get_output_type(args["output_type_id"])
            task_type = task_types_service.get_task_type(args["task_type_id"])

            # Only a manager of the project can create a file for another
            # person.
            if not permissions.has_manager_permissions():
                args["person_id"] = None
            if args["person_id"] is None:
                person = persons_service.get_current_user()
            else:
                person = persons_service.get_person(args["person_id"])

            path_args = {
                "task_type": task_type,
                "name": args["name"],
                "representation": args["representation"],
                "separator": args["sep"],
                "nb_elements": int(args["nb_elements"]),
            }
            # Refuse a missing or wrong file tree before the file exists.
            self.get_path_info(1, "output", entity, output_type, **path_args)
            output_file = files_service.create_new_output_revision(
                entity_id,
                working_file_id,
                output_type["id"],
                person["id"],
                args["task_type_id"],
                revision=revision,
                name=args["name"],
                comment=args["comment"],
                representation=args["representation"],
                extension=args["extension"],
                nb_elements=int(args["nb_elements"]),
                file_status_id=args["file_status_id"],
            )

            output_file_dict = self.add_path_info(
                output_file,
                "output",
                entity,
                output_type,
                extension=args["extension"],
                **path_args,
            )
        except OutputTypeNotFoundException:
            return {"error": "Cannot find given output type."}, 400
        except PersonNotFoundException:
            return {"error": "Cannot find given person."}, 400
        except EntryAlreadyExistsException:
            return {"error": "The given output file already exists."}, 400
        except MalformedFileTreeException as exception:
            return {"error": str(exception)}, 400

        return output_file_dict, 201

    def get_arguments(self):
        body = validation.validate_request_body(NewOutputFileSchema)
        return body.model_dump()

    def get_path_info(
        self,
        revision,
        mode,
        entity,
        output_type,
        task_type=None,
        name="main",
        representation="",
        nb_elements=1,
        separator="/",
    ):
        folder_path = file_tree_service.get_output_folder_path(
            entity,
            mode=mode,
            output_type=output_type,
            task_type=task_type,
            revision=revision,
            representation=representation,
            name=name,
            sep=separator,
        )
        file_name = file_tree_service.get_output_file_name(
            entity,
            mode=mode,
            revision=revision,
            output_type=output_type,
            task_type=task_type,
            name=name,
            nb_elements=nb_elements,
        )
        return folder_path, file_name

    def add_path_info(
        self,
        output_file,
        mode,
        entity,
        output_type,
        extension="",
        separator="/",
        **path_args,
    ):
        folder_path, file_name = self.get_path_info(
            output_file["revision"],
            mode,
            entity,
            output_type,
            separator=separator,
            **path_args,
        )

        output_file = files_service.update_output_file(
            output_file["id"],
            {"path": f"{folder_path}{separator}{file_name}{extension}"},
        )

        output_file.update(
            {"folder_path": folder_path, "file_name": file_name}
        )

        return output_file


class NewInstanceOutputFileResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["NewInstanceOutputFileResource_post"])
    def post(self, asset_instance_id, temporal_entity_id):
        """
        Create new instance output file
        """
        args = self.get_arguments()

        try:
            revision = int(args["revision"])
            try:
                working_file = files_service.get_working_file(
                    args["working_file_id"]
                )
                working_file_id = working_file["id"]
            except WorkingFileNotFoundException:
                working_file_id = None

            asset_instance = breakdown_service.get_asset_instance(
                asset_instance_id
            )
            temporal_entity = entities_service.get_entity(temporal_entity_id)

            entity = assets_service.get_asset(asset_instance["asset_id"])
            permissions_service.check_project_access(entity["project_id"])
            permissions_service.check_entities_belong_to_project(
                [temporal_entity["id"]], entity["project_id"]
            )
            permissions_service.block_access_to_client()
            permissions_service.check_vendor_asset_instance_access(
                asset_instance, temporal_entity["id"]
            )
            # The source is a file of the asset, or of the shot, scene or asset
            # that contains the instance.
            source_entity_ids = (entity["id"], temporal_entity["id"])
            if (
                working_file_id is not None
                and working_file["entity_id"] not in source_entity_ids
            ):
                raise WrongParameterException(
                    "The working file does not belong to this asset "
                    "instance."
                )

            output_type = files_service.get_output_type(args["output_type_id"])
            task_type = task_types_service.get_task_type(args["task_type_id"])
            # Only a manager of the project can create a file for another
            # person.
            if not permissions.has_manager_permissions():
                args["person_id"] = None
            if args["person_id"] is None:
                person = persons_service.get_current_user()
            else:
                person = persons_service.get_person(args["person_id"])

            path_args = {
                "task_type": task_type,
                "name": args["name"],
                "representation": args["representation"],
                "separator": args["sep"],
            }
            # Refuse a missing or wrong file tree before the file exists.
            self.get_path_info(
                1,
                "output",
                asset_instance,
                temporal_entity,
                output_type,
                **path_args,
            )
            output_file = files_service.create_new_output_revision(
                asset_instance["asset_id"],
                working_file_id,
                output_type["id"],
                person["id"],
                task_type["id"],
                asset_instance_id=asset_instance["id"],
                temporal_entity_id=temporal_entity_id,
                revision=revision,
                name=args["name"],
                representation=args["representation"],
                comment=args["comment"],
                nb_elements=int(args["nb_elements"]),
                extension=args["extension"],
                file_status_id=args["file_status_id"],
            )

            output_file_dict = self.add_path_info(
                output_file,
                "output",
                asset_instance,
                temporal_entity,
                output_type,
                extension=args["extension"],
                **path_args,
            )
        except OutputTypeNotFoundException:
            return {"message": "Cannot find given output type."}, 400
        except PersonNotFoundException:
            return {"message": "Cannot find given person."}, 400
        except EntryAlreadyExistsException:
            return {"message": "The given output file already exists."}, 400

        return output_file_dict, 201

    def get_arguments(self):
        body = validation.validate_request_body(NewOutputFileSchema)
        return body.model_dump()

    def get_path_info(
        self,
        revision,
        mode,
        asset_instance,
        temporal_entity,
        output_type,
        task_type=None,
        name="main",
        representation="",
        separator="/",
    ):
        folder_path = file_tree_service.get_instance_folder_path(
            asset_instance,
            temporal_entity,
            mode=mode,
            output_type=output_type,
            revision=revision,
            task_type=task_type,
            representation=representation,
            name=name,
            sep=separator,
        )
        file_name = file_tree_service.get_instance_file_name(
            asset_instance,
            temporal_entity,
            mode=mode,
            revision=revision,
            output_type=output_type,
            task_type=task_type,
            name=name,
        )
        return folder_path, file_name

    def add_path_info(
        self,
        output_file,
        mode,
        asset_instance,
        temporal_entity,
        output_type,
        extension="",
        separator="/",
        **path_args,
    ):
        folder_path, file_name = self.get_path_info(
            output_file["revision"],
            mode,
            asset_instance,
            temporal_entity,
            output_type,
            separator=separator,
            **path_args,
        )

        output_file = files_service.update_output_file(
            output_file["id"],
            {"path": f"{folder_path}{separator}{file_name}{extension}"},
        )

        output_file.update(
            {"folder_path": folder_path, "file_name": file_name}
        )

        return output_file


def check_instance_files_access(asset_instance, temporal_entity_id):
    """
    Check the access to the output files of an asset instance: the rule of
    the files of its asset. A vendor also reaches them through the shot or
    the scene where the instance is placed.
    """
    asset = entities_service.get_entity(asset_instance["asset_id"])
    permissions_service.check_project_access(asset["project_id"])
    permissions_service.block_access_to_client()
    try:
        permissions_service.check_vendor_asset_instance_access(
            asset_instance, temporal_entity_id
        )
    except permissions.PermissionDenied:
        permissions_service.check_file_download_access(asset["id"])


class GetNextEntityOutputFileRevisionResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["GetNextEntityOutputFileRevisionResource_post"])
    def post(self, entity_id):
        """
        Get next entity output file revision
        """
        body = validation.validate_request_body(NextRevisionSchema)
        entity = entities_service.get_entity(entity_id)
        output_type = files_service.get_output_type(body.output_type_id)
        task_type = task_types_service.get_task_type(body.task_type_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)

        next_revision_number = files_service.get_next_output_file_revision(
            entity["id"], output_type["id"], task_type["id"], body.name
        )

        return {"next_revision": next_revision_number}, 200


class GetNextInstanceOutputFileRevisionResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["GetNextInstanceOutputFileRevisionResource_post"])
    def post(self, asset_instance_id, temporal_entity_id):
        """
        Get next instance output file revision
        """
        body = validation.validate_request_body(NextRevisionSchema)

        asset_instance = breakdown_service.get_asset_instance(
            asset_instance_id
        )
        asset = entities_service.get_entity(asset_instance["asset_id"])
        output_type = files_service.get_output_type(body.output_type_id)
        task_type = task_types_service.get_task_type(body.task_type_id)
        check_instance_files_access(asset_instance, temporal_entity_id)
        permissions_service.check_entities_belong_to_project(
            [temporal_entity_id], asset["project_id"]
        )

        next_revision_number = files_service.get_next_output_file_revision(
            asset["id"],
            output_type["id"],
            task_type["id"],
            body.name,
            asset_instance_id=asset_instance["id"],
            temporal_entity_id=temporal_entity_id,
        )

        return {"next_revision": next_revision_number}, 200


class LastEntityOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["LastEntityOutputFilesResource_get"])
    def get(self, entity_id):
        """
        Get last entity output files
        """
        args = self.get_args(
            [
                "output_type_id",
                "task_type_id",
                "representation",
                "file_status_id",
                "name",
            ],
        )

        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)

        return files_service.get_last_output_files_for_entity(
            entity["id"],
            output_type_id=args["output_type_id"],
            task_type_id=args["task_type_id"],
            representation=args["representation"],
            file_status_id=args["file_status_id"],
            name=args["name"],
        )


class LastInstanceOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["LastInstanceOutputFilesResource_get"])
    def get(self, asset_instance_id, temporal_entity_id):
        """
        Get last instance output files
        """
        args = self.get_args(
            [
                "output_type_id",
                "task_type_id",
                "representation",
                "file_status_id",
                "name",
            ],
        )

        asset_instance = breakdown_service.get_asset_instance(
            asset_instance_id
        )
        check_instance_files_access(asset_instance, temporal_entity_id)

        return files_service.get_last_output_files_for_instance(
            asset_instance["id"],
            temporal_entity_id,
            output_type_id=args["output_type_id"],
            task_type_id=args["task_type_id"],
            representation=args["representation"],
            file_status_id=args["file_status_id"],
            name=args["name"],
        )


class EntityOutputTypesResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["EntityOutputTypesResource_get"])
    def get(self, entity_id):
        """
        Get entity output types
        """
        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)
        return files_service.get_output_types_for_entity(entity_id)


class InstanceOutputTypesResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["InstanceOutputTypesResource_get"])
    def get(self, asset_instance_id, temporal_entity_id):
        """
        Get instance output types
        """
        asset_instance = breakdown_service.get_asset_instance(
            asset_instance_id
        )
        check_instance_files_access(asset_instance, temporal_entity_id)
        return files_service.get_output_types_for_instance(
            asset_instance_id, temporal_entity_id
        )


class EntityOutputTypeOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["EntityOutputTypeOutputFilesResource_get"])
    def get(self, entity_id, output_type_id):
        """
        Get entity output type files
        """
        representation = self.get_text_parameter("representation")

        entity = entities_service.get_entity(entity_id)
        files_service.get_output_type(output_type_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)
        output_files = (
            files_service.get_output_files_for_output_type_and_entity(
                entity_id, output_type_id, representation=representation
            )
        )

        return output_files


class InstanceOutputTypeOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["InstanceOutputTypeOutputFilesResource_get"])
    def get(self, asset_instance_id, temporal_entity_id, output_type_id):
        """
        Get instance output type files
        """
        representation = self.get_text_parameter("representation")

        asset_instance = breakdown_service.get_asset_instance(
            asset_instance_id
        )
        check_instance_files_access(asset_instance, temporal_entity_id)

        files_service.get_output_type(output_type_id)
        return (
            files_service.get_output_files_for_output_type_and_asset_instance(
                asset_instance_id,
                temporal_entity_id,
                output_type_id,
                representation=representation,
            )
        )


class ProjectOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectOutputFilesResource_get"])
    def get(self, project_id):
        """
        Get project output files
        """
        args = self.get_args(
            [
                "output_type_id",
                "task_type_id",
                "representation",
                "file_status_id",
                "name",
            ],
        )
        permissions_service.check_manager_project_access(project_id)

        return files_service.get_output_files_for_project(
            project_id,
            task_type_id=args["task_type_id"],
            output_type_id=args["output_type_id"],
            name=args["name"],
            representation=args["representation"],
            file_status_id=args["file_status_id"],
        )


class EntityOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["EntityOutputFilesResource_get"])
    def get(self, entity_id):
        """
        Get entity output files
        """
        args = self.get_args(
            [
                "output_type_id",
                "task_type_id",
                "representation",
                "file_status_id",
                "name",
            ],
        )

        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)

        return files_service.get_output_files_for_entity(
            entity["id"],
            task_type_id=args["task_type_id"],
            output_type_id=args["output_type_id"],
            name=args["name"],
            representation=args["representation"],
            file_status_id=args["file_status_id"],
        )


class InstanceOutputFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["InstanceOutputFilesResource_get"])
    def get(self, asset_instance_id):
        """
        Get instance output files
        """
        args = self.get_args(
            [
                "temporal_entity_id",
                "output_type_id",
                "task_type_id",
                "representation",
                "file_status_id",
                "name",
            ],
        )

        asset_instance = breakdown_service.get_asset_instance(
            asset_instance_id
        )
        check_instance_files_access(asset_instance, args["temporal_entity_id"])

        return files_service.get_output_files_for_instance(
            asset_instance["id"],
            temporal_entity_id=args["temporal_entity_id"],
            task_type_id=args["task_type_id"],
            output_type_id=args["output_type_id"],
            name=args["name"],
            representation=args["representation"],
            file_status_id=args["file_status_id"],
        )


class FileResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["FileResource_get"])
    def get(self, file_id):
        """
        Get file information
        """
        try:
            file_dict = files_service.get_working_file(file_id)
            task = tasks_service.get_task(file_dict["task_id"])
            project_id = task["project_id"]
            entity_id = task["entity_id"]
        except WorkingFileNotFoundException:
            file_dict = files_service.get_output_file(file_id)
            entity_id = file_dict["entity_id"]
            project_id = entities_service.get_entity(entity_id)["project_id"]

        permissions_service.check_project_access(project_id)
        permissions_service.check_file_download_access(entity_id)
        return file_dict


class EntityWorkingFilesResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["EntityWorkingFilesResource_get"])
    def get(self, entity_id):
        """
        Get entity working files
        """
        args = self.get_args(
            [
                "task_id",
                "name",
            ],
        )

        relations = self.get_relations()

        entity = entities_service.get_entity(entity_id)
        permissions_service.check_project_access(entity["project_id"])
        permissions_service.check_file_download_access(entity_id)

        return files_service.get_working_files_for_entity(
            entity_id,
            task_id=args["task_id"],
            name=args["name"],
            relations=relations,
        )


class GuessFromPathResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["GuessFromPathResource_post"])
    def post(self):
        """
        Guess file tree template
        """
        body = validation.validate_request_body(GuessFilePathSchema)
        permissions_service.check_project_access(body.project_id)

        return file_tree_service.guess_from_path(
            project_id=body.project_id,
            file_path=body.file_path,
            sep=body.sep,
        )
