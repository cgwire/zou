from itertools import chain, islice

from flask.views import MethodView
from flask_jwt_extended import jwt_required
from slugify import slugify

from zou.app.services import (
    metadata_descriptors_service,
    organisation_service,
    permissions_service,
    persons_service,
    projects_service,
    task_types_service,
)
from zou.app.utils import csv_utils, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class BaseCsvExport(MethodView):
    def __init__(self):
        MethodView.__init__(self)
        self.file_name = "export"

    def check_permissions(self):
        permissions.check_manager_permissions()
        return True

    def prepare_import(self):
        pass

    def build_rows(self, results):
        """
        Return the rows of a batch of results.
        """
        return [self.build_row(result) for result in results]

    @jwt_required()
    @swag_from(SPECS["BaseCsvExport_get"])
    def get(self):
        """
        Export csv
        """
        self.prepare_import()
        self.check_permissions()

        results = iter(self.build_query().yield_per(500))
        rows = chain.from_iterable(
            self.build_rows(batch)
            for batch in iter(lambda: list(islice(results, 500)), [])
        )
        # Run the query and build the first row before the response starts:
        # after the status is sent, an error can only cut the file.
        first_rows = [self.build_headers(), *islice(rows, 1)]
        return csv_utils.build_csv_stream_response(
            chain(first_rows, rows), file_name=self.file_name
        )


class EntityCsvExportMixin:
    """
    Make the columns that the asset, shot and edit exports share: the time
    spent, the metadata, and a status column and an assignees column for
    each task type. The subclass sets `entity_type` and `entity_headers`,
    and implements `get_data` and `build_entity_columns`.
    """

    entity_type = None
    entity_headers = []
    hours_by_day = None

    @jwt_required()
    def get(self, project_id):
        project = projects_service.get_project(project_id)
        self.check_permissions(project["id"])

        self.task_type_map = task_types_service.get_task_type_map()
        self.task_status_map = task_types_service.get_task_status_map()
        self.persons_map = persons_service.get_persons_map()

        csv_content = []
        results = self.get_data(project)
        metadata_infos = self.get_metadata_infos(project_id)
        validation_columns = self.get_validation_columns(results)
        headers = self.build_headers(metadata_infos, validation_columns)
        csv_content.append(headers)

        for result in results:
            result["project_name"] = project["name"]
            csv_content.append(
                self.build_row(result, metadata_infos, validation_columns)
            )

        file_name = f"{project['name']} {self.entity_type.lower()}s"
        return csv_utils.build_csv_response(csv_content, slugify(file_name))

    def check_permissions(self, project_id):
        permissions_service.check_project_access(project_id)
        permissions_service.block_access_to_vendor()

    def get_data(self, project):
        """
        Return the entities of the project with their tasks, in the order of
        the CSV rows.
        """
        raise NotImplementedError

    def build_entity_columns(self, result):
        raise NotImplementedError

    def build_headers(self, metadata_infos, validation_columns):
        metadata_headers = [name for (name, _, _) in metadata_infos]

        validation_assignations_columns = []
        for validation_column in validation_columns:
            validation_assignations_columns.append(validation_column)
            validation_assignations_columns.append("Assignations")

        return (
            self.entity_headers
            + metadata_headers
            + validation_assignations_columns
        )

    def build_row(self, result, metadata_infos, validation_columns):
        row = self.build_entity_columns(result)
        task_map = {}

        for task in result["tasks"]:
            task_status = self.task_status_map[task["task_status_id"]]
            task_type = self.task_type_map[task["task_type_id"]]
            task_map[task_type["name"]] = {}
            task_map[task_type["name"]]["short_name"] = task_status[
                "short_name"
            ]
            task_map[task_type["name"]]["assignees"] = ",".join(
                [
                    self.persons_map[person_id]["full_name"]
                    for person_id in task["assignees"]
                ]
            )

        result_data = result.get("data", {}) or {}
        for _, field_name, data_type in metadata_infos:
            result_metadata = result_data.get(field_name, "")
            if data_type == "boolean":
                # A script can store a real boolean or null.
                row.append(
                    "true"
                    if str(result_metadata).lower() == "true"
                    else "false"
                )
            else:
                row.append(result_metadata)

        for column in validation_columns:
            if column in task_map:
                row.append(task_map[column]["short_name"])
                row.append(task_map[column]["assignees"])
            else:
                row.append("")
                row.append("")

        return row

    def get_validation_columns(self, results):
        task_type_map = {}

        for result in results:
            for task in result["tasks"]:
                task_type = self.task_type_map[task["task_type_id"]]
                task_type_map[task_type["name"]] = {
                    "name": task_type["name"],
                    "priority": task_type["priority"],
                }

        validation_columns = [
            task_type["name"]
            for task_type in sorted(
                task_type_map.values(),
                key=lambda task_type: (
                    task_type["priority"],
                    task_type["name"],
                ),
            )
        ]

        return validation_columns

    def get_metadata_infos(self, project_id):
        descriptors = [
            descriptor
            for descriptor in metadata_descriptors_service.get_metadata_descriptors(
                project_id,
                *permissions_service.get_descriptor_visibility(
                    permissions.get_effective_role()
                ),
            )
            if descriptor["entity_type"] == self.entity_type
        ]

        columns = [
            (
                descriptor["name"],
                descriptor["field_name"],
                descriptor["data_type"],
            )
            for descriptor in descriptors
        ]

        return columns

    def get_hours_by_day(self):
        """
        Return the length of a day for the organisation. Read it only once
        for each export: the resource lives for one request.
        """
        if self.hours_by_day is None:
            organisation = organisation_service.get_organisation()
            self.hours_by_day = organisation["hours_by_day"] or 8
        return self.hours_by_day

    def get_time_spent(self, result):
        time_spent = 0
        for task in result["tasks"]:
            if task["duration"] is not None:
                time_spent += task["duration"]

        if time_spent > 0:
            time_spent = time_spent / self.get_hours_by_day() / 60.0

        return f"{time_spent:.2f}"
