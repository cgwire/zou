from tests.base import ApiDBTestCase
from zou.app.models.output_file import OutputFile
from zou.app.models.output_type import OutputType
from zou.app.services import (
    files_service,
    projects_service,
)


class OutputFileTestCase(ApiDBTestCase):
    """
    One asset with a task and a working file to publish from, plus the
    helpers that build outputs. Holds no test of its own.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_task_type()
        self.generate_fixture_person()
        self.generate_fixture_task()
        self.generate_fixture_shot_task()
        self.generate_fixture_working_file()

        self.task_id = str(self.task.id)
        self.tx_type_id = str(
            files_service.get_or_create_output_type("Texture", "tx")["id"]
        )
        self.cache_type_id = str(
            files_service.get_or_create_output_type("Cache", "cch")["id"]
        )
        self.render_id = str(
            files_service.get_or_create_output_type("Render", "rdr")["id"]
        )
        self.maxDiff = None
        self.task_id = self.task.id
        self.person_id = str(self.person.id)
        self.working_file_id = str(self.working_file.id)
        self.asset_id = str(self.asset.id)
        self.task_type_id = str(self.task_type.id)

    def new_output(self, data, code=201):
        return self.post(
            f"data/entities/{self.asset_id}/output-files/new", data, code
        )

    def generate_output_files(self):
        geometry = self.generate_fixture_output_type()
        self.geometry_id = str(geometry.id)
        cache = OutputType.get(self.cache_type_id)
        texture = OutputType.get(self.tx_type_id)
        render = OutputType.get(self.render_id)

        self.generate_fixture_output_file(geometry, 1)
        self.generate_fixture_output_file(geometry, 2)
        self.generate_fixture_output_file(geometry, 3)
        self.generate_fixture_output_file(geometry, 4)
        self.output_file_geometry = self.generate_fixture_output_file(
            geometry, 5
        )
        self.generate_fixture_output_file(cache, 1)
        self.generate_fixture_output_file(cache, 2)
        self.output_file_cache = self.generate_fixture_output_file(cache, 3)
        self.output_file_texture = self.generate_fixture_output_file(
            texture, 1
        )

        self.generate_fixture_output_file(render, 1)
        self.output_file_render_1 = self.generate_fixture_output_file(
            render, 2
        )
        self.output_file_render_2 = self.generate_fixture_output_file(
            render, 1, "variant-1"
        )

    def log_in_team_member(self, role=None, task_id=None):
        from zou.app.services import projects_service, tasks_service

        person_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project.id, person_id, role)
        if task_id is not None:
            tasks_service.assign_task(task_id, person_id)
        self.log_in_cg_artist()
        return person_id


class NewOutputFileTestCase(OutputFileTestCase):
    """
    Publishing an output on an entity. The revision is chosen for the
    caller unless it forces one, and asking twice for the same one
    is refused.
    """

    folder = (
        "/simple/productions/export/cosmos_landromat/assets/props/tree/"
        "shaders/texture"
    )
    stem = "cosmos_landromat_props_tree_shaders_texture"

    def publish(self, code=201, **overrides):
        """
        Publish an output from the working file, overriding any part of the
        payload the case cares about.
        """
        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.tx_type_id,
            "task_type_id": self.task_type_id,
            "working_file_id": self.working_file_id,
            **overrides,
        }
        # None means "leave this out", which is how a case publishes with no
        # source file at all.
        return self.new_output(
            {key: value for key, value in data.items() if value is not None},
            code,
        )

    def test_a_project_without_file_tree_publishes_nothing(self):
        self.project.update({"file_tree": None})
        projects_service.clear_project_cache(str(self.project.id))
        count = OutputFile.query.count()
        self.publish(400)
        self.assertEqual(OutputFile.query.count(), count)

    def test_publishing_twice_takes_the_next_revision(self):
        """
        The revision is chosen for the caller, and the file name carries it.
        Publishing the same name again moves to the next one rather than
        refusing or overwriting.
        """
        first = self.publish()
        second = self.publish()

        self.assertEqual(
            [first["file_name"], second["file_name"]],
            [f"{self.stem}_main_v001", f"{self.stem}_main_v002"],
        )
        for revision, published in [(1, first), (2, second)]:
            self.assertEqual(published["folder_path"], self.folder)
            output_file = self.get(f"/data/output-files/{published['id']}")
            self.assertEqual(output_file["revision"], revision)
            self.assertEqual(
                output_file["comment"], "test working file publish"
            )
            self.assertEqual(
                output_file["source_file_id"], self.working_file_id
            )

    def test_the_payload_extras_shape_the_published_path(self):
        """
        Extension, forced name and element count all reach the path the
        publish returns. Publishing without a source file changes nothing
        about it.
        """
        # Each case publishes under its own name: two publishes of the
        # same name would be revision 1 then revision 2, and the paths below
        # all say v001.
        cases = {
            "an extension": (
                {"extension": ".tx"},
                {"extension": ".tx"},
                f"{self.folder}/{self.stem}_main_v001.tx",
            ),
            "no source file": (
                {
                    "extension": ".tx",
                    "name": "nosource",
                    "working_file_id": None,
                },
                {"extension": ".tx", "source_file_id": None},
                f"{self.folder}/{self.stem}_nosource_v001.tx",
            ),
            "a forced name": (
                {"extension": ".tx", "name": "special"},
                {"extension": ".tx"},
                f"{self.folder}/{self.stem}_special_v001.tx",
            ),
            "an element count": (
                {"extension": ".jpg", "nb_elements": 50, "name": "sequence"},
                {"extension": ".jpg", "nb_elements": 50},
                f"{self.folder}/{self.stem}_sequence_v001_[1-50].jpg",
            ),
        }
        for reason, (overrides, expected, path) in cases.items():
            with self.subTest(reason=reason):
                result = self.publish(**overrides)
                output_file = self.get(f"/data/output-files/{result['id']}")
                for key, value in expected.items():
                    self.assertEqual(output_file[key], value)
                self.assertEqual(output_file["path"], path)

    def test_new_output_revision_forced(self):
        result = self.publish(revision=66)

        self.assertEqual(
            result["file_name"],
            "cosmos_landromat_props_tree_shaders_texture_main_v066",
        )

        output_file_id = result["id"]
        output_file = self.get(f"/data/output-files/{output_file_id}")
        self.assertEqual(output_file["revision"], 66)

    def test_the_working_file_belongs_to_the_entity(self):
        self.generate_fixture_shot_working_file()
        self.publish(400, working_file_id=str(self.working_file.id))

    def test_get_output_files_of_an_asset_instance(self):
        # The resource read its filters through ArgsMixin without
        # inheriting it: the route answered 500.
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        result = self.get(
            f"/data/asset-instances/{self.asset_instance.id}/output-files"
        )
        self.assertEqual(result, [])

    def test_new_output_wrong_data(self):
        data = {"comment_wrong": "test file publish"}
        self.new_output(data, 400)

    def test_create_same_output_file(self):
        self.publish(revision=66)
        self.publish(revision=66, code=400)

    def test_get_next_revision(self):
        self.generate_fixture_output_type()
        self.generate_fixture_output_file()
        result = self.post(
            f"/data/entities/{self.asset.id}/output-files/next-revision",
            {
                "output_type_id": self.output_type.id,
                "task_type_id": self.task_type_id,
            },
            200,
        )
        self.assertEqual(result["next_revision"], 2)

    def test_get_next_revision_with_name(self):
        self.generate_fixture_output_type()
        self.generate_fixture_output_file(revision=5, name="other-output")
        result = self.post(
            f"/data/entities/{self.asset.id}/output-files/next-revision",
            {
                "name": "other-output",
                "output_type_id": self.output_type.id,
                "task_type_id": self.task_type_id,
            },
            200,
        )
        self.assertEqual(result["next_revision"], 6)

    def test_get_next_revision_wrong_data(self):
        self.generate_fixture_output_type()
        self.post(
            "/data/entities/unknown/output-files/next-revision",
            {
                "name": "main",
                "output_type_id": self.output_type.id,
                "task_type_id": self.task_type_id,
            },
            404,
        )

    def test_get_next_revision_with_empty_revision(self):
        self.generate_fixture_output_type()
        result = self.post(
            f"/data/entities/{self.asset.id}/output-files/next-revision",
            {
                "name": "main",
                "output_type_id": self.output_type.id,
                "task_type_id": self.task_type_id,
            },
            200,
        )
        self.assertEqual(result["next_revision"], 1)

    def test_a_client_publishes_no_output_file(self):
        self.log_in_team_member("client", task_id=self.task_id)
        self.publish(403)

    def test_a_vendor_publishes_the_output_file_of_their_entity(self):
        self.log_in_team_member("vendor", task_id=self.task_id)
        self.publish()

    def test_a_vendor_publishes_no_output_file_of_another_entity(self):
        self.log_in_team_member("vendor", task_id=self.shot_task.id)
        self.publish(403)

    def test_an_artist_publishes_as_themselves(self):
        artist_id = self.log_in_team_member()
        self.assertEqual(self.publish()["person_id"], artist_id)

    def test_a_manager_of_the_project_publishes_for_someone_else(self):
        self.log_in_team_member("manager")
        self.assertEqual(self.publish()["person_id"], self.person_id)


class AssetInstanceOutputFileTestCase(OutputFileTestCase):
    """
    The same publishing, for an asset instance rather than an entity.
    An instance carries its own revision count, per temporal entity
    it is placed in.
    """

    def test_a_project_without_file_tree_publishes_nothing(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.project.update({"file_tree": None})
        projects_service.clear_project_cache(str(self.project.id))
        self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{self.shot.id}/output-files/new",
            {
                "output_type_id": self.cache_type_id,
                "task_type_id": self.task_type_animation.id,
                "working_file_id": self.working_file_id,
            },
            400,
        )
        self.assertEqual(OutputFile.query.count(), 0)

    def test_new_instance_output(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.cache_type_id,
            "task_type_id": self.task_type_animation.id,
            "working_file_id": self.working_file_id,
            "representation": "abc",
        }
        result = self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/{self.shot.id}/output-files/new",
            data,
        )

        self.assertEqual(
            result["folder_path"],
            "/simple/productions/export/cosmos_landromat/shot/s01/p01/"
            "animation/cache/props/tree/instance_0001/abc",
        )
        self.assertEqual(
            result["file_name"],
            "cosmos_landromat_s01_p01_animation_cache_main_tree_" "0001_v001",
        )
        self.assertEqual(
            result["path"],
            "/simple/productions/export/cosmos_landromat/shot/s01/p01/"
            "animation/cache/props/tree/instance_0001/abc/cosmos_landromat_s01_"
            "p01_animation_cache_main_tree_0001_v001",
        )

        output_file_id = result["id"]
        output_file = self.get(f"/data/output-files/{output_file_id}")

        self.assertEqual(output_file["comment"], data["comment"])
        self.assertEqual(output_file["revision"], 1)
        self.assertEqual(output_file["source_file_id"], self.working_file_id)

    def test_new_instance_output_names_its_frame_range(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        result = self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{self.shot.id}/output-files/new",
            {
                "output_type_id": self.cache_type_id,
                "task_type_id": self.task_type_animation.id,
                "working_file_id": self.working_file_id,
                "nb_elements": 50,
            },
        )
        self.assertTrue(result["file_name"].endswith("_v001_[1-50]"))
        self.assertTrue(result["path"].endswith("_v001_[1-50]"))

    def test_get_next_instance_revision(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.task_type_animation_id = self.task_type_animation.id
        asset_instance_id = self.asset_instance.id
        shot_id = self.shot.id

        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.cache_type_id,
            "task_type_id": self.task_type_animation.id,
            "working_file_id": self.working_file_id,
        }
        self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-files/new",
            data,
        )

        data = {
            "output_type_id": self.cache_type_id,
            "task_type_id": self.task_type_animation_id,
            "name": "main",
        }
        result = self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-files/next-revision",
            data,
            200,
        )
        self.assertEqual(result["next_revision"], 2)

    def test_the_working_file_belongs_to_the_asset_instance(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        shot_working_file = self.generate_fixture_shot_working_file()
        self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{self.scene.id}/output-files/new",
            {
                "output_type_id": self.cache_type_id,
                "task_type_id": str(self.task_type_animation.id),
                "working_file_id": str(shot_working_file.id),
            },
            400,
        )

    def test_get_next_instance_revision_stays_in_the_project(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        other_shot = self.generate_fixture_shot_standard()
        self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{other_shot.id}/output-files/next-revision",
            {
                "output_type_id": self.cache_type_id,
                "task_type_id": str(self.task_type_animation.id),
                "name": "main",
            },
            403,
        )

    def test_get_last_instance_outputs(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.task_type_animation_id = str(self.task_type_animation.id)
        asset_instance_id = str(self.asset_instance.id)
        shot_id = str(self.shot.id)

        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.cache_type_id,
            "task_type_id": self.task_type_animation.id,
            "working_file_id": self.working_file_id,
        }
        output_file = self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-files/new",
            data,
        )

        result = self.get(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-files/last-revisions"
        )
        self.assertIn(output_file["id"], [f["id"] for f in result])

    def test_new_asset_asset_instance_output(self):
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_asset_instance()
        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.tx_type_id,
            "task_type_id": self.task_type.id,
            "working_file_id": self.working_file_id,
            "representation": ".tx",
        }
        result = self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/{self.asset.id}/output-files/new",
            data,
        )

        self.assertEqual(
            result["folder_path"],
            "/simple/productions/export/cosmos_landromat/assets/props/tree/"
            "shaders/texture/character/rabbit/instance_0001/tx",
        )
        self.assertEqual(
            result["file_name"],
            "cosmos_landromat_props_tree_shaders_texture_main_rabbit_"
            "0001_v001",
        )
        self.assertEqual(
            result["path"],
            "/simple/productions/export/cosmos_landromat/assets/props/tree/"
            "shaders/texture/character/rabbit/instance_0001/tx/"
            "cosmos_landromat_props_tree_shaders_texture_main_rabbit_"
            "0001_v001",
        )

        output_file_id = result["id"]
        output_file = self.get(f"/data/output-files/{output_file_id}")

        self.assertEqual(output_file["comment"], data["comment"])
        self.assertEqual(output_file["revision"], 1)
        self.assertEqual(output_file["source_file_id"], self.working_file_id)

    def test_get_next_asset_asset_instance_revision(self):
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_asset_instance()

        self.task_type_id = self.task_type.id
        asset_instance_id = self.asset_instance.id
        asset_id = self.asset.id

        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.tx_type_id,
            "task_type_id": self.task_type.id,
            "working_file_id": self.working_file_id,
        }
        self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{asset_id}/output-files/new",
            data,
        )

        data = {
            "output_type_id": self.tx_type_id,
            "task_type_id": self.task_type_id,
            "name": "main",
        }
        result = self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{asset_id}/output-files/next-revision",
            data,
            200,
        )
        self.assertEqual(result["next_revision"], 2)

    def test_get_last_asset_asset_instance_outputs(self):
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_asset_instance()

        self.task_type_id = self.task_type.id
        asset_instance_id = self.asset_instance.id
        asset_id = self.asset.id

        data = {
            "person_id": self.person_id,
            "comment": "test working file publish",
            "output_type_id": self.tx_type_id,
            "task_type_id": self.task_type_id,
            "working_file_id": self.working_file_id,
        }
        output_file = self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{asset_id}/output-files/new",
            data,
        )

        result = self.get(
            f"data/asset-instances/{asset_instance_id}/entities/{asset_id}/output-files/last-revisions"
        )
        assert output_file["id"] in [f["id"] for f in result]

    def publish_instance(self, code=201, temporal_entity=None, asset=None):
        """
        Publish an output of an instance of the scene, cast in the shot,
        for the shot unless another temporal entity is given.
        """
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance(asset=asset)
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        if temporal_entity is None:
            temporal_entity = self.shot
        return self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{temporal_entity.id}/output-files/new",
            {
                "person_id": self.person_id,
                "output_type_id": self.cache_type_id,
                "task_type_id": str(self.task_type_animation.id),
                "working_file_id": self.working_file_id,
            },
            code,
        )

    def test_a_client_publishes_no_instance_output_file(self):
        self.log_in_team_member("client", task_id=self.shot_task.id)
        self.publish_instance(403)

    def test_a_vendor_of_the_shot_publishes_an_instance_output_file(self):
        self.log_in_team_member("vendor", task_id=self.shot_task.id)
        self.publish_instance()

    def test_a_vendor_of_the_asset_publishes_an_instance_output_file(self):
        self.log_in_team_member("vendor", task_id=self.task_id)
        self.publish_instance()

    def test_a_vendor_of_the_scene_publishes_an_instance_output_file(self):
        self.generate_fixture_scene()
        scene_task = self.generate_fixture_task(
            name="Layout", entity_id=self.scene.id
        )
        self.log_in_team_member("vendor", task_id=scene_task.id)
        self.publish_instance(temporal_entity=self.scene)

    def test_a_vendor_of_the_target_asset_publishes_an_instance_output_file(
        self,
    ):
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_asset_instance()
        self.log_in_team_member("vendor", task_id=self.task_id)
        self.post(
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{self.asset_id}/output-files/new",
            {
                "output_type_id": self.tx_type_id,
                "task_type_id": self.task_type_id,
                "working_file_id": self.working_file_id,
            },
        )

    def test_a_vendor_of_another_shot_publishes_no_instance_output_file(self):
        shot = self.shot
        other_shot = self.generate_fixture_shot("P02")
        self.shot = shot
        other_task = self.generate_fixture_shot_task(
            name="Other", shot_id=other_shot.id
        )
        self.log_in_team_member("vendor", task_id=other_task.id)
        self.publish_instance(403, temporal_entity=other_shot)

    def test_a_vendor_without_a_task_publishes_no_instance_output_file(self):
        self.log_in_team_member("vendor")
        self.publish_instance(403)

    def test_an_artist_publishes_an_instance_output_file_as_themselves(self):
        artist_id = self.log_in_team_member()
        self.assertEqual(self.publish_instance()["person_id"], artist_id)

    def test_a_manager_publishes_an_instance_output_file_for_someone_else(
        self,
    ):
        self.log_in_team_member("manager")
        self.assertEqual(self.publish_instance()["person_id"], self.person_id)

    def test_an_instance_output_file_stays_in_the_project_of_its_asset(self):
        self.publish_instance(
            403, temporal_entity=self.generate_fixture_shot_standard()
        )

    def test_a_shared_asset_publishes_no_instance_output_file_elsewhere(self):
        self.generate_fixture_asset_standard()
        self.asset_standard.update({"is_shared": True})
        self.publish_instance(403, asset=self.asset_standard)


class OutputFileListingTestCase(OutputFileTestCase):
    """
    Reading back what was published, by production, by entity, by
    output type and by instance.
    """

    def test_get_last_output_files(self):
        self.generate_output_files()
        output_files = self.get(
            f"/data/entities/{self.asset.id}/output-files/last-revisions"
        )

        self.assertIn(self.output_file_geometry.serialize(), output_files)
        self.assertIn(self.output_file_cache.serialize(), output_files)
        self.assertIn(self.output_file_texture.serialize(), output_files)
        self.assertIn(self.output_file_render_1.serialize(), output_files)
        self.assertIn(self.output_file_render_2.serialize(), output_files)

    def get_every_listing(self, code):
        """
        Read each route that names the files of the asset or of its
        instance in the shot.
        """
        output_file = self.generate_fixture_output_file(
            OutputType.get(self.cache_type_id)
        )
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        entity = f"data/entities/{self.asset_id}"
        instance = (
            f"data/asset-instances/{self.asset_instance.id}/entities/"
            f"{self.shot.id}"
        )
        for path in [
            f"{entity}/output-files",
            f"{entity}/output-files/last-revisions",
            f"{entity}/output-types",
            f"{entity}/output-types/{self.cache_type_id}/output-files",
            f"{entity}/working-files",
            f"{instance}/output-files/last-revisions",
            f"{instance}/output-types",
            f"{instance}/output-types/{self.cache_type_id}/output-files",
            f"data/files/{output_file.id}",
            f"data/files/{self.working_file_id}",
        ]:
            with self.subTest(path=path):
                self.get(path, code)

    def test_a_client_reads_no_file_listing(self):
        self.log_in_team_member("client", task_id=self.task_id)
        self.get_every_listing(403)

    def test_a_vendor_without_a_task_reads_no_file_listing(self):
        self.log_in_team_member("vendor")
        self.get_every_listing(403)

    def test_a_vendor_reads_the_file_listings_of_their_asset(self):
        self.log_in_team_member("vendor", task_id=self.task_id)
        self.get_every_listing(200)

    def test_an_artist_reads_the_file_listings(self):
        self.log_in_team_member()
        self.get_every_listing(200)

    def test_get_entity_output_types(self):
        self.generate_output_files()
        alembic = self.generate_fixture_output_type("Alembic", "ab")
        self.generate_fixture_output_file(alembic, 1, task=self.shot_task)
        output_types = self.get(f"/data/entities/{self.asset.id}/output-types")
        self.assertEqual(len(output_types), 4)
        self.assertEqual(output_types[0]["name"], "Cache")

    def test_get_entity_output_type_output_files(self):
        self.generate_output_files()
        output_files = self.get(
            f"/data/entities/{self.asset.id}/output-types/{self.cache_type_id}/output-files"
        )
        self.assertEqual(len(output_files), 3)
        self.assertEqual(output_files[0]["output_type_id"], self.cache_type_id)

    def test_get_output_types(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.task_type_animation_id = str(self.task_type_animation.id)
        asset_instance_id = str(self.asset_instance.id)
        shot_id = str(self.shot.id)

        data = {
            "person_id": self.person_id,
            "temporal_entity_id": self.shot.id,
            "comment": "test working file publish",
            "output_type_id": self.cache_type_id,
            "task_type_id": self.task_type_animation.id,
            "working_file_id": self.working_file_id,
        }
        self.post(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-files/new",
            data,
        )

        result = self.get(
            f"data/asset-instances/{asset_instance_id}/entities/{shot_id}/output-types"
        )
        self.assertEqual(result[0]["id"], self.cache_type_id)

    def test_get_output_files_for_project(self):
        self.generate_fixture_output_type()
        geometry = self.output_type

        for revision in [1, 2, 3, 4]:
            self.generate_fixture_output_file(
                geometry, revision, representation="obj"
            )

        output_files = self.get(
            f"data/projects/{self.project.id}/output-files"
        )

        # Most recently created first, the reverse of the order they were
        # published in.
        self.assertEqual(
            [output_file["revision"] for output_file in output_files],
            [4, 3, 2, 1],
        )

        self.generate_fixture_project("Sprite Fright")
        self.generate_fixture_asset("Rabbit")
        self.generate_fixture_output_file(geometry, 1, representation="max")
        self.generate_fixture_output_file(geometry, 2, representation="max")
        self.generate_fixture_output_file(geometry, 3, representation="max")

        output_files = self.get(
            f"data/projects/{self.project.id}/output-files"
        )
        self.assertEqual(len(output_files), 3)

    def test_an_artist_lists_no_output_files_of_a_project(self):
        self.log_in_team_member()
        self.get(f"data/projects/{self.project.id}/output-files", 403)

    def test_get_output_files_for_output_type_and_entity(self):
        self.generate_fixture_output_type()
        geometry = self.output_type
        self.generate_fixture_output_file(geometry, 1, representation="obj")
        self.generate_fixture_output_file(geometry, 2, representation="obj")
        self.generate_fixture_output_file(geometry, 3, representation="obj")
        self.generate_fixture_output_file(geometry, 4, representation="obj")

        self.generate_fixture_output_file(geometry, 1, representation="max")
        self.generate_fixture_output_file(geometry, 2, representation="max")
        self.generate_fixture_output_file(geometry, 3, representation="max")

        output_files = self.get(
            f"data/entities/{self.asset.id}/output-types/{geometry.id}/output-files"
        )
        self.assertEqual(len(output_files), 7)

        output_files = self.get(
            f"data/entities/{self.asset.id}/output-types/{geometry.id}/output-files?representation=obj"
        )
        self.assertEqual(len(output_files), 4)

        output_files = self.get(
            f"data/entities/{self.asset.id}/output-types/{geometry.id}/output-files?representation=max"
        )
        self.assertEqual(len(output_files), 3)

    def test_get_output_files_for_output_type_and_asset_instance(self):
        self.generate_fixture_scene()
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.generate_fixture_output_type()
        geometry = self.output_type
        self.generate_fixture_output_file(
            geometry,
            1,
            representation="obj",
            asset_instance=self.asset_instance,
        )
        self.generate_fixture_output_file(
            geometry,
            2,
            representation="obj",
            asset_instance=self.asset_instance,
        )
        self.generate_fixture_output_file(
            geometry,
            3,
            representation="obj",
            asset_instance=self.asset_instance,
        )
        self.generate_fixture_output_file(
            geometry,
            4,
            representation="obj",
            asset_instance=self.asset_instance,
        )

        self.generate_fixture_output_file(
            geometry,
            1,
            representation="max",
            asset_instance=self.asset_instance,
        )
        self.generate_fixture_output_file(
            geometry,
            2,
            representation="max",
            asset_instance=self.asset_instance,
        )
        self.generate_fixture_output_file(
            geometry,
            3,
            representation="max",
            asset_instance=self.asset_instance,
        )

        output_files = self.get(
            f"data/asset-instances/{self.asset_instance.id}/entities/{self.scene.id}/output-types/{geometry.id}/output-files"
        )
        self.assertEqual(len(output_files), 7)

        output_files = self.get(
            f"data/asset-instances/{self.asset_instance.id}/entities/{self.scene.id}/output-types/{geometry.id}/output-files?representation=obj"
        )
        self.assertEqual(len(output_files), 4)

        output_files = self.get(
            f"data/asset-instances/{self.asset_instance.id}/entities/{self.scene.id}/output-types/{geometry.id}/output-files?representation=max"
        )
        self.assertEqual(len(output_files), 3)

    def test_get_entity_output_files(self):
        """
        The listing of an entity's output files, next to the creation route
        the rest of this file exercises. The optional filters narrow it, and
        reading it takes access to the production.
        """
        self.generate_output_files()
        path = f"data/entities/{self.asset_id}/output-files"

        output_files = self.get(path)
        self.assertGreater(len(output_files), 0)
        self.assertTrue(
            all(f["entity_id"] == self.asset_id for f in output_files)
        )

        by_type = self.get(f"{path}?output_type_id={self.geometry_id}")
        self.assertTrue(
            all(f["output_type_id"] == self.geometry_id for f in by_type)
        )
        self.assertLess(len(by_type), len(output_files))

        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        self.get(path, 403)


class OutputFileFileTestCase(OutputFileTestCase):
    """
    The file route of an output file: the same two verbs as a working file,
    with the prefix output in the file store.
    """

    def new_output_file(self):
        return self.new_output(
            {
                "output_type_id": self.tx_type_id,
                "task_type_id": self.task_type_id,
                "working_file_id": self.working_file_id,
                "person_id": self.person_id,
                "comment": "test",
            }
        )

    def test_output_file_round_trip(self):
        import os

        output_file = self.new_output_file()
        self.assertIsNone(output_file["uploaded_at"])
        path = f"/data/output-files/{output_file['id']}/file"
        fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )

        uploaded = self.upload_file(path, fixture)
        self.assertIsNotNone(uploaded["uploaded_at"])
        self.assertEqual(uploaded["size"], os.path.getsize(fixture))
        stored = self.get(f"data/output-files/{output_file['id']}")
        self.assertEqual(stored["uploaded_at"], uploaded["uploaded_at"])

        response = self.app.get(path, headers=self.base_headers)
        self.assertEqual(response.status_code, 200)
        with open(fixture, "rb") as f:
            self.assertEqual(response.data, f.read())

    def upload_as_artist(self, role=None, assigned=True, in_team=True):
        import os

        from zou.app.services import projects_service, tasks_service

        output_file = self.new_output_file()
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        if in_team:
            projects_service.add_team_member(self.project.id, artist_id, role)
        if assigned:
            tasks_service.assign_task(self.task_id, artist_id)
        self.log_in_cg_artist()
        fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        return lambda code: self.upload_file(
            f"/data/output-files/{output_file['id']}/file", fixture, code
        )

    def test_an_assignee_of_the_entity_uploads_an_output_file(self):
        self.upload_as_artist()(201)

    def test_a_vendor_assignee_uploads_an_output_file(self):
        self.upload_as_artist(role="vendor")(201)

    def test_a_manager_of_the_project_uploads_an_output_file(self):
        self.upload_as_artist(role="manager", assigned=False)(201)

    def test_a_team_member_not_assigned_uploads_no_output_file(self):
        self.upload_as_artist(assigned=False)(403)

    def test_an_assignee_out_of_the_team_uploads_no_output_file(self):
        self.upload_as_artist(in_team=False)(403)

    def test_a_client_of_the_project_uploads_no_output_file(self):
        self.upload_as_artist(role="client")(403)

    def download_as_artist(self, role=None, task_id=None, cast=False):
        import os

        from zou.app.services import (
            breakdown_service,
            projects_service,
            tasks_service,
        )

        output_file = self.new_output_file()
        path = f"/data/output-files/{output_file['id']}/file"
        fixture = self.get_fixture_file_path(
            os.path.join("thumbnails", "th01.png")
        )
        self.upload_file(path, fixture)
        if cast:
            breakdown_service.update_casting(
                self.shot.id, [{"asset_id": self.asset_id, "nb_occurences": 1}]
            )
        artist_id = self.generate_fixture_user_cg_artist()["id"]
        projects_service.add_team_member(self.project.id, artist_id, role)
        if task_id is not None:
            tasks_service.assign_task(task_id, artist_id)
        self.log_in_cg_artist()
        return self.app.get(path, headers=self.base_headers).status_code

    def test_a_vendor_downloads_the_output_file_of_their_entity(self):
        self.assertEqual(
            self.download_as_artist("vendor", task_id=self.task_id), 200
        )

    def test_a_vendor_downloads_the_output_file_of_an_asset_cast(self):
        self.assertEqual(
            self.download_as_artist(
                "vendor", task_id=self.shot_task.id, cast=True
            ),
            200,
        )

    def test_a_vendor_downloads_no_output_file_of_an_asset_not_cast(self):
        self.assertEqual(
            self.download_as_artist("vendor", task_id=self.shot_task.id), 403
        )

    def test_a_client_downloads_no_output_file(self):
        self.assertEqual(
            self.download_as_artist("client", task_id=self.task_id), 403
        )

    def test_an_artist_downloads_any_output_file_of_the_project(self):
        self.assertEqual(self.download_as_artist(), 200)

    def test_a_supervisor_of_the_project_downloads_any_output_file(self):
        self.assertEqual(self.download_as_artist("supervisor"), 200)

    def test_an_output_file_stores_a_size_over_2_gb(self):
        from zou.app.services import files_service

        output_file = self.new_output_file()
        size = 3 * 1024**3
        updated = files_service.update_output_file(
            output_file["id"], {"size": size}
        )
        self.assertEqual(updated["size"], size)

    def test_an_output_file_without_binary_is_a_404(self):
        output_file = self.new_output_file()
        self.get(f"/data/output-files/{output_file['id']}/file", 404)

    def test_output_file_needs_project_access(self):
        output_file = self.new_output_file()
        path = f"/data/output-files/{output_file['id']}/file"

        # Assigned, but out of the team: the team check alone refuses.
        artist = self.generate_fixture_user_cg_artist()
        self.assign_task(self.task_id, artist["id"])
        self.log_in_cg_artist()
        self.get(path, 403)
