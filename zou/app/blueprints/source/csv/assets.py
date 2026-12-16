from zou.app.blueprints.source.csv.base import (
    BaseCsvProjectImportResource,
    RowException,
)
from zou.app.services import (
    assets_service,
    entities_service,
    entity_types_service,
    index_service,
    persons_service,
    projects_service,
    shots_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class AssetsCsvImportResource(BaseCsvProjectImportResource):
    @swag_from(SPECS["AssetsCsvImportResource_post"])
    def post(self, project_id):
        """
        Import assets csv
        """
        return super().post(project_id)

    def prepare_import(self, project_id):
        self.project_id = project_id
        self.episodes = {}
        self.entity_types = {}
        self.descriptor_fields = self.get_descriptor_field_map(
            project_id, "Asset"
        )
        project = projects_service.get_project(project_id, relations=True)
        self.is_tv_show = projects_service.is_tv_show(project)
        if self.is_tv_show:
            episodes = shots_service.get_episodes_for_project(project_id)
            self.episodes = {
                episode["name"]: episode["id"] for episode in episodes
            }
        asset_type_ids_in_project = set(project["asset_types"])
        self.asset_types_in_project = {
            asset_type["name"].lower(): asset_type["id"]
            for asset_type in entity_types_service.get_asset_types()
            if asset_type["id"] in asset_type_ids_in_project
        }
        task_types = projects_service.get_project_task_types_raw(
            project_id, "Asset"
        )
        # Serialized: each row commit would expire the active records, and each
        # row would read them again from the database.
        self.task_types_in_project_for_assets = [
            task_type.serialize() for task_type in task_types
        ]
        self.task_type_ids_in_project_for_assets = [
            task_type["id"]
            for task_type in self.task_types_in_project_for_assets
        ]
        self.task_types_for_asset_type = {}
        self.task_statuses = {
            status["id"]: [status[n].lower() for n in ("name", "short_name")]
            for status in task_types_service.get_task_statuses()
        }
        self.current_user_id = persons_service.get_current_user()["id"]
        self.task_types_for_ready_for_map = {
            task_type.name: str(task_type.id)
            for task_type in projects_service.get_project_task_types_raw(
                project_id, "Shot"
            )
        }

    def create_missing_tasks(self, entity, tasks_map=None):
        """
        Create the workflow tasks that the entity does not have yet, each at
        the default status. Return a dict that maps each task type ID to its
        task. This function runs for every row, also for the rows with only
        empty task columns: the import must initialize exactly these tasks.
        """
        if tasks_map is None:
            tasks_map = {
                task["task_type_id"]: task
                for task in tasks_service.get_tasks_for_asset(
                    str(entity.id), relations=True
                )
            }
        entity_dict = entity.serialize()
        for task_type_id in self.get_task_types_for_asset_type(
            entity.entity_type_id
        ):
            if task_type_id not in tasks_map:
                task = tasks_service.create_task(
                    {"id": task_type_id}, entity_dict
                )
                if task is not None:
                    tasks_map[task_type_id] = task
        return tasks_map

    def create_and_update_tasks(
        self, tasks_update, entity, asset_creation=False
    ):
        """
        Create the workflow tasks of the entity. Then apply the statuses,
        comments and assignations of the row.
        """
        tasks_map = self.create_missing_tasks(
            entity, {} if asset_creation else None
        )

        for task_update in tasks_update:
            task_type_id = task_update["task_type_id"]
            if task_type_id not in tasks_map:
                # The column names a task type that is not in the workflow of
                # the asset type. A filled cell still creates its task.
                task = tasks_service.create_task(
                    task_types_service.get_task_type(task_type_id),
                    entity.serialize(),
                )
                if task is None:
                    continue
                tasks_map[task_type_id] = task
            task = tasks_map[task_type_id]
            self.apply_task_update(task, task_update)

    def import_row(self, row, project_id):
        asset_name = row["Name"]
        entity_type_name = row["Type"]
        if not (asset_name or "").strip():
            raise RowException("An asset name is required in the Name column")
        if entity_type_name is None or not entity_type_name.strip():
            # An empty cell would create an asset type named "" that every
            # later empty row would then reuse.
            raise RowException("An asset type is required in the Type column")
        # An empty cell reads as "" with DictReader: it means no episode,
        # not an episode named "".
        episode_name = (row.get("Episode") or "").strip() or None
        episode_id = None

        if self.is_tv_show:
            if episode_name not in [None, "MP"] + list(self.episodes.keys()):
                self.episodes[episode_name] = self.get_or_create_episode(
                    project_id, episode_name
                )["id"]
            episode_id = self.episodes.get(episode_name, None)
        elif episode_name is not None:
            raise RowException(
                "The Episode cell must be empty outside a TV show"
            )

        if self.asset_types_in_project:
            # If the list of asset types of the project is empty, the project
            # allows all types. Kitsu reads it the same way. A list that is not
            # empty is closed, thus the import never creates a type here: an
            # unknown name is a typo, not a new type. If a type exists but is
            # not in the list, the import adds it. Otherwise, the production
            # filters and the schedule would not show the imported assets.
            entity_type_id = self.asset_types_in_project.get(
                entity_type_name.lower()
            )
            if entity_type_id is None:
                asset_type = entity_types_service.find_asset_type_by_name(
                    entity_type_name
                )
                if asset_type is None:
                    raise RowException(
                        f"Asset type {entity_type_name} is not configured "
                        "for this project"
                    )
                entity_type_id = str(asset_type.id)
                projects_service.add_asset_type_setting(
                    project_id, entity_type_id
                )
                self.asset_types_in_project[entity_type_name.lower()] = (
                    entity_type_id
                )
        else:
            self.add_to_cache_if_absent(
                self.entity_types,
                entity_types_service.get_or_create_asset_type,
                entity_type_name,
            )
            entity_type_id = self.get_id_from_cache(
                self.entity_types, entity_type_name
            )

        asset_values = {
            "name": asset_name,
            "project_id": project_id,
            "entity_type_id": entity_type_id,
        }

        # The entity table is polymorphic. Without the type, the query could
        # find a sequence or an episode with the same name, and the update
        # would change its type.
        entity = entities_service.find_entity_raw(
            name=asset_values["name"],
            project_id=asset_values["project_id"],
            entity_type_id=entity_type_id,
        )

        asset_new_values = {}

        # A file without this column, as the CSV export makes, says nothing
        # about the episode of the asset.
        if "Episode" in row:
            asset_new_values["source_id"] = episode_id

        description = row.get("Description", None)
        if description is not None:
            asset_new_values["description"] = description

        data = {} if entity is None else entity.data

        resolution = row.get("Resolution", None)
        if resolution is not None:
            data = {**(data or {}), "resolution": resolution}

        asset_new_values["data"] = self.get_descriptor_values(row, data)

        ready_for = row.get("Ready for", None)
        if ready_for is not None:
            if ready_for == "":
                asset_new_values["ready_for"] = None
            else:
                try:
                    asset_new_values["ready_for"] = (
                        self.task_types_for_ready_for_map[ready_for]
                    )
                except KeyError:
                    raise RowException(f"Task type not found for {ready_for}")

        tasks_update = self.get_tasks_update(
            row, self.task_types_in_project_for_assets
        )

        if entity is None:
            asset = assets_service.create_asset(
                project_id,
                entity_type_id,
                asset_name,
                asset_new_values.get("description"),
                asset_new_values["data"],
                source_id=episode_id,
                created_by=self.current_user_id,
                ready_for=asset_new_values.get("ready_for"),
                index=False,
            )
            entity = entities_service.get_entity_raw(asset["id"])
            self.asset_ids_to_index.append(entity.id)

            self.create_and_update_tasks(
                tasks_update, entity, asset_creation=True
            )

        elif self.is_update:
            self.asset_ids_to_index.append(entity.id)
            assets_service.update_asset(
                str(entity.id),
                {**asset_values, **asset_new_values},
                index=False,
            )

            self.create_and_update_tasks(
                tasks_update, entity, asset_creation=False
            )

        else:
            # The import does not change the asset. But a re-import is the
            # documented way to repair a production with assets that do not
            # have their tasks.
            self.create_missing_tasks(entity)

        return entity.serialize()

    def run_import(self, file_path, project_id):
        self.asset_ids_to_index = []
        try:
            return super().run_import(file_path, project_id)
        finally:
            # Index at the end, so that each row does not wait for the indexer.
            # The rows committed before a failing row stay imported: the index
            # gets them too.
            index_service.index_assets(self.asset_ids_to_index)

    def get_task_types_for_asset_type(self, asset_type_id):
        """
        Return the IDs of the task types to create for the given asset type.
        These are the task types that the project enables. If the asset type
        has a workflow, keep only the task types of that workflow. The
        memoization is on the resource instance only. The result depends on the
        project of the import, and a cache key made from the arguments only
        cannot show it.
        """
        asset_type_id = str(asset_type_id)
        if asset_type_id not in self.task_types_for_asset_type:
            task_type_ids = self.task_type_ids_in_project_for_assets
            type_task_type_ids = projects_service.get_asset_type_workflow(
                self.project_id, asset_type_id
            )
            if len(type_task_type_ids) > 0:
                type_task_types_map = {
                    task_type_id: True for task_type_id in type_task_type_ids
                }
                task_type_ids = [
                    task_type_id
                    for task_type_id in task_type_ids
                    if task_type_id in type_task_types_map
                ]
            self.task_types_for_asset_type[asset_type_id] = task_type_ids
        return self.task_types_for_asset_type[asset_type_id]
