# -*- coding: UTF-8 -*-
from tests.blueprints.source.shotgun.base import ShotgunTestCase
from zou.app.models.comment import Comment
from zou.app.models.entity import Entity
from zou.app.models.project import Project
from zou.app.models.task import Task
from zou.app.services import assets_service


class ImportShotgunAssetTestCase(ShotgunTestCase):
    def sg_asset(self, **overrides):
        """
        One asset as Shotgun sends it. Cases override the parts they are
        about and leave the rest alone.
        """
        return {
            "code": "Cake",
            "description": "yellow cake",
            "project": {
                "type": "Project",
                "id": 1,
                "name": "Cosmos Landromat",
            },
            "sg_asset_type": "Props",
            "type": "Asset",
            "parents": [],
            "id": 3,
            **overrides,
        }

    def import_assets(self, *sg_assets):
        return self.post("/import/shotgun/assets", list(sg_assets), 200)

    def remove_asset(self, sg_asset):
        return self.post(
            "/import/shotgun/remove/asset", {"id": sg_asset["id"]}, 200
        )

    def all_assets(self):
        return self.get("data/assets/all")

    def test_import_assets(self):
        self.load_fixture("projects")
        entities = self.load_fixture("assets")
        self.assertEqual(len(entities), 2)
        self.assertEqual(len(self.all_assets()), 2)

    def test_import_twice_assets(self):
        self.load_fixture("projects")
        self.load_fixture("assets")
        entities = self.load_fixture("assets")
        self.assertEqual(len(entities), 2)
        self.assertEqual(len(self.all_assets()), 2)

    def test_import_asset(self):
        self.generate_fixture_asset_type()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.shot.update({"shotgun_id": 3})

        self.load_fixture("projects")
        self.load_fixture("assets")
        sg_asset = self.sg_asset(
            project={"type": "Project", "id": 1, "name": "Agent 327"},
            parents=[{"type": "Asset", "id": 1}],
        )

        imported = self.import_assets(sg_asset)
        self.assertEqual(len(imported), 1)

        assets = self.all_assets()
        self.assertEqual(len(assets), 3)

        first = sorted(assets, key=lambda asset: asset["name"])[0]
        asset = assets_service.get_asset(first["id"], relations=True)
        project = Project.get_by(shotgun_id=sg_asset["project"]["id"])
        self.assertEqual(asset["description"], sg_asset["description"])
        self.assertEqual(asset["shotgun_id"], sg_asset["id"])
        self.assertEqual(asset["project_id"], str(project.id))
        self.assertEqual(asset["entities_out"], [])

        parent = Entity.get_by(shotgun_id=1)
        self.assertEqual(str(parent.entities_out[0].id), asset["id"])

    def assert_the_import_can_be_undone(self, parents):
        """
        Import one asset, remove it through the Shotgun route, and check
        both the listing and the asset itself are back to where they were.
        """
        self.load_fixture("projects")
        self.load_fixture("assets")
        sg_asset = self.sg_asset(parents=parents)

        asset = self.import_assets(sg_asset)[0]
        self.assertEqual(len(self.all_assets()), 3)

        self.remove_asset(sg_asset)

        self.assertEqual(len(self.all_assets()), 2)
        self.get(f"data/assets/{asset['id']}", 404)

    def test_remove_asset(self):
        self.assert_the_import_can_be_undone(parents=[])

    def test_remove_subasset(self):
        """
        A parent link does not hold the asset back: it goes the same way.
        """
        self.assert_the_import_can_be_undone(
            parents=[{"type": "Asset", "id": 1}]
        )

    def test_remove_asset_with_tasks(self):
        """
        Tasks without working files do not hold the asset back: the removal
        deletes them with the asset.
        """
        self.load_fixture("projects")
        self.load_fixture("assets")
        sg_asset = self.sg_asset()

        imported = self.import_assets(sg_asset)[0]
        # generate_fixture_task() hangs the task off self.asset.
        self.asset = Entity.get(imported["id"])
        self.generate_fixture_project_status()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_project()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        task_id = self.generate_fixture_task().id

        self.remove_asset(sg_asset)

        self.get(f"data/assets/{imported['id']}", 404)
        self.assertIsNone(Task.get(task_id))
        self.assertEqual(len(self.all_assets()), 2)

    def import_an_asset_for_tasks(self, sg_asset):
        """
        Import the asset and make it self.asset, ready for tasks.
        """
        self.load_fixture("projects")
        self.load_fixture("assets")
        imported = self.import_assets(sg_asset)[0]
        # generate_fixture_task() hangs the task off self.asset, so the
        # imported asset has to become it before the fixtures run.
        self.asset = Entity.get(imported["id"])
        self.generate_fixture_project_status()
        self.generate_fixture_file_status()
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_software()
        self.generate_fixture_project()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        return imported

    def test_remove_asset_with_working_files(self):
        """
        An asset someone has already published against is not deleted, it is
        canceled, so the files keep something to hang from. It is announced
        as updated: a deletion event would drop it from the open lists.
        """
        sg_asset = self.sg_asset()
        imported = self.import_an_asset_for_tasks(sg_asset)
        self.generate_fixture_task()
        self.generate_fixture_working_file()

        self.assertEqual(len(self.all_assets()), 3)
        updates = self.capture_events("asset:update")

        self.remove_asset(sg_asset)

        self.assertEqual(len(self.all_assets()), 3)
        asset = self.get(f"data/assets/{imported['id']}", 200)
        self.assertTrue(asset["canceled"])
        self.assertEqual(
            [event["asset_id"] for event in updates], [imported["id"]]
        )

    def test_remove_asset_with_comments(self):
        """
        An asset whose tasks carry comments is canceled too, with all its
        tasks: removing the tasks one by one stopped at the commented one,
        and left the asset with only part of its tasks.
        """
        sg_asset = self.sg_asset()
        imported = self.import_an_asset_for_tasks(sg_asset)
        first_task_id = self.generate_fixture_task().id
        commented_task_id = self.generate_fixture_task(name="Second").id
        comment = self.generate_fixture_comment()
        updates = self.capture_events("asset:update")

        response = self.remove_asset(sg_asset)

        self.assertTrue(response["success"])
        asset = self.get(f"data/assets/{imported['id']}")
        self.assertTrue(asset["canceled"])
        self.assertEqual(
            [event["asset_id"] for event in updates], [imported["id"]]
        )
        self.get(f"data/tasks/{first_task_id}")
        self.get(f"data/tasks/{commented_task_id}")
        self.assertIsNotNone(Comment.get(comment["id"]))
