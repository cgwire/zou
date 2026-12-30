import os
import tempfile
from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app import db
from zou.app.models.entity import Entity
from zou.app.models.entity_type import EntityType
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.project import (
    ProjectAssetTypeLink,
    ProjectAssetTypeTaskTypeLink,
    ProjectTaskTypeLink,
)
from zou.app.models.task import Task
from zou.app.models.task_type import TaskType
from zou.app.services import (
    assets_service,
    entity_types_service,
    index_service,
    projects_service,
    shots_service,
    task_types_service,
)


class ImportCsvAssetsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_metadata_descriptor(entity_type="Asset")
        self.generate_fixture_task_type()

    def test_import_assets(self):
        task_types = self.link_asset_task_types_to_project()
        path = f"/import/csv/projects/{self.project.id}/assets"

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets.csv")
        )
        self.upload_file(path, file_path_fixture)

        entities = Entity.query.all()
        self.assertEqual(len(entities), 3)

        asset_types = entity_types_service.get_asset_types()
        self.assertEqual(len(asset_types), 2)

        tasks = Task.query.all()
        self.assertEqual(len(tasks), len(task_types) * len(entities))

        asset = Entity.get_by(name="Cassette Player")
        self.assertEqual(asset.data.get("contractor", None), "contractor 1")
        self.assertEqual(
            len(Task.query.filter_by(entity_id=asset.id).all()),
            len(task_types),
        )

        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_no_metadata.csv")
        )
        self.upload_file(f"{path}?update=true", file_path_fixture)

        entities = Entity.query.all()
        self.assertEqual(len(entities), 3)

        asset = Entity.get_by(name="Cassette Player")
        self.assertEqual(asset.data.get("contractor", None), "contractor 1")

    def link_asset_task_types_to_project(self):
        """
        Enable the three Asset task types of the fixtures on the project and
        return them, so that a CSV column can be named after each of them.
        """
        task_types = [
            self.task_type,
            self.task_type_concept,
            self.task_type_modeling,
        ]
        for task_type in task_types:
            db.session.add(
                ProjectTaskTypeLink(
                    project_id=self.project_id, task_type_id=task_type.id
                )
            )
        db.session.commit()
        return task_types

    def test_import_assets_initializes_empty_task_columns_to_default(self):
        task_types = self.link_asset_task_types_to_project()
        self.generate_fixture_task_status_wip()
        # The status list the importer matches columns against is memoized.
        task_types_service.clear_task_status_cache(
            str(self.task_status_wip.id)
        )
        default_status_id = task_types_service.get_default_task_status()["id"]

        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_task_statuses.csv")
        )
        self.upload_file(path, file_path_fixture)

        # Every asset gets one task per task type of the project, whether
        # its column was filled or left empty.
        for asset_name in ("Cassette Player", "Wood Stick"):
            asset = Entity.get_by(name=asset_name, project_id=self.project_id)
            tasks = {
                str(task.task_type_id): task
                for task in Task.query.filter_by(entity_id=asset.id).all()
            }
            self.assertEqual(len(tasks), len(task_types))
            for task_type in task_types:
                self.assertIn(str(task_type.id), tasks)

        # An empty column means "not started": the task must exist and hold
        # the default status, not be skipped.
        cassette = Entity.get_by(
            name="Cassette Player", project_id=self.project_id
        )
        for task in Task.query.filter_by(entity_id=cassette.id).all():
            self.assertEqual(str(task.task_status_id), default_status_id)

        # A filled column only overrides the status of its own task.
        stick = Entity.get_by(name="Wood Stick", project_id=self.project_id)
        statuses = {
            str(task.task_type_id): str(task.task_status_id)
            for task in Task.query.filter_by(entity_id=stick.id).all()
        }
        self.assertEqual(
            statuses[str(self.task_type.id)], str(self.task_status_wip.id)
        )
        self.assertEqual(
            statuses[str(self.task_type_concept.id)], default_status_id
        )
        self.assertEqual(
            statuses[str(self.task_type_modeling.id)], default_status_id
        )

    def test_import_assets_follows_the_project_workflow(self):
        self.link_asset_task_types_to_project()
        self.generate_fixture_task_status_wip()
        task_types_service.clear_task_status_cache(
            str(self.task_status_wip.id)
        )
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_task_statuses.csv")
        )
        asset_type = entity_types_service.get_or_create_asset_type("Prop")
        db.session.add(
            ProjectAssetTypeLink(
                project_id=self.project_id, asset_type_id=asset_type["id"]
            )
        )
        db.session.add(
            ProjectAssetTypeTaskTypeLink(
                project_id=self.project_id,
                asset_type_id=asset_type["id"],
                task_type_id=self.task_type_modeling.id,
            )
        )
        db.session.commit()
        self.upload_file(path, file_path_fixture)

        asset = Entity.get_by(
            name="Cassette Player", project_id=self.project_id
        )
        tasks = Task.query.filter_by(entity_id=asset.id).all()
        self.assertEqual(
            [task.task_type_id for task in tasks],
            [self.task_type_modeling.id],
        )

    def test_import_assets_creates_tasks_of_rows_before_a_failing_one(self):
        task_types = self.link_asset_task_types_to_project()
        default_status_id = task_types_service.get_default_task_status()["id"]

        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_broken_task_status.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertEqual(error["imported_rows"], 2)

        # Rows are committed one by one, so the two valid assets remain.
        # Their tasks must remain too: they used to be created only after
        # the whole file had been read, and were lost with the failing row.
        entities = Entity.query.all()
        self.assertEqual(len(entities), 2)
        for asset in entities:
            tasks = Task.query.filter_by(entity_id=asset.id).all()
            self.assertEqual(len(tasks), len(task_types))
            for task in tasks:
                self.assertEqual(str(task.task_status_id), default_status_id)

    def test_import_assets_repairs_missing_tasks_without_update(self):
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_no_metadata.csv")
        )
        self.upload_file(path, file_path_fixture)
        self.assertEqual(len(Task.query.all()), 0)

        # Task types enabled after a first import: re-importing the same
        # file backfills the missing tasks, even without update=true.
        task_types = self.link_asset_task_types_to_project()
        self.upload_file(path, file_path_fixture)

        entities = Entity.query.all()
        self.assertEqual(len(entities), 3)
        self.assertEqual(
            len(Task.query.all()), len(task_types) * len(entities)
        )

    def test_import_assets_task_type_without_for_entity(self):
        # for_entity was added nullable in 2018 and only ever backfilled for
        # shots, so long lived databases still hold asset task types reading
        # NULL. They must not be dropped from the import.
        legacy_task_type = TaskType.create(
            name="Legacy",
            short_name="lgc",
            department_id=self.department.id,
        )
        # The column default only applies on insert, so this really stores
        # NULL, as a database migrated from before 2018 would hold.
        legacy_task_type.for_entity = None
        db.session.add(
            ProjectTaskTypeLink(
                project_id=self.project_id, task_type_id=legacy_task_type.id
            )
        )
        db.session.commit()

        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_no_metadata.csv")
        )
        self.upload_file(path, file_path_fixture)

        self.assertEqual(len(Entity.query.all()), 3)
        tasks = Task.query.filter_by(task_type_id=legacy_task_type.id).all()
        self.assertEqual(len(tasks), 3)

    def test_import_assets_does_not_retype_a_sequence_of_the_same_name(self):
        """
        The entity table holds assets, shots, sequences and episodes. The
        lookup used to match on name and project only, so a sequence named
        like an incoming asset was taken for it and turned into a Prop.
        """
        sequence = self.generate_fixture_sequence("Cassette Player")
        sequence_type_id = str(sequence.entity_type_id)
        path = f"/import/csv/projects/{self.project.id}/assets?update=true"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets.csv")
        )
        self.upload_file(path, file_path_fixture)

        sequence = Entity.get(sequence.id)
        self.assertEqual(str(sequence.entity_type_id), sequence_type_id)
        assets = assets_service.get_assets({"project_id": self.project.id})
        self.assertEqual(
            sorted(asset["name"] for asset in assets),
            ["Cassette Player", "Victor", "Wood Stick"],
        )

    def test_import_assets_empty_episode_cell_means_no_episode(self):
        # DictReader reads an empty cell as "", which used to create an
        # episode named "" that every later empty row was attached to.
        self.project.update({"production_type": "tvshow"})
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_empty_episode.csv")
        )
        self.upload_file(path, file_path_fixture)

        episodes = shots_service.get_episodes({"project_id": self.project.id})
        self.assertEqual([episode["name"] for episode in episodes], ["E01"])
        assets = {
            asset["name"]: asset
            for asset in assets_service.get_assets(
                {"project_id": self.project.id}
            )
        }
        self.assertEqual(
            assets["Cassette Player"]["source_id"], episodes[0]["id"]
        )
        self.assertIsNone(assets["Wood Stick"]["source_id"])

    def test_import_assets_without_episode_column_keeps_the_episode(self):
        self.project.update({"production_type": "tvshow"})
        path = f"/import/csv/projects/{self.project.id}/assets"
        self.upload_csv(path, "assets_empty_episode")
        asset = Entity.get_by(name="Cassette Player")
        episode_id = asset.source_id
        self.assertIsNotNone(episode_id)

        type_name = EntityType.get(asset.entity_type_id).name
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(
                "Type,Name,Description\n" f"{type_name},Cassette Player,New\n"
            )
            file.flush()
            self.upload_file(f"{path}?update=true", file.name)
        asset = Entity.get_by(name="Cassette Player")
        self.assertEqual(asset.description, "New")
        self.assertEqual(asset.source_id, episode_id)

    def test_import_assets_reads_a_name_in_its_episode(self):
        """
        Two episodes can each have an asset with the same name: an update of
        one took the other and moved it.
        """
        self.project.update({"production_type": "tvshow"})
        path = f"/import/csv/projects/{self.project.id}/assets?update=true"
        for descriptions in [("one", "two", "main"), ("1", "2", "3")]:
            with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
                file.write("Episode,Type,Name,Description\n")
                for episode, description in zip(
                    ("E01", "E02", "MP"), descriptions
                ):
                    file.write(f"{episode},Props,Lamp,{description}\n")
                file.flush()
                self.upload_file(path, file.name)
            episodes = {
                episode["id"]: episode["name"]
                for episode in shots_service.get_episodes(
                    {"project_id": self.project.id}
                )
            }
            self.assertEqual(
                {
                    episodes.get(str(asset.source_id), "MP"): asset.description
                    for asset in Entity.get_all_by(name="Lamp")
                },
                dict(zip(("E01", "E02", "MP"), descriptions)),
            )
            self.assertEqual(len(Entity.get_all_by(name="Lamp")), 3)

    def generate_person_descriptor(self):
        self.generate_fixture_person()
        MetadataDescriptor.create(
            project_id=self.project.id,
            name="Reviewer",
            data_type="person",
            field_name="reviewer",
            entity_type="Asset",
        )

    def test_import_assets_person_metadata(self):
        self.generate_person_descriptor()
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_person_metadata.csv")
        )
        self.upload_file(path, file_path_fixture)

        # One row matches by full name, the other by email: both must
        # resolve to the person id, not store the raw cell.
        entities = Entity.query.all()
        self.assertEqual(len(entities), 2)
        for asset in entities:
            self.assertEqual(asset.data.get("reviewer"), str(self.person.id))

    def test_import_assets_person_metadata_unknown(self):
        self.generate_person_descriptor()
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_person_metadata_unknown.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertIn("Person not found", error["message"])
        self.assertEqual(Entity.query.all(), [])

    def test_import_assets_with_non_comma_delimiter(self):
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_other_delimiter.csv")
        )
        self.upload_file(path, file_path_fixture)
        entities = Entity.query.all()
        self.assertEqual(len(entities), 3)

    def test_import_assets_empty_lines(self):
        # With empty lines. It should work
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_broken_01.csv")
        )
        self.upload_file(path, file_path_fixture)
        entities = Entity.query.all()
        self.assertEqual(len(entities), 3)

    def test_import_assets_missing_columns(self):
        # With missing columns on a given line. It should not work.
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_broken_02.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertEqual(error["message"], "Could not determine delimiter")
        entities = Entity.query.all()
        self.assertEqual(entities, [])

    def test_import_assets_missing_header(self):
        # With missing columns on a given line. It should not work.
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_broken_03.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        # The header is file line 1, so the first data row is line 2.
        self.assertEqual(error["line_number"], 2)
        entities = Entity.query.all()
        self.assertEqual(entities, [])

    def test_import_assets_empty_type(self):
        # An empty Type cell used to create an asset type named "", which
        # every later row with an empty cell then reused.
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_empty_type.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertIn("asset type is required", error["message"])
        self.assertEqual(error["line_number"], 3)
        self.assertEqual(error["imported_rows"], 1)
        self.assertIsNone(EntityType.get_by(name=""))

    def test_import_assets_empty_name(self):
        path = f"/import/csv/projects/{self.project.id}/assets"
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write("Type,Name\nProps, \n")
            file.flush()
            error = self.upload_file(path, file.name, 400)
        self.assertIn("asset name is required", error["message"])
        self.assertEqual(assets_service.get_assets(), [])

    def test_import_assets_type_not_configured_for_project(self):
        # A project with a configured asset type list never gets a new
        # type from an import: an unknown name is a typo, not a type.
        self.generate_fixture_asset_types()
        projects_service.add_asset_type_setting(
            self.project_id, self.asset_type_character.id
        )
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertIn("not configured for this project", error["message"])
        self.assertEqual(error["line_number"], 2)
        self.assertEqual(error["imported_rows"], 0)
        self.assertIsNone(EntityType.get_by(name="Prop"))
        self.assertEqual(Entity.query.all(), [])

    def test_import_assets_type_case_insensitive(self):
        # The asset type creation route refuses a name already taken in
        # another case, so the import must reuse Prop for a prop cell
        # instead of creating a duplicate the UI could never create.
        asset_type = EntityType.create(name="Prop")
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_lowercase_type.csv")
        )
        self.upload_file(path, file_path_fixture)
        self.assertIsNone(EntityType.query.filter_by(name="prop").first())
        asset = Entity.query.one()
        self.assertEqual(asset.entity_type_id, asset_type.id)

    def test_import_assets_temporal_type(self):
        # Shots and sequences share the entity type table with asset
        # types: a row typed Shot used to create an entity that no asset
        # list would ever show.
        self.generate_fixture_asset_type()
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_shot_type.csv")
        )
        error = self.upload_file(path, file_path_fixture, 400)
        self.assertIn("not an asset type", error["message"])
        self.assertEqual(Entity.query.all(), [])

    def test_import_assets_type_added_to_project(self):
        # A type that exists but is missing from the project list is added
        # to it: the imported assets would otherwise be absent from the
        # production filters and from the schedule.
        self.generate_fixture_asset_types()
        projects_service.add_asset_type_setting(
            self.project_id, self.asset_type_character.id
        )
        asset_type = EntityType.create(name="Prop")
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets.csv")
        )
        self.upload_file(path, file_path_fixture)
        self.assertEqual(len(Entity.query.all()), 3)
        self.assertIsNotNone(
            ProjectAssetTypeLink.query.filter_by(
                project_id=self.project_id, asset_type_id=asset_type.id
            ).first()
        )

    def test_import_assets_indexes_them_in_one_call(self):
        # Waiting on the indexer for every row made a large import last
        # longer than Kitsu waited for its answer.
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets.csv")
        )
        with patch.object(index_service, "index_asset") as index_asset:
            with patch.object(
                index_service, "remove_asset_index"
            ) as remove_asset_index:
                with patch.object(
                    index_service, "index_assets"
                ) as index_assets:
                    self.upload_file(path, file_path_fixture)
                    self.upload_file(f"{path}?update=true", file_path_fixture)

        index_asset.assert_not_called()
        remove_asset_index.assert_not_called()
        asset_ids = {str(asset.id) for asset in Entity.query.all()}
        self.assertEqual(index_assets.call_count, 2)
        for call in index_assets.call_args_list:
            self.assertEqual({str(id) for id in call.args[0]}, asset_ids)

    def test_import_assets_indexes_the_rows_imported_before_a_failure(self):
        self.link_asset_task_types_to_project()
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_broken_task_status.csv")
        )
        with patch.object(index_service, "index_assets") as index_assets:
            self.upload_file(path, file_path_fixture, 400)

        asset_ids = {str(asset.id) for asset in Entity.query.all()}
        self.assertEqual(len(asset_ids), 2)
        index_assets.assert_called_once()
        self.assertEqual(
            {str(id) for id in index_assets.call_args.args[0]}, asset_ids
        )

    def test_import_assets_refuses_an_episode_outside_a_tv_show(self):
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_empty_episode.csv")
        )
        result = self.upload_file(path, file_path_fixture, 400)

        self.assertEqual(result["line_number"], 2)
        self.assertEqual(
            result["message"],
            "The Episode cell must be empty outside a TV show",
        )
        self.assertEqual(Entity.query.all(), [])

    def test_a_missing_episode_gets_its_tasks(self):
        self.project.update({"production_type": "tvshow"})
        task_type = TaskType.create(
            name="Script",
            short_name="sc",
            color="#FFFFFF",
            for_entity="Episode",
        )
        projects_service.add_task_type_setting(self.project.id, task_type.id)
        path = f"/import/csv/projects/{self.project.id}/assets"
        file_path_fixture = self.get_fixture_file_path(
            os.path.join("csv", "assets_empty_episode.csv")
        )
        self.upload_file(path, file_path_fixture)

        (episode,) = shots_service.get_episodes(
            {"project_id": self.project.id}
        )
        self.assertEqual(
            [
                (str(task.entity_id), task.task_type_id)
                for task in Task.query.all()
            ],
            [(episode["id"], task_type.id)],
        )

    def import_assets(self, content, update=False, code=201):
        path = f"/import/csv/projects/{self.project.id}/assets"
        if update:
            path = f"{path}?update=true"
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
            file.write(content)
            file.flush()
            return self.upload_file(path, file.name, code)

    def get_priorities(self, asset_name):
        """
        Return the priority of each task of the asset, by task type name.
        """
        asset = Entity.get_by(name=asset_name, project_id=self.project_id)
        return {
            TaskType.get(task.task_type_id).name: task.priority
            for task in Task.get_all_by(entity_id=asset.id)
        }

    def test_a_copied_line_gives_its_priority_to_the_new_asset_only(self):
        """
        The line of an asset copied under another name, in a file that still
        holds the asset: without update, only the copy reads its priority.
        """
        self.link_asset_task_types_to_project()
        self.import_assets("Type,Name,Modeling priority\nProp,Lamp,1\n")
        self.import_assets(
            "Type,Name,Modeling priority\nProp,Lamp,3\nProp,Lamp copy,3\n"
        )

        self.assertEqual(
            self.get_priorities("Lamp"),
            {"Shaders": 0, "Concept": 0, "Modeling": 1},
        )
        self.assertEqual(
            self.get_priorities("Lamp copy"),
            {"Shaders": 0, "Concept": 0, "Modeling": 3},
        )

    def test_an_update_changes_the_priority_of_an_existing_asset(self):
        self.link_asset_task_types_to_project()
        self.import_assets("Type,Name\nProp,Lamp\n")
        for priority in (2, 0):
            self.import_assets(
                f"Type,Name,Modeling priority\nProp,Lamp,{priority}\n",
                update=True,
            )
            self.assertEqual(
                self.get_priorities("Lamp"),
                {"Shaders": 0, "Concept": 0, "Modeling": priority},
            )

    def test_a_priority_alone_creates_no_task_out_of_the_workflow(self):
        self.link_asset_task_types_to_project()
        self.generate_fixture_task_status_wip()
        asset_type = entity_types_service.get_or_create_asset_type("Prop")
        db.session.add(
            ProjectAssetTypeLink(
                project_id=self.project_id, asset_type_id=asset_type["id"]
            )
        )
        db.session.add(
            ProjectAssetTypeTaskTypeLink(
                project_id=self.project_id,
                asset_type_id=asset_type["id"],
                task_type_id=self.task_type_modeling.id,
            )
        )
        db.session.commit()

        content = (
            "Type,Name,Modeling priority,Concept,Concept priority\n"
            "Prop,Lamp,1,,2\n"
            "Prop,Chair,1,wip,2\n"
        )
        for update in (False, True):
            self.import_assets(content, update=update)
            self.assertEqual(self.get_priorities("Lamp"), {"Modeling": 1})
            self.assertEqual(
                self.get_priorities("Chair"), {"Modeling": 1, "Concept": 2}
            )

    def test_a_wrong_priority_is_refused_on_an_existing_asset(self):
        # As a wrong status is: the import reads the full line of an asset
        # that exists, also without update.
        self.link_asset_task_types_to_project()
        self.import_assets("Type,Name\nProp,Lamp\n")
        error = self.import_assets(
            "Type,Name,Modeling priority\nProp,Lamp,High\n", code=400
        )

        self.assertEqual(error["line_number"], 2)
        self.assertIn("'Modeling priority': 'High'", error["message"])
