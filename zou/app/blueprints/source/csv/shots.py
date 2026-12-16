from zou.app.blueprints.source.csv.base import RowException
from zou.app.blueprints.source.csv.entities import (
    BaseCsvEntityImportResource,
)
from zou.app.services import (
    entities_service,
    entity_types_service,
    index_service,
    shots_service,
)
from zou.app.services.tasks_service import get_tasks_for_shot
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class ShotsCsvImportResource(BaseCsvEntityImportResource):
    """
    The base gives the preparation and the task changes. A shot also has a
    sequence, created on the fly, and frame fields.
    """

    entity_type_name = "Shot"

    @swag_from(SPECS["ShotsCsvImportResource_post"])
    def post(self, project_id):
        """
        Import shots csv
        """
        return super().post(project_id)

    def get_entity_type(self):
        return entity_types_service.get_shot_type()

    def get_tasks(self, entity_id):
        return get_tasks_for_shot(entity_id, relations=True)

    def prepare_import(self, project_id):
        super().prepare_import(project_id)
        self.sequences = {}

    def import_row(self, row, project_id):
        # An empty cell would create a sequence or a shot named "", from a
        # spreadsheet total row for instance.
        required_columns = ["Sequence", "Name"]
        if self.is_tv_show:
            required_columns.insert(0, "Episode")
        for column in required_columns:
            if not (row[column] or "").strip():
                raise RowException(f"{column} cannot be empty")

        episode_name = row["Episode"] if self.is_tv_show else None
        sequence_name = row["Sequence"]
        shot_name = row["Name"]

        sequence_key = (episode_name, sequence_name)
        if sequence_key not in self.sequences:
            episode_id = None
            if self.is_tv_show:
                episode_id = self.get_episode_id(episode_name, project_id)
            self.sequences[sequence_key] = shots_service.create_sequence(
                project_id,
                episode_id,
                sequence_name,
                created_by=self.current_user_id,
            )
        sequence_id = self.sequences[sequence_key]["id"]

        shot_values = {
            "name": shot_name,
            "project_id": project_id,
            "parent_id": sequence_id,
            "entity_type_id": self.entity_type_id,
        }

        entity = entities_service.find_entity_raw(**shot_values)

        shot_new_values = {}

        description = row.get("Description", None)
        if description is not None:
            shot_new_values["description"] = description

        nb_frames = row.get("Nb Frames", None) or row.get("Frames", None)
        if nb_frames is not None and nb_frames != "":
            try:
                shot_new_values["nb_frames"] = int(nb_frames)
            except (ValueError, TypeError):
                raise RowException(
                    f"nb_frames must be an integer, got '{nb_frames}'"
                )

        if entity is None or not entity.data:
            shot_new_values["data"] = {}
        else:
            shot_new_values["data"] = entity.data.copy()

        frame_in = row.get("Frame In", None) or row.get("In", None)
        if frame_in is not None and frame_in != "":
            try:
                shot_new_values["data"]["frame_in"] = int(frame_in)
            except (ValueError, TypeError):
                raise RowException(
                    f"frame_in must be an integer, got '{frame_in}'"
                )

        frame_out = row.get("Frame Out", None) or row.get("Out", None)
        if frame_out is not None and frame_out != "":
            try:
                shot_new_values["data"]["frame_out"] = int(frame_out)
            except (ValueError, TypeError):
                raise RowException(
                    f"frame_out must be an integer, got '{frame_out}'"
                )

        # If the CSV does not give the frame count, compute it from the
        # imported frame range.
        if "nb_frames" not in shot_new_values:
            try:
                frame_in_value = int(shot_new_values["data"]["frame_in"])
                frame_out_value = int(shot_new_values["data"]["frame_out"])
                if frame_out_value > frame_in_value:
                    shot_new_values["nb_frames"] = (
                        frame_out_value - frame_in_value + 1
                    )
            except (KeyError, TypeError, ValueError):
                pass

        fps = row.get("FPS", None)
        if fps is not None:
            shot_new_values["data"]["fps"] = fps

        resolution = row.get("Resolution", None)
        if resolution is not None:
            shot_new_values["data"]["resolution"] = resolution

        shot_new_values["data"] = self.get_descriptor_values(
            row, shot_new_values["data"]
        )

        tasks_update = self.get_tasks_update(row, self.task_types)

        if entity is None:
            shot = shots_service.create_shot(
                project_id,
                sequence_id,
                shot_name,
                data=shot_new_values.get("data"),
                nb_frames=shot_new_values.get("nb_frames", 0),
                description=shot_new_values.get("description"),
                created_by=self.current_user_id,
                index=False,
            )
            entity = entities_service.get_entity_raw(shot["id"])
            self.shot_ids_to_index.append(entity.id)

            self.create_and_update_tasks(tasks_update, entity, creation=True)

        elif self.is_update:
            shots_service.update_shot(
                str(entity.id), shot_new_values, index=False
            )
            self.shot_ids_to_index.append(entity.id)

            self.create_and_update_tasks(tasks_update, entity)

        return entity.serialize()

    def run_import(self, file_path, project_id):
        self.shot_ids_to_index = []
        try:
            return super().run_import(file_path, project_id)
        finally:
            # Index at the end, so that each row does not wait for the indexer.
            # The index also gets the rows committed before a failing row.
            index_service.index_shots(self.shot_ids_to_index)
