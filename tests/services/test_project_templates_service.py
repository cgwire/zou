import uuid

from tests.base import ApiDBTestCase
from zou.app.exceptions import (
    ProjectNotFoundException,
    ProjectTemplateNotFoundException,
    WrongParameterException,
)
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.models.project import (
    Project,
    ProjectAssetTypeLink,
    ProjectPreviewBackgroundFileLink,
    ProjectStatusAutomationLink,
    ProjectTaskStatusLink,
    ProjectTaskTypeLink,
    ProjectTaskTypeTaskStatusLink,
)
from zou.app.models.project_template import (
    ProjectTemplate,
    ProjectTemplateAssetTypeLink,
    ProjectTemplateTaskStatusLink,
    ProjectTemplateTaskTypeLink,
    ProjectTemplateTaskTypeTaskStatusLink,
)
from zou.app.services import (
    metadata_descriptors_service,
    project_templates_service,
    projects_service,
)
from zou.app.utils import fields


class ProjectTemplateServiceTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_asset_type()
        self.generate_fixture_status_automation_to_status()

    # ----- CRUD -----------------------------------------------------------

    def test_create_project_template(self):
        template = project_templates_service.create_project_template(
            name="Series Setup",
            description="Animated series defaults",
            fps="24",
            production_type="tvshow",
            production_style="3d",
        )
        self.assertIsNotNone(template["id"])
        self.assertEqual(template["fps"], "24")
        self.assertEqual(template["production_type"], "tvshow")

    def test_create_template_duplicate_name_raises(self):
        project_templates_service.create_project_template(name="Setup")
        self.assertRaises(
            WrongParameterException,
            project_templates_service.create_project_template,
            name="Setup",
        )

    def test_get_project_template_not_found(self):
        self.assertRaises(
            ProjectTemplateNotFoundException,
            project_templates_service.get_project_template,
            "00000000-0000-0000-0000-000000000000",
        )

    def test_update_project_template(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        updated = project_templates_service.update_project_template(
            template["id"], {"description": "new desc", "fps": "30"}
        )
        self.assertEqual(updated["description"], "new desc")
        self.assertEqual(updated["fps"], "30")

    def test_delete_project_template(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        project_templates_service.delete_project_template(template["id"])
        self.assertIsNone(ProjectTemplate.get(template["id"]))

    def test_get_project_template_with_a_malformed_id_is_not_found(self):
        self.assertRaises(
            ProjectTemplateNotFoundException,
            project_templates_service.get_project_template,
            "not-an-id",
        )

    def test_create_project_template_requires_a_name(self):
        self.assertRaises(
            WrongParameterException,
            project_templates_service.create_project_template,
            name="",
        )

    def test_create_project_template_ignores_the_other_fields(self):
        self.generate_fixture_preview_background_file()
        template = project_templates_service.create_project_template(
            name="Setup",
            default_preview_background_file_id=str(
                self.preview_background_file.id
            ),
        )
        self.assertIsNone(template["default_preview_background_file_id"])

    def test_update_project_template_to_a_taken_name_raises(self):
        project_templates_service.create_project_template(name="Taken")
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        self.assertRaises(
            WrongParameterException,
            project_templates_service.update_project_template,
            template["id"],
            {"name": "Taken"},
        )

    # ----- Link management ------------------------------------------------

    def test_add_and_remove_task_type(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        link = project_templates_service.add_task_type_to_template(
            template["id"], str(self.task_type_modeling.id), priority=2
        )
        self.assertEqual(link["priority"], 2)

        task_types = project_templates_service.get_template_task_types(
            template["id"]
        )
        self.assertEqual(len(task_types), 1)

        # Idempotent — re-adding updates priority instead of duplicating
        project_templates_service.add_task_type_to_template(
            template["id"], str(self.task_type_modeling.id), priority=5
        )
        task_types = project_templates_service.get_template_task_types(
            template["id"]
        )
        self.assertEqual(len(task_types), 1)

        project_templates_service.remove_task_type_from_template(
            template["id"], str(self.task_type_modeling.id)
        )
        task_types = project_templates_service.get_template_task_types(
            template["id"]
        )
        self.assertEqual(task_types, [])

    def test_add_and_remove_task_status(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        link = project_templates_service.add_task_status_to_template(
            template["id"],
            str(self.task_status.id),
            priority=1,
            roles_for_board=["admin", "manager"],
        )
        self.assertEqual(link["priority"], 1)

        statuses = project_templates_service.get_template_task_statuses(
            template["id"]
        )
        self.assertEqual(len(statuses), 1)

        project_templates_service.remove_task_status_from_template(
            template["id"], str(self.task_status.id)
        )
        statuses = project_templates_service.get_template_task_statuses(
            template["id"]
        )
        self.assertEqual(statuses, [])

    def test_add_and_remove_asset_type(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        project_templates_service.add_asset_type_to_template(
            template["id"], str(self.asset_type.id)
        )
        asset_types = project_templates_service.get_template_asset_types(
            template["id"]
        )
        self.assertEqual(len(asset_types), 1)

        project_templates_service.remove_asset_type_from_template(
            template["id"], str(self.asset_type.id)
        )
        asset_types = project_templates_service.get_template_asset_types(
            template["id"]
        )
        self.assertEqual(asset_types, [])

    def test_add_and_remove_status_automation(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        project_templates_service.add_status_automation_to_template(
            template["id"], str(self.status_automation_to_status.id)
        )
        items = project_templates_service.get_template_status_automations(
            template["id"]
        )
        self.assertEqual(len(items), 1)

        project_templates_service.remove_status_automation_from_template(
            template["id"], str(self.status_automation_to_status.id)
        )
        items = project_templates_service.get_template_status_automations(
            template["id"]
        )
        self.assertEqual(items, [])

    def test_set_metadata_descriptors(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        descriptors = [
            {
                "name": "Difficulty",
                "entity_type": "Asset",
                "data_type": "list",
                "choices": ["easy", "medium", "hard"],
                "for_client": False,
            },
            {
                "name": "Approval status",
                "entity_type": "Shot",
                "data_type": "string",
                "choices": [],
                "for_client": True,
                "departments": [str(self.department.id)],
            },
        ]
        updated = project_templates_service.set_template_metadata_descriptors(
            template["id"], descriptors
        )
        snapshot = updated["metadata_descriptors"]
        self.assertEqual(len(snapshot), 2)
        self.assertEqual(snapshot[0]["field_name"], "difficulty")
        self.assertEqual(snapshot[1]["field_name"], "approval_status")
        self.assertEqual(snapshot[1]["departments"], [str(self.department.id)])

    def test_add_task_type_refuses_a_wrong_id(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        self.assertRaises(
            WrongParameterException,
            project_templates_service.add_task_type_to_template,
            template["id"],
            str(fields.gen_uuid()),
        )

    def test_add_task_status_again_updates_the_board_roles(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        project_templates_service.add_task_status_to_template(
            template["id"], str(self.task_status.id), roles_for_board=["admin"]
        )

        project_templates_service.add_task_status_to_template(
            template["id"],
            str(self.task_status.id),
            roles_for_board=["manager"],
        )

        link = project_templates_service.get_template_task_statuses(
            template["id"]
        )[0]
        self.assertEqual(link["roles_for_board"], ["manager"])

    def test_adding_an_item_twice_links_it_once(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        background = self.generate_fixture_preview_background_file()
        for _ in range(2):
            project_templates_service.add_asset_type_to_template(
                template["id"], str(self.asset_type.id)
            )
            project_templates_service.add_status_automation_to_template(
                template["id"], str(self.status_automation_to_status.id)
            )
            project_templates_service.add_preview_background_file_to_template(
                template["id"], str(background.id)
            )

        self.assertEqual(
            len(
                project_templates_service.get_template_asset_types(
                    template["id"]
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                project_templates_service.get_template_status_automations(
                    template["id"]
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                project_templates_service.get_template_preview_background_files(
                    template["id"]
                )
            ),
            1,
        )

    def test_removing_an_item_the_template_does_not_hold_keeps_the_rest(self):
        self.generate_fixture_asset_types()
        self.generate_fixture_status_automation_to_ready_for()
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        background = self.generate_fixture_preview_background_file()
        other_background = self.generate_fixture_preview_background_file(
            name="other"
        )
        project_templates_service.add_asset_type_to_template(
            template["id"], str(self.asset_type.id)
        )
        project_templates_service.add_status_automation_to_template(
            template["id"], str(self.status_automation_to_status.id)
        )
        project_templates_service.add_preview_background_file_to_template(
            template["id"], str(background.id)
        )

        project_templates_service.remove_asset_type_from_template(
            template["id"], str(self.asset_type_character.id)
        )
        project_templates_service.remove_status_automation_from_template(
            template["id"], str(self.status_automation_to_ready_for.id)
        )
        project_templates_service.remove_preview_background_file_from_template(
            template["id"], str(other_background.id)
        )

        self.assertEqual(
            [
                held["id"]
                for held in project_templates_service.get_template_asset_types(
                    template["id"]
                )
            ],
            [str(self.asset_type.id)],
        )
        self.assertEqual(
            [
                held["id"]
                for held in project_templates_service.get_template_status_automations(
                    template["id"]
                )
            ],
            [str(self.status_automation_to_status.id)],
        )
        self.assertEqual(
            [
                held["id"]
                for held in project_templates_service.get_template_preview_background_files(
                    template["id"]
                )
            ],
            [str(background.id)],
        )

    def test_set_metadata_descriptors_to_none_clears_them(self):
        template = project_templates_service.create_project_template(
            name="Setup",
            metadata_descriptors=[{"name": "Difficulty"}],
        )

        updated = project_templates_service.set_template_metadata_descriptors(
            template["id"], None
        )

        self.assertEqual(updated["metadata_descriptors"], [])

    def test_set_metadata_descriptors_refuses_a_wrong_shape(self):
        template = project_templates_service.create_project_template(
            name="Setup"
        )
        for descriptors in [{"name": "Difficulty"}, ["Difficulty"]]:
            with self.subTest(descriptors=descriptors):
                self.assertRaises(
                    WrongParameterException,
                    project_templates_service.set_template_metadata_descriptors,
                    template["id"],
                    descriptors,
                )

    # ----- Snapshot from project ------------------------------------------

    # ----- Priorities and background files ---------------------------------

    def test_set_template_task_type_priorities(self):
        """
        The ordered id list becomes the priorities, one based, in one pass.
        A task type not yet linked is linked on the way.
        """
        template = project_templates_service.create_project_template(
            name="Priorities"
        )
        project_templates_service.add_task_type_to_template(
            template["id"], str(self.task_type.id), priority=9
        )

        project_templates_service.set_template_task_type_priorities(
            template["id"],
            [str(self.task_type_animation.id), str(self.task_type.id)],
        )

        task_types = project_templates_service.get_template_task_types(
            template["id"]
        )
        # Sorted by priority, so the list order carries the answer too.
        self.assertEqual(
            [(held["id"], held["priority"]) for held in task_types],
            [
                (str(self.task_type_animation.id), 1),
                (str(self.task_type.id), 2),
            ],
        )

    def test_set_template_task_status_priorities_keeps_the_board_roles(self):
        template = project_templates_service.create_project_template(
            name="Status Priorities"
        )
        project_templates_service.add_task_status_to_template(
            template["id"],
            str(self.task_status.id),
            priority=9,
            roles_for_board=["admin"],
        )

        project_templates_service.set_template_task_status_priorities(
            template["id"], [str(self.task_status.id)]
        )

        link = project_templates_service.get_template_task_statuses(
            template["id"]
        )[0]
        self.assertEqual(link["priority"], 1)
        self.assertEqual(link["roles_for_board"], ["admin"])

    def test_add_and_remove_preview_background_file(self):
        template = project_templates_service.create_project_template(
            name="Backgrounds"
        )
        self.generate_fixture_preview_background_file()
        background_id = str(self.preview_background_file.id)

        added = (
            project_templates_service.add_preview_background_file_to_template(
                template["id"], background_id
            )
        )

        self.assertEqual(added["id"], background_id)
        self.assertEqual(
            [
                held["id"]
                for held in project_templates_service.get_template_preview_background_files(
                    template["id"]
                )
            ],
            [background_id],
        )

        project_templates_service.remove_preview_background_file_from_template(
            template["id"], background_id
        )

        self.assertEqual(
            project_templates_service.get_template_preview_background_files(
                template["id"]
            ),
            [],
        )

    def test_set_template_default_preview_background_file(self):
        template = project_templates_service.create_project_template(
            name="Default Background"
        )
        self.generate_fixture_preview_background_file()
        background_id = str(self.preview_background_file.id)
        project_templates_service.add_preview_background_file_to_template(
            template["id"], background_id
        )

        result = project_templates_service.set_template_default_preview_background_file(
            template["id"], background_id
        )

        self.assertEqual(
            result["default_preview_background_file_id"], background_id
        )

    def test_the_default_background_has_to_be_linked_first(self):
        template = project_templates_service.create_project_template(
            name="Unlinked Background"
        )
        self.generate_fixture_preview_background_file()

        self.assertRaises(
            WrongParameterException,
            project_templates_service.set_template_default_preview_background_file,
            template["id"],
            str(self.preview_background_file.id),
        )

    def test_removing_the_default_background_clears_it(self):
        template = project_templates_service.create_project_template(
            name="Cleared Background"
        )
        self.generate_fixture_preview_background_file()
        background_id = str(self.preview_background_file.id)
        project_templates_service.add_preview_background_file_to_template(
            template["id"], background_id
        )
        project_templates_service.set_template_default_preview_background_file(
            template["id"], background_id
        )

        project_templates_service.remove_preview_background_file_from_template(
            template["id"], background_id
        )

        self.assertIsNone(
            project_templates_service.get_project_template(template["id"])[
                "default_preview_background_file_id"
            ]
        )

    def _seed_project_with_full_config(self):
        projects_service.add_task_type_setting(
            self.project_id, str(self.task_type_modeling.id), priority=3
        )
        projects_service.add_task_type_setting(
            self.project_id, str(self.task_type_animation.id), priority=4
        )
        projects_service.create_project_task_status_link(
            str(self.project_id),
            str(self.task_status.id),
            priority=1,
            roles_for_board=["admin", "manager"],
        )
        projects_service.add_asset_type_setting(
            self.project_id, str(self.asset_type.id)
        )
        metadata_descriptors_service.add_metadata_descriptor(
            project_id=str(self.project_id),
            entity_type="Asset",
            name="Difficulty",
            data_type="list",
            choices=["easy", "medium"],
            for_client=False,
            departments=[str(self.department.id)],
        )
        projects_service.update_project(
            str(self.project_id),
            {
                "fps": "30",
                "ratio": "2.39:1",
                "resolution": "2048x858",
                "max_retakes": 5,
                "data": {"foo": "bar"},
            },
        )

    def test_every_shared_setting_is_copied(self):
        """
        A column that Project and ProjectTemplate share, and that is not in
        the list, is lost without a message.
        """
        shared = {column.key for column in Project.__table__.columns} & {
            column.key for column in ProjectTemplate.__table__.columns
        }
        handled_apart = {
            "id",
            "created_at",
            "updated_at",
            "name",
            "description",
            "file_tree",
            "data",
            "default_preview_background_file_id",
        }
        self.assertEqual(
            shared - handled_apart,
            set(project_templates_service.PRODUCTION_SETTING_FIELDS),
        )

    def test_create_template_from_project(self):
        self._seed_project_with_full_config()
        template = project_templates_service.create_template_from_project(
            str(self.project_id),
            name="From project",
        )
        self.assertEqual(template["fps"], "30")
        self.assertEqual(template["ratio"], "2.39:1")
        self.assertEqual(template["max_retakes"], 5)
        self.assertEqual(template["data"], {"foo": "bar"})

        # Link tables snapshot
        task_type_links = ProjectTemplateTaskTypeLink.get_all_by(
            project_template_id=template["id"]
        )
        self.assertEqual(len(task_type_links), 2)
        priorities = {
            link.task_type_id: link.priority for link in task_type_links
        }
        self.assertEqual(priorities[self.task_type_modeling.id], 3)

        task_status_links = ProjectTemplateTaskStatusLink.get_all_by(
            project_template_id=template["id"]
        )
        self.assertEqual(len(task_status_links), 1)
        self.assertEqual(task_status_links[0].priority, 1)

        asset_type_links = ProjectTemplateAssetTypeLink.query.filter_by(
            project_template_id=template["id"]
        ).all()
        self.assertEqual(len(asset_type_links), 1)

        # Metadata descriptor snapshot
        descriptors = template["metadata_descriptors"]
        self.assertEqual(len(descriptors), 1)
        self.assertEqual(descriptors[0]["name"], "Difficulty")
        self.assertEqual(descriptors[0]["data_type"], "list")
        self.assertEqual(
            descriptors[0]["departments"], [str(self.department.id)]
        )

    def test_task_metadata_descriptor_round_trip(self):
        metadata_descriptors_service.add_metadata_descriptor(
            project_id=str(self.project.id),
            entity_type="Task",
            name="Render layer",
            data_type="string",
            choices=[],
            for_client=False,
            task_type_id=str(self.task_type.id),
        )
        template = project_templates_service.create_template_from_project(
            str(self.project.id), name="From production"
        )
        snapshot = template["metadata_descriptors"]
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(snapshot[0]["task_type_id"], str(self.task_type.id))

        project = self.generate_fixture_project(name="Fresh Project")
        project_templates_service.apply_template_to_project(
            str(project.id), template["id"]
        )
        descriptors = MetadataDescriptor.query.filter_by(
            project_id=project.id, entity_type="Task"
        ).all()
        self.assertEqual(len(descriptors), 1)
        self.assertEqual(
            str(descriptors[0].task_type_id), str(self.task_type.id)
        )

    def test_template_carries_task_type_link_bitrates(self):
        ProjectTaskTypeLink.create(
            project_id=self.project_id,
            task_type_id=self.task_type_modeling.id,
            priority=1,
            hd_bitrate_compression=20,
            ld_bitrate_compression=4,
        )
        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="With bitrates"
        )
        template_link = ProjectTemplateTaskTypeLink.get_by(
            project_template_id=template["id"],
            task_type_id=self.task_type_modeling.id,
        )
        self.assertEqual(template_link.hd_bitrate_compression, 20)
        self.assertEqual(template_link.ld_bitrate_compression, 4)

        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        link = ProjectTaskTypeLink.get_by(
            project_id=target.id, task_type_id=self.task_type_modeling.id
        )
        self.assertEqual(link.hd_bitrate_compression, 20)
        self.assertEqual(link.ld_bitrate_compression, 4)

    def test_template_carries_client_visibility(self):
        self.project.update(
            {
                "is_client_stats_visible": False,
                "is_client_task_list_visible": False,
                "is_client_task_panel_visible": False,
                "is_client_playlist_version_change_allowed": True,
            }
        )
        ProjectTaskTypeLink.create(
            project_id=self.project_id,
            task_type_id=self.task_type_modeling.id,
            is_client_visible=False,
        )
        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="Hidden from clients"
        )
        self.assertIs(template["is_client_stats_visible"], False)
        self.assertIs(template["is_client_task_list_visible"], False)
        self.assertIs(template["is_client_task_panel_visible"], False)
        self.assertIs(
            template["is_client_playlist_version_change_allowed"], True
        )
        template_link = ProjectTemplateTaskTypeLink.get_by(
            project_template_id=template["id"],
            task_type_id=self.task_type_modeling.id,
        )
        self.assertIs(template_link.is_client_visible, False)

        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        target = Project.get(target.id)
        self.assertIs(target.is_client_stats_visible, False)
        self.assertIs(target.is_client_task_list_visible, False)
        self.assertIs(target.is_client_task_panel_visible, False)
        self.assertIs(target.is_client_playlist_version_change_allowed, True)
        link = ProjectTaskTypeLink.get_by(
            project_id=target.id, task_type_id=self.task_type_modeling.id
        )
        self.assertIs(link.is_client_visible, False)

    def test_template_carries_the_client_allowed_override(self):
        ProjectTaskStatusLink.create(
            project_id=self.project_id,
            task_status_id=self.task_status.id,
            is_client_allowed=False,
        )
        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="Client overrides"
        )
        template_link = ProjectTemplateTaskStatusLink.get_by(
            project_template_id=template["id"],
            task_status_id=self.task_status.id,
        )
        self.assertIs(template_link.is_client_allowed, False)

        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        link = ProjectTaskStatusLink.get_by(
            project_id=target.id, task_status_id=self.task_status.id
        )
        self.assertIs(link.is_client_allowed, False)

    def test_template_keeps_the_unset_bitrates_of_its_project(self):
        self.project.update(
            {"hd_bitrate_compression": None, "ld_bitrate_compression": None}
        )
        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="Instance bitrates"
        )
        self.assertIsNone(template["hd_bitrate_compression"])
        self.assertIsNone(template["ld_bitrate_compression"])

    def test_create_template_from_project_does_not_copy_team(self):
        self.generate_fixture_person()
        projects_service.add_team_member(self.project_id, self.person.id)
        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="From project"
        )
        # Templates have no team relationship at all — just confirm no team
        # info leaks via the serialized payload.
        self.assertNotIn("team", template)

    def test_create_template_from_missing_project_raises(self):
        self.assertRaises(
            ProjectNotFoundException,
            project_templates_service.create_template_from_project,
            "00000000-0000-0000-0000-000000000000",
            "From missing",
        )

    def test_create_template_from_project_copies_the_backgrounds(self):
        background = self.generate_fixture_preview_background_file()
        projects_service.add_preview_background_file_setting(
            self.project_id, background.id
        )
        self.project.update(
            {"default_preview_background_file_id": background.id}
        )

        template = project_templates_service.create_template_from_project(
            str(self.project_id), name="With backgrounds"
        )

        self.assertEqual(
            [
                held["id"]
                for held in project_templates_service.get_template_preview_background_files(
                    template["id"]
                )
            ],
            [str(background.id)],
        )
        self.assertEqual(
            template["default_preview_background_file_id"], str(background.id)
        )

    def test_create_template_from_project_to_a_taken_name_raises(self):
        project_templates_service.create_project_template(name="Taken")
        self.assertRaises(
            WrongParameterException,
            project_templates_service.create_template_from_project,
            str(self.project_id),
            "Taken",
        )

    # ----- Apply template to project --------------------------------------

    def _build_full_template(self):
        template = project_templates_service.create_project_template(
            name="Full",
            fps="30",
            ratio="2.39:1",
            resolution="2048x858",
            max_retakes=4,
        )
        project_templates_service.add_task_type_to_template(
            template["id"], str(self.task_type_modeling.id), priority=7
        )
        project_templates_service.add_task_status_to_template(
            template["id"],
            str(self.task_status.id),
            priority=1,
            roles_for_board=["admin"],
        )
        project_templates_service.add_asset_type_to_template(
            template["id"], str(self.asset_type.id)
        )
        project_templates_service.set_template_metadata_descriptors(
            template["id"],
            [
                {
                    "name": "Difficulty",
                    "entity_type": "Asset",
                    "data_type": "list",
                    "choices": ["easy"],
                    "for_client": False,
                }
            ],
        )
        return template

    def test_apply_template_to_project(self):
        template = self._build_full_template()
        # Empty target project — no overrides
        target = Project.create(
            name="Target",
            project_status_id=self.open_status.id,
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        # Settings copied
        target_dict = projects_service.get_project(str(target.id))
        self.assertEqual(target_dict["fps"], "30")
        self.assertEqual(target_dict["max_retakes"], 4)

        # Links created
        task_types = ProjectTaskTypeLink.get_all_by(project_id=target.id)
        self.assertEqual(len(task_types), 1)
        self.assertEqual(task_types[0].priority, 7)

        statuses = ProjectTaskStatusLink.get_all_by(project_id=target.id)
        self.assertEqual(len(statuses), 1)

        asset_types = ProjectAssetTypeLink.query.filter_by(
            project_id=target.id
        ).all()
        self.assertEqual(len(asset_types), 1)

        # Metadata descriptors materialized on the project
        descriptors = MetadataDescriptor.query.filter_by(
            project_id=target.id
        ).all()
        self.assertEqual(len(descriptors), 1)
        self.assertEqual(descriptors[0].name, "Difficulty")

    def test_apply_template_is_additive(self):
        template = self._build_full_template()
        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        # Pre-seed an existing link with a different priority — apply must
        # not overwrite it.
        ProjectTaskTypeLink.create(
            project_id=target.id,
            task_type_id=self.task_type_modeling.id,
            priority=99,
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        links = ProjectTaskTypeLink.get_all_by(project_id=target.id)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].priority, 99)  # untouched

    def test_apply_template_leaves_out_a_column_on_a_built_in_field(self):
        # A template saved before Zou refused these columns still applies:
        # only the column on the key of a built-in field is left out.
        template = project_templates_service.create_project_template(
            name="Legacy"
        )
        project_templates_service.set_template_metadata_descriptors(
            template["id"],
            [
                {
                    "name": "Resolution",
                    "entity_type": "Shot",
                    "data_type": "string",
                },
                {
                    "name": "Difficulty",
                    "entity_type": "Asset",
                    "data_type": "string",
                },
            ],
        )
        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )
        descriptors = MetadataDescriptor.query.filter_by(
            project_id=target.id
        ).all()
        self.assertEqual(
            [descriptor.name for descriptor in descriptors], ["Difficulty"]
        )

    def test_apply_template_with_explicit_overrides(self):
        template = self._build_full_template()
        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        project_templates_service.apply_template_to_project(
            str(target.id),
            template["id"],
            override_settings={"fps": "60"},
        )
        target_dict = projects_service.get_project(str(target.id))
        self.assertEqual(target_dict["fps"], "60")  # explicit wins
        self.assertEqual(target_dict["max_retakes"], 4)  # template wins

    def test_apply_missing_template_raises(self):
        self.assertRaises(
            ProjectTemplateNotFoundException,
            project_templates_service.apply_template_to_project,
            str(self.project_id),
            "00000000-0000-0000-0000-000000000000",
        )

    def a_template_with_backgrounds(self):
        """
        A template that holds two backgrounds, the first one as default.
        """
        template = project_templates_service.create_project_template(
            name="Backgrounds"
        )
        self.default_background = (
            self.generate_fixture_preview_background_file()
        )
        self.other_background = self.generate_fixture_preview_background_file(
            name="other"
        )
        for background in [self.default_background, self.other_background]:
            project_templates_service.add_preview_background_file_to_template(
                template["id"], str(background.id)
            )
        project_templates_service.set_template_default_preview_background_file(
            template["id"], str(self.default_background.id)
        )
        return template

    def test_apply_template_adds_its_backgrounds_once(self):
        template = self.a_template_with_backgrounds()
        projects_service.add_preview_background_file_setting(
            self.project_id, self.default_background.id
        )

        project_templates_service.apply_template_to_project(
            str(self.project_id), template["id"]
        )

        links = ProjectPreviewBackgroundFileLink.query.filter_by(
            project_id=self.project_id
        ).all()
        self.assertEqual(
            sorted(str(link.preview_background_file_id) for link in links),
            sorted(
                [
                    str(self.default_background.id),
                    str(self.other_background.id),
                ]
            ),
        )
        self.assertEqual(
            Project.get(self.project_id).default_preview_background_file_id,
            self.default_background.id,
        )

    def test_apply_template_keeps_the_default_background_of_the_project(self):
        template = self.a_template_with_backgrounds()
        self.project.update(
            {"default_preview_background_file_id": self.other_background.id}
        )

        project_templates_service.apply_template_to_project(
            str(self.project_id), template["id"]
        )

        self.assertEqual(
            Project.get(self.project_id).default_preview_background_file_id,
            self.other_background.id,
        )

    def test_apply_template_with_a_file_tree_or_data_override(self):
        """
        An override wins over the template, and the template gives the
        value that the override leaves out.
        """
        template = project_templates_service.create_project_template(
            name="Trees", data={"from": "template"}
        )
        file_tree = {"working": {"mountpoint": "/mnt/work"}}
        with_tree = Project.create(
            name="With tree", project_status_id=self.open_status.id
        )
        with_data = Project.create(
            name="With data", project_status_id=self.open_status.id
        )

        project_templates_service.apply_template_to_project(
            str(with_tree.id),
            template["id"],
            override_settings={"file_tree": file_tree},
        )
        project_templates_service.apply_template_to_project(
            str(with_data.id),
            template["id"],
            override_settings={"data": {"from": "override"}},
        )

        with_tree = Project.get(with_tree.id)
        self.assertEqual(with_tree.file_tree, file_tree)
        self.assertEqual(with_tree.data, {"from": "template"})
        self.assertEqual(Project.get(with_data.id).data, {"from": "override"})

    def test_apply_template_keeps_the_status_and_automation_links(self):
        template = project_templates_service.create_project_template(
            name="Links"
        )
        project_templates_service.add_task_status_to_template(
            template["id"], str(self.task_status.id), priority=1
        )
        project_templates_service.add_status_automation_to_template(
            template["id"], str(self.status_automation_to_status.id)
        )
        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )
        ProjectTaskStatusLink.create(
            project_id=target.id,
            task_status_id=self.task_status.id,
            priority=99,
        )
        projects_service.add_status_automation_setting(
            target.id, self.status_automation_to_status.id
        )

        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )

        status_links = ProjectTaskStatusLink.get_all_by(project_id=target.id)
        self.assertEqual([link.priority for link in status_links], [99])
        self.assertEqual(
            ProjectStatusAutomationLink.query.filter_by(
                project_id=target.id
            ).count(),
            1,
        )

    def test_apply_template_skips_an_incomplete_descriptor(self):
        """
        A descriptor without name, or a task descriptor without task type,
        is not created on the project.
        """
        template = project_templates_service.create_project_template(
            name="Incomplete"
        )
        project_templates_service.set_template_metadata_descriptors(
            template["id"],
            [
                {"name": "", "entity_type": "Asset", "data_type": "string"},
                {
                    "name": "Layer",
                    "entity_type": "Task",
                    "data_type": "string",
                },
            ],
        )
        target = Project.create(
            name="Target", project_status_id=self.open_status.id
        )

        project_templates_service.apply_template_to_project(
            str(target.id), template["id"]
        )

        self.assertEqual(
            MetadataDescriptor.query.filter_by(project_id=target.id).count(),
            0,
        )

    # ----- Task statuses of the task types ----------------------------------

    def _template_with_task_status_subset(self):
        template = project_templates_service.create_project_template(
            name="Subset"
        )
        task_type_id = str(self.task_type.id)
        task_status_id = str(self.task_status.id)
        project_templates_service.add_task_type_to_template(
            template["id"], task_type_id
        )
        project_templates_service.add_task_status_to_template(
            template["id"], task_status_id
        )
        project_templates_service.set_template_task_type_task_statuses(
            template["id"], task_type_id, [task_status_id]
        )
        return template

    def test_set_template_task_type_task_statuses(self):
        template = self._template_with_task_status_subset()
        task_types = project_templates_service.get_template_task_types(
            template["id"]
        )
        self.assertEqual(
            task_types[0]["task_status_ids"], [str(self.task_status.id)]
        )
        self.assertRaises(
            WrongParameterException,
            project_templates_service.set_template_task_type_task_statuses,
            template["id"],
            str(self.task_type.id),
            [str(fields.gen_uuid())],
        )
        project_templates_service.remove_task_status_from_template(
            template["id"], str(self.task_status.id)
        )
        self.assertEqual(
            ProjectTemplateTaskTypeTaskStatusLink.query.count(), 0
        )

    def test_apply_template_adds_task_statuses_of_task_types(self):
        template = self._template_with_task_status_subset()
        project_templates_service.apply_template_to_project(
            str(self.project.id), template["id"]
        )
        self.assertEqual(
            projects_service.get_task_type_task_statuses(
                str(self.project.id), str(self.task_type.id)
            ),
            [str(self.task_status.id)],
        )

    def test_apply_template_keeps_task_statuses_set_by_the_project(self):
        template = self._template_with_task_status_subset()
        self.generate_fixture_task_status_wip()
        project_id = str(self.project.id)
        projects_service.add_task_type_setting(
            project_id, str(self.task_type.id)
        )
        projects_service.add_task_status_setting(
            project_id, str(self.task_status_wip.id)
        )
        projects_service.set_task_type_task_statuses(
            project_id, str(self.task_type.id), [str(self.task_status_wip.id)]
        )
        project_templates_service.apply_template_to_project(
            project_id, template["id"]
        )
        self.assertEqual(
            projects_service.get_task_type_task_statuses(
                project_id, str(self.task_type.id)
            ),
            [str(self.task_status_wip.id)],
        )

    def test_create_template_from_project_without_listed_statuses(self):
        project_id = str(self.project.id)
        projects_service.add_task_type_setting(
            project_id, str(self.task_type.id)
        )
        projects_service.set_task_type_task_statuses(
            project_id, str(self.task_type.id), [str(self.task_status.id)]
        )
        template = project_templates_service.create_template_from_project(
            project_id, "From project"
        )
        self.assertEqual(
            ProjectTemplateTaskTypeTaskStatusLink.query.filter_by(
                project_template_id=template["id"]
            ).count(),
            1,
        )

    def test_create_template_from_project_copies_task_statuses(self):
        project_id = str(self.project.id)
        projects_service.add_task_type_setting(
            project_id, str(self.task_type.id)
        )
        projects_service.add_task_status_setting(
            project_id, str(self.task_status.id)
        )
        projects_service.set_task_type_task_statuses(
            project_id, str(self.task_type.id), [str(self.task_status.id)]
        )
        template = project_templates_service.create_template_from_project(
            project_id, "From project"
        )
        links = ProjectTemplateTaskTypeTaskStatusLink.query.filter_by(
            project_template_id=template["id"]
        ).all()
        self.assertEqual(
            [str(link.task_status_id) for link in links],
            [str(self.task_status.id)],
        )
        self.assertEqual(ProjectTaskTypeTaskStatusLink.query.count(), 1)

    def test_descriptors_check_their_departments(self):
        descriptors = [
            {
                "name": "Difficulty",
                "entity_type": "Asset",
                "data_type": "string",
                "departments": ["not-an-id"],
            }
        ]
        template = project_templates_service.create_project_template(
            name="Departments"
        )
        for write in [
            lambda: project_templates_service.create_project_template(
                name="Other", metadata_descriptors=descriptors
            ),
            lambda: project_templates_service.update_project_template(
                template["id"], {"metadata_descriptors": descriptors}
            ),
            lambda: project_templates_service.set_template_metadata_descriptors(
                template["id"], descriptors
            ),
        ]:
            self.assertRaises(WrongParameterException, write)

    def test_a_deleted_department_does_not_stop_the_application(self):
        template = project_templates_service.create_project_template(
            name="Departments",
            metadata_descriptors=[
                {
                    "name": "Difficulty",
                    "entity_type": "Asset",
                    "data_type": "string",
                    "departments": [str(uuid.uuid4())],
                }
            ],
        )
        project_templates_service.apply_template_to_project(
            self.project.id, template["id"]
        )
        descriptor = MetadataDescriptor.get_by(project_id=self.project.id)
        self.assertEqual(descriptor.name, "Difficulty")
        self.assertEqual(descriptor.departments, [])
