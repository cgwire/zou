from contextlib import suppress
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.base import ApiDBTestCase
from tests.services.cases import (
    AssetsTestCase,
    DeletionTestCase,
    ShotsTestCase,
)
from zou.app import config, db
from zou.app.exceptions import (
    AssetNotFoundException,
    ConceptNotFoundException,
    EditNotFoundException,
    EpisodeNotFoundException,
    ModelWithRelationsDeletionException,
    PersonInProtectedAccounts,
    SceneNotFoundException,
    SequenceNotFoundException,
    ShotNotFoundException,
)
from zou.app.models.asset_instance import AssetInstance
from zou.app.models.budget import Budget
from zou.app.models.budget_entry import BudgetEntry
from zou.app.models.chat import Chat
from zou.app.models.comment import Comment
from zou.app.models.day_off import DayOff
from zou.app.models.entity import Entity, EntityLink, EntityVersion
from zou.app.models.news import News
from zou.app.models.output_file import OutputFile
from zou.app.models.person import Person
from zou.app.models.playlist import Playlist
from zou.app.models.playlist_share_link import PlaylistShareLink
from zou.app.models.preview_file import PreviewFile
from zou.app.models.production_schedule_version import (
    ProductionScheduleVersion,
    ProductionScheduleVersionTaskLink,
)
from zou.app.models.project import Project
from zou.app.models.schedule_item import ScheduleItem
from zou.app.models.search_filter import SearchFilter
from zou.app.models.search_filter_group import SearchFilterGroup
from zou.app.models.subscription import Subscription
from zou.app.models.task import Task
from zou.app.models.working_file import WorkingFile
from zou.app.services import (
    assets_service,
    breakdown_service,
    cascade_deletion_service,
    chats_service,
    concepts_service,
    deletion_service,
    edits_service,
    entity_types_service,
    shots_service,
    time_spents_service,
)

UNKNOWN = "00000000-0000-0000-0000-000000000000"

# The children come before their parents.
ENTITY_NAMES = [
    "asset",
    "shot",
    "scene",
    "sequence",
    "edit",
    "episode",
    "concept",
]


class AssetRemovalTestCase(AssetsTestCase):
    def test_remove_asset(self):
        asset_id = self.asset.id
        cascade_deletion_service.remove_asset(asset_id)
        self.assertRaises(
            AssetNotFoundException, assets_service.get_asset, asset_id
        )

    def test_remove_asset_carrying_tasks(self):
        """
        An asset someone has worked on is kept and marked canceled, so the
        history of those tasks survives. Only force really deletes it.
        """
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        self.generate_fixture_task()
        asset_id = str(self.asset.id)
        assets_service.get_asset(asset_id)

        cascade_deletion_service.remove_asset(asset_id)
        self.assertTrue(assets_service.get_asset(asset_id)["canceled"])

        cascade_deletion_service.remove_asset(asset_id, force=True)
        self.assertRaises(
            AssetNotFoundException, assets_service.get_asset, asset_id
        )

    def test_remove_asset_reparents_its_children(self):
        child = Entity.create(
            name="Child",
            entity_type_id=self.asset_type.id,
            project_id=self.project.id,
            parent_id=self.asset.id,
        )
        cascade_deletion_service.remove_asset(self.asset.id)
        self.assertIsNone(Entity.get(child.id).parent_id)


class ConceptRemovalTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()

    def a_concept(self, name, project=None, **kwargs):
        return concepts_service.create_concept(
            str((project or self.project).id), name, **kwargs
        )

    def a_concept_with_a_task(self, name):
        """
        A concept and one task on it, with the whole chain a task needs.
        """
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        concept = self.a_concept(name)
        task = self.generate_fixture_task(
            entity_id=concept["id"], task_type_id=self.task_type.id
        )
        return concept, task

    def test_remove_concept(self):
        concept = self.a_concept("To Remove")
        result = cascade_deletion_service.remove_concept(concept["id"])
        self.assertEqual(result["id"], concept["id"])
        with self.assertRaises(ConceptNotFoundException):
            concepts_service.get_concept_raw(concept["id"])

    def test_remove_concept_with_task_cancels(self):
        # A concept someone has worked on is canceled rather than deleted.
        concept, _ = self.a_concept_with_a_task("With Task")

        result = cascade_deletion_service.remove_concept(concept["id"])

        self.assertTrue(result["canceled"])
        self.assertIsNotNone(concepts_service.get_concept_raw(concept["id"]))

    def test_remove_concept_with_task_force(self):
        concept, _ = self.a_concept_with_a_task("Force Remove")
        result = cascade_deletion_service.remove_concept(
            concept["id"], force=True
        )
        self.assertEqual(result["id"], concept["id"])
        with self.assertRaises(ConceptNotFoundException):
            concepts_service.get_concept_raw(concept["id"])


class RemoveEpisodeTestCase(DeletionTestCase):
    """
    An episode is the top of a tree: sequences, shots, assets and their
    tasks hang off it, and it only goes when the tree does.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        self.episode_id = str(self.episode.id)

    def test_remove_episode_refuses_what_is_still_linked(self):
        # Nothing is read back afterwards: the refusal rolls the session
        # back, and the fixtures of this test are uncommitted work that
        # goes with it. In production each request owns its transaction.
        with self.assertRaises(ModelWithRelationsDeletionException):
            cascade_deletion_service.remove_episode(self.episode_id)

    def test_remove_episode_force_takes_the_tree_with_it(self):
        sequence_id = str(self.sequence.id)
        shot_id = str(self.shot.id)
        task_id = str(self.shot_task.id)

        result = cascade_deletion_service.remove_episode(
            self.episode_id, force=True
        )

        self.assertEqual(result["id"], self.episode_id)
        for entity_id in [self.episode_id, sequence_id, shot_id]:
            self.assertIsNone(Entity.get(entity_id))
        self.assertIsNone(Task.get(task_id))

    def test_remove_episode_announces_it(self):
        captured = self.capture_events("episode:delete")

        cascade_deletion_service.remove_episode(self.episode_id, force=True)

        self.assertEqual(
            [(event["episode_id"], event["project_id"]) for event in captured],
            [(self.episode_id, str(self.project.id))],
        )

    def test_remove_episode_not_found(self):
        with self.assertRaises(EpisodeNotFoundException):
            cascade_deletion_service.remove_episode(UNKNOWN)

    def test_remove_episode_takes_its_edits_and_playlists(self):
        edit_id = str(self.generate_fixture_edit(parent_id=self.episode.id).id)
        playlist = self.generate_fixture_playlist(
            "Dailies", episode_id=self.episode.id
        )
        playlist_id = playlist["id"]
        PlaylistShareLink.create(
            token="token", playlist_id=playlist_id, created_by=self.person.id
        )

        cascade_deletion_service.remove_episode(self.episode_id, force=True)

        self.assertIsNone(Entity.get(self.episode_id))
        self.assertIsNone(Entity.get(edit_id))
        self.assertIsNone(Playlist.get(playlist_id))

    def test_removing_an_episode_leaves_the_other_one_alone(self):
        here = self.episode_id
        elsewhere = self.generate_fixture_episode("E02")
        other_sequence = self.generate_fixture_sequence(
            "S02", episode_id=elsewhere.id
        )

        cascade_deletion_service.remove_episode(here, force=True)

        self.assertIsNotNone(Entity.get(str(elsewhere.id)))
        self.assertIsNotNone(Entity.get(str(other_sequence.id)))


class RemoveProjectTestCase(DeletionTestCase):
    def test_remove_project_with_plugin_rows(self):
        # Regression: a whiteboard kept the project row, after the removal
        # of all its tasks and entities.
        self.generate_fixture_project_standard()
        boards = self.create_plugin_table("board", "project")
        other_id = self.project_standard.id
        db.session.execute(
            boards.insert(),
            [
                {"id": self.project.id, "parent_id": self.project.id},
                {"id": other_id, "parent_id": other_id},
            ],
        )
        project_id = str(self.project.id)

        cascade_deletion_service.remove_project(project_id)

        self.assertIsNone(Project.get(project_id))
        self.assertEqual(
            db.session.execute(boards.select()).all(), [(other_id, other_id)]
        )

    def test_remove_project_with_plugin_rows_below_its_plugin_rows(self):
        boards = self.create_plugin_table("board", "project")
        pages = self.create_plugin_table(
            "page", "plugin_test_board", nullable=False
        )
        links = self.create_plugin_table("link", "plugin_test_board")
        project_id = self.project.id
        other_id = self.generate_fixture_project_standard().id
        for table in [boards, pages, links]:
            self.create_plugin_rows(table, project_id, other_id)

        cascade_deletion_service.remove_project(str(project_id))

        self.assertIsNone(Project.get(project_id))
        for table in [boards, pages]:
            self.assertEqual(self.get_plugin_rows(table), {other_id: other_id})
        self.assertEqual(
            self.get_plugin_rows(links),
            {project_id: None, other_id: other_id},
        )

    def test_remove_project_refused_by_a_plugin_removes_nothing(self):
        boards = self.create_plugin_table("board", "project")
        pages = self.create_plugin_table("page", "plugin_test_board")
        db.session.execute(
            text(
                "ALTER TABLE plugin_test_page"
                " ADD CHECK (parent_id IS NOT NULL)"
            )
        )
        row_id = self.project.id
        for table in [boards, pages]:
            self.create_plugin_rows(table, row_id)

        with patch.object(deletion_service, "remove_task") as remove_task:
            with self.assertRaises(IntegrityError):
                cascade_deletion_service.remove_project(str(row_id))

        remove_task.assert_not_called()

    def test_remove_project_with_plugin_rows_of_no_project(self):
        # A plugin row can point to a task or an entity of the project, and
        # not to the project itself.
        project_id = str(self.project.id)
        self.generate_fixture_task_standard()
        tables = {}
        for parent, parent_id, other_id in [
            ("task", self.task.id, self.task_standard.id),
            ("entity", self.asset.id, self.asset_standard.id),
        ]:
            table = self.create_plugin_table(parent, parent)
            self.create_plugin_rows(table, parent_id, other_id)
            tables[table] = {parent_id: None, other_id: other_id}

        cascade_deletion_service.remove_project(project_id)

        self.assertIsNone(Project.get(project_id))
        for table, expected in tables.items():
            self.assertEqual(self.get_plugin_rows(table), expected)

    def test_a_failed_removal_keeps_the_plugin_references(self):
        tickets = self.create_plugin_table("ticket", "entity")
        asset_id = self.asset.id
        self.create_plugin_rows(tickets, asset_id)
        self.create_other_row("entity", asset_id)
        self.spare_fixtures_from_rollbacks()

        with self.assertRaises(IntegrityError):
            cascade_deletion_service.remove_project(str(self.project.id))

        self.assertEqual(self.get_plugin_rows(tickets), {asset_id: asset_id})

    def test_remove_project_with_production_schedule_version(self):
        # Regression: deleting a project that had a production schedule
        # version failed on the FK constraint because the version (and its
        # task links + self-reference) were never cleaned up.
        project_id = str(self.project.id)
        version = ProductionScheduleVersion.create(
            name="v1", project_id=self.project.id
        )
        derived = ProductionScheduleVersion.create(
            name="v2",
            project_id=self.project.id,
            production_schedule_from=version.id,
        )
        ProductionScheduleVersionTaskLink.create(
            production_schedule_version_id=version.id,
            task_id=self.task.id,
        )
        version_id = str(version.id)
        derived_id = str(derived.id)

        cascade_deletion_service.remove_project(project_id)

        self.assertIsNone(Project.get(project_id))
        self.assertIsNone(ProductionScheduleVersion.get(version_id))
        self.assertIsNone(ProductionScheduleVersion.get(derived_id))

    def test_remove_project_with_a_grouped_search_filter(self):
        # Regression: the search filter groups of the project were deleted
        # before the filters they hold, which the foreign key refused. A
        # group takes its filters with it, even one set on no project.
        project_id = str(self.project.id)
        group = SearchFilterGroup.create(
            list_type="asset", name="Props", project_id=self.project.id
        )
        removed = [(SearchFilterGroup, str(group.id))]
        for filter_project_id in [self.project.id, None]:
            search_filter = SearchFilter.create(
                list_type="asset",
                name="Chairs",
                search_query="chair",
                project_id=filter_project_id,
                search_filter_group_id=group.id,
            )
            removed.append((SearchFilter, str(search_filter.id)))

        cascade_deletion_service.remove_project(project_id)

        self.assertIsNone(Project.get(project_id))
        for model, row_id in removed:
            self.assertIsNone(model.get(row_id), model.__name__)

    def test_remove_project_with_an_applied_production_schedule_version(
        self,
    ):
        # Regression: applying a version points the project at it, and that
        # reference blocked the deletion of the version, hence of the
        # project, until the key got its SET NULL rule.
        project_id = str(self.project.id)
        version = ProductionScheduleVersion.create(
            name="v1", project_id=self.project.id
        )
        self.project.update({"from_schedule_version_id": version.id})
        version_id = str(version.id)

        cascade_deletion_service.remove_project(project_id)

        self.assertIsNone(Project.get(project_id))
        self.assertIsNone(ProductionScheduleVersion.get(version_id))

    def test_remove_project_leaves_the_other_productions_alone(self):
        """
        remove_project walks a dozen tables, each scoped to the production
        it was given. One row of every shape lives in a second production
        here, and all of them must survive.
        """
        self.generate_fixture_project_standard()
        other_asset = self.generate_fixture_asset(
            "Car", project_id=self.project_standard.id
        )
        other_task = self.generate_fixture_task(
            name="other", entity_id=other_asset.id
        )
        other_task.update({"project_id": self.project_standard.id})
        other_preview = PreviewFile.create(
            name="other.png",
            revision=1,
            extension="png",
            task_id=other_task.id,
            person_id=self.person.id,
        )
        other_version = ProductionScheduleVersion.create(
            name="v1", project_id=self.project_standard.id
        )
        # The version rows are deleted by project id, but the task links
        # and the self references are broken by the id list built above
        # them, which is scoped separately.
        other_link = ProductionScheduleVersionTaskLink.create(
            production_schedule_version_id=other_version.id,
            task_id=other_task.id,
        )
        self.generate_fixture_output_type()
        other_output = self.generate_fixture_output_file(task=other_task)
        # The filters held by a group are deleted through a join on the
        # group table, scoped by the project of the group.
        other_group = SearchFilterGroup.create(
            list_type="asset",
            name="Props",
            project_id=self.project_standard.id,
        )
        other_filter = SearchFilter.create(
            list_type="asset",
            name="Chairs",
            search_query="chair",
            project_id=self.project_standard.id,
            search_filter_group_id=other_group.id,
        )
        survivors = [
            (Task, str(other_task.id)),
            (PreviewFile, str(other_preview.id)),
            (ProductionScheduleVersion, str(other_version.id)),
            (ProductionScheduleVersionTaskLink, str(other_link.id)),
            (OutputFile, str(other_output.id)),
            (SearchFilterGroup, str(other_group.id)),
            (SearchFilter, str(other_filter.id)),
        ]

        cascade_deletion_service.remove_project(str(self.project.id))

        for model, row_id in survivors:
            self.assertIsNotNone(model.get(row_id), model.__name__)
        self.assertIsNotNone(Project.get(str(self.project_standard.id)))

    def test_remove_project_with_assets_used_elsewhere(self):
        """
        The production lends an asset to another one, has subscriptions and
        asset instances: each of them made the removal stop halfway.
        """
        self.generate_fixture_project_standard()
        self.generate_fixture_sequence_standard()
        borrower = self.generate_fixture_shot(
            "Borrower", sequence_id=self.sequence_standard.id
        )
        borrower.update({"project_id": self.project_standard.id})
        borrower_id = str(borrower.id)
        breakdown_service.create_casting_link(borrower_id, str(self.asset.id))
        borrower.update({"nb_entities_out": 1})
        scene = self.generate_fixture_scene()
        instance = self.generate_fixture_scene_asset_instance(scene=scene)
        borrower.instance_casting.append(instance)
        borrower.save()
        Subscription.create(
            person_id=self.person.id,
            entity_id=self.sequence.id,
            task_type_id=self.task_type.id,
        )

        cascade_deletion_service.remove_project(str(self.project.id))

        self.assertIsNone(Project.get(str(self.project.id)))
        self.assertEqual(Entity.get(borrower_id).nb_entities_out, 0)
        self.assertEqual(AssetInstance.query.count(), 0)


class RemovePersonTestCase(DeletionTestCase):
    def generate_search_filter_group(self, person):
        return SearchFilterGroup.create(
            list_type="asset",
            name="Props",
            is_shared=True,
            person_id=person.id,
            project_id=self.project.id,
        )

    def generate_search_filter(self, person, group):
        return SearchFilter.create(
            list_type="asset",
            name="Chairs",
            search_query="chair",
            is_shared=True,
            person_id=person.id,
            project_id=self.project.id,
            search_filter_group_id=group.id,
        )

    def test_remove_person_with_a_comment_removed_meanwhile(self):
        # KITSU-API-4XC: a comment gone during the loop raised
        # ObjectDeletedError and aborted the removal of the person.
        person = Person.create(first_name="Jane", last_name="Doe")
        person_id = str(person.id)
        comment_ids = [
            self.generate_fixture_comment(person=person.serialize())["id"]
            for _ in range(2)
        ]
        remove_comment = deletion_service.remove_comment

        def remove_with_a_concurrent_deletion(comment_id):
            # As another session would: the loaded comment stays in this one.
            Comment.query.filter(
                Comment.id.in_(comment_ids), Comment.id != comment_id
            ).delete(synchronize_session=False)
            db.session.commit()
            return remove_comment(comment_id)

        with patch.object(
            deletion_service,
            "remove_comment",
            side_effect=remove_with_a_concurrent_deletion,
        ):
            cascade_deletion_service.remove_person(person_id)

        self.assertIsNone(Person.get(person_id))

    def test_the_tasks_lose_the_time_of_a_removed_person(self):
        task_id = str(self.task.id)
        person = Person.create(first_name="Jane", last_name="Doe")
        for person_id, duration in [(person.id, 100), (self.person.id, 40)]:
            time_spents_service.create_or_update_time_spent(
                task_id, str(person_id), "2024-01-03", duration
            )
        self.assertEqual(Task.get(task_id).duration, 140)

        cascade_deletion_service.remove_person(str(person.id))

        self.assertEqual(Task.get(task_id).duration, 40)

    def test_remove_person_with_a_grouped_search_filter(self):
        """
        Regression: the search filter groups of the person were deleted
        before the filters they hold, which the foreign key refused. A
        shared group may hold the filter of someone else: it stays, out of
        the group, as when the group is removed on its own. The groups of
        the others stay.
        """
        person = Person.create(first_name="Jane", last_name="Doe")
        group = self.generate_search_filter_group(person)
        own_filter = self.generate_search_filter(person, group)
        other_filter = self.generate_search_filter(self.person, group)
        other_group = self.generate_search_filter_group(self.person)
        kept_filter = self.generate_search_filter(self.person, other_group)
        removed = [
            (Person, str(person.id)),
            (SearchFilterGroup, str(group.id)),
            (SearchFilter, str(own_filter.id)),
        ]
        kept = [
            (SearchFilter, str(other_filter.id)),
            (SearchFilterGroup, str(other_group.id)),
            (SearchFilter, str(kept_filter.id)),
        ]

        cascade_deletion_service.remove_person(str(person.id))

        for model, row_id in removed:
            self.assertIsNone(model.get(row_id), model.__name__)
        for model, row_id in kept:
            self.assertIsNotNone(model.get(row_id), model.__name__)
        self.assertIsNone(SearchFilter.get(kept[0][1]).search_filter_group_id)

    def test_a_protected_account_is_not_removed(self):
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        config.PROTECTED_ACCOUNTS = [self.person.email]
        person_id = str(self.person.id)

        self.assertRaises(
            PersonInProtectedAccounts,
            cascade_deletion_service.remove_person,
            person_id,
        )
        self.assertIsNotNone(Person.get(person_id))

    def test_a_forced_removal_keeps_the_files_of_the_person(self):
        """
        The files, the tasks and the comments of others outlive the person:
        only the links to the person go.
        """
        person_id = str(self.person.id)
        self.task.update({"assigner_id": self.person.id})
        comment_id = self.generate_fixture_comment(
            person=self.assigner.serialize()
        )["id"]
        comment = Comment.get(comment_id)
        comment.acknowledgements = [self.person]
        comment.save()
        self.generate_fixture_output_type()
        files = [
            (WorkingFile, str(self.generate_fixture_working_file().id)),
            (OutputFile, str(self.generate_fixture_output_file().id)),
            (PreviewFile, str(self.generate_fixture_preview_file().id)),
        ]
        task_id = str(self.task.id)

        cascade_deletion_service.remove_person(person_id, force=True)

        self.assertIsNone(Person.get(person_id))
        for model, row_id in files:
            row = model.get(row_id)
            self.assertIsNotNone(row, model.__name__)
            self.assertIsNone(row.person_id, model.__name__)
        task = Task.get(task_id)
        self.assertIsNone(task.assigner_id)
        self.assertEqual(task.assignees, [])
        self.assertEqual(Comment.get(comment_id).acknowledgements, [])

    def test_every_reference_to_the_person_is_handled(self):
        """
        One row for each table that points to a person and that outlives
        the comments and the tasks. A forgotten table refuses the removal
        of the person after the rest of their data is gone.
        """
        person_id = str(self.person.id)
        self.generate_fixture_day_off("2026-01-05")
        self.asset.update({"created_by": person_id})
        playlist = self.generate_fixture_playlist("Dailies")
        Playlist.get(playlist["id"]).update({"created_by": person_id})
        PlaylistShareLink.create(
            token="token", playlist_id=playlist["id"], created_by=person_id
        )
        comment_id = self.generate_fixture_comment(
            person=self.generate_fixture_assigner().serialize()
        )["id"]
        comment = Comment.get(comment_id)
        comment.mentions = [self.person]
        comment.editor_id = person_id
        comment.save()
        version = EntityVersion.create(
            name="v1", entity_id=self.asset.id, person_id=person_id
        )
        News.create(
            author_id=person_id,
            task_id=self.task.id,
            created_at="2026-01-05T10:00:00",
        )
        chat = Chat.create(object_id=self.asset.id, object_type="entity")
        chat.participants = [self.person]
        chat.save()
        chats_service.create_chat_message(str(chat.id), person_id, "Hello")
        budget = Budget.create(
            project_id=self.project.id, name="Budget", revision=1
        )
        entry = BudgetEntry.create(
            budget_id=budget.id,
            department_id=self.department.id,
            person_id=person_id,
            start_date="2026-01-01",
            months_duration=1,
            daily_salary=100,
        )

        cascade_deletion_service.remove_person(person_id)

        self.assertIsNone(Person.get(person_id))
        self.assertIsNone(Entity.get(self.asset.id).created_by)
        self.assertIsNone(Playlist.get(playlist["id"]).created_by)
        self.assertIsNone(EntityVersion.get(version.id).person_id)
        self.assertIsNone(BudgetEntry.get(entry.id).person_id)
        self.assertEqual(Comment.get(comment_id).mentions, [])
        self.assertEqual(DayOff.query.count(), 0)

    def test_remove_person_keeps_the_plugin_rows(self):
        # Regression: a ticket or a whiteboard of the person refused the
        # removal, after the removal of the comments and the time spents.
        tickets = self.create_plugin_table("ticket", "person")
        person_id = self.person.id
        other_id = self.generate_fixture_assigner().id
        self.create_plugin_rows(tickets, person_id, other_id)

        cascade_deletion_service.remove_person(str(person_id))

        self.assertIsNone(Person.get(person_id))
        self.assertEqual(
            self.get_plugin_rows(tickets),
            {person_id: None, other_id: other_id},
        )

    def test_without_force_the_plugin_rows_stay(self):
        reviews = self.create_plugin_table("review", "person", nullable=False)
        tickets = self.create_plugin_table("ticket", "person")
        # A person with no other data.
        person_id = self.generate_fixture_person(email="new@example.com").id
        for table in [reviews, tickets]:
            self.create_plugin_rows(table, person_id)

        # One row is enough to refuse the removal, even with an optional key.
        for table in [reviews, tickets]:
            self.spare_fixtures_from_rollbacks()
            with self.assertRaises(ModelWithRelationsDeletionException):
                cascade_deletion_service.remove_person(
                    str(person_id), force=False
                )
            self.assertEqual(
                self.get_plugin_rows(table), {person_id: person_id}
            )
            db.session.execute(table.delete())

        cascade_deletion_service.remove_person(str(person_id), force=False)
        self.assertIsNone(Person.get(person_id))

    def test_a_failed_removal_keeps_the_plugin_references(self):
        tickets = self.create_plugin_table("ticket", "person")
        person_id = self.person.id
        self.create_plugin_rows(tickets, person_id)
        self.create_other_row("person", person_id)
        self.spare_fixtures_from_rollbacks()

        with self.assertRaises(ModelWithRelationsDeletionException):
            cascade_deletion_service.remove_person(str(person_id))

        self.assertEqual(self.get_plugin_rows(tickets), {person_id: person_id})

    def test_a_plugin_can_refuse_to_lose_its_reference(self):
        tickets = self.create_plugin_table("ticket", "person")
        db.session.execute(
            text(
                "ALTER TABLE plugin_test_ticket"
                " ADD CHECK (parent_id IS NOT NULL)"
            )
        )
        person_id = self.person.id
        self.create_plugin_rows(tickets, person_id)
        self.spare_fixtures_from_rollbacks()

        with self.assertRaises(ModelWithRelationsDeletionException):
            cascade_deletion_service.remove_person(str(person_id))

        self.assertIsNotNone(Person.get(person_id))


class RemoveEntityWithPluginRowsTestCase(DeletionTestCase):
    """
    A ticket of a plugin can point to any entity and to any task. Each
    entity removal must clear these references.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_episode()
        self.generate_fixture_sequence(episode_id=self.episode.id)
        self.generate_fixture_shot()
        self.generate_fixture_shot_task()
        self.generate_fixture_scene()
        self.generate_fixture_edit(parent_id=self.episode.id)
        self.concept = Entity.get(
            concepts_service.create_concept(self.project.id, "Mood")["id"]
        )
        self.tickets = self.create_plugin_table("ticket", "entity")

    def test_remove_entity_keeps_the_plugin_rows(self):
        for name in ENTITY_NAMES:
            with self.subTest(name):
                entity_id = getattr(self, name).id
                self.create_plugin_rows(self.tickets, entity_id)
                remove = getattr(cascade_deletion_service, f"remove_{name}")

                remove(str(entity_id), force=True)

                self.assertIsNone(Entity.get(entity_id))
                self.assertIsNone(
                    self.get_plugin_rows(self.tickets)[entity_id]
                )

    def test_a_failed_removal_keeps_the_plugin_references(self):
        for name in ENTITY_NAMES:
            with self.subTest(name):
                entity_id = getattr(self, name).id
                remove = getattr(cascade_deletion_service, f"remove_{name}")
                self.create_plugin_rows(self.tickets, entity_id)
                self.create_other_row("entity", entity_id)
                self.spare_fixtures_from_rollbacks()

                with suppress(
                    IntegrityError, ModelWithRelationsDeletionException
                ):
                    remove(str(entity_id), force=True)

                self.assertEqual(
                    self.get_plugin_rows(self.tickets)[entity_id], entity_id
                )
                # A parent can only go after its children.
                db.session.execute(text("DELETE FROM other"))
                remove(str(entity_id), force=True)

    def test_without_force_the_plugin_rows_stay(self):
        # Only a manager can force a removal: without force, the plugin rows
        # of the other persons must stay.
        for task in [self.task, self.shot_task]:
            deletion_service.remove_task(str(task.id), force=True)
        reviews = self.create_plugin_table("review", "entity", nullable=False)
        for name in ENTITY_NAMES:
            with self.subTest(name):
                entity_id = getattr(self, name).id
                remove = getattr(cascade_deletion_service, f"remove_{name}")
                for table in [reviews, self.tickets]:
                    self.create_plugin_rows(table, entity_id)
                self.spare_fixtures_from_rollbacks()

                with suppress(
                    IntegrityError, ModelWithRelationsDeletionException
                ):
                    remove(str(entity_id))

                self.assertIsNotNone(Entity.get(entity_id))
                for table in [reviews, self.tickets]:
                    self.assertEqual(
                        self.get_plugin_rows(table), {entity_id: entity_id}
                    )

                # The key of a ticket is optional. The ticket still refuses the
                # removal of an entity that can have children.
                is_refused = name in ["scene", "sequence", "episode"]
                db.session.execute(reviews.delete())
                self.spare_fixtures_from_rollbacks()
                with suppress(ModelWithRelationsDeletionException):
                    remove(str(entity_id))

                self.assertEqual(
                    self.get_plugin_rows(self.tickets),
                    {entity_id: entity_id if is_refused else None},
                )
                db.session.execute(self.tickets.delete())
                if is_refused:
                    remove(str(entity_id))
                self.assertIsNone(Entity.get(entity_id))

    def test_a_plugin_can_refuse_to_lose_its_reference(self):
        db.session.execute(
            text(
                "ALTER TABLE plugin_test_ticket"
                " ADD CHECK (parent_id IS NOT NULL)"
            )
        )
        parent = self.sequence
        episode = self.generate_fixture_episode("E02")
        sequence = self.generate_fixture_sequence("S02")
        self.create_plugin_rows(
            self.tickets, self.scene.id, sequence.id, episode.id
        )
        sequence.update({"parent_id": None})
        self.spare_fixtures_from_rollbacks()

        for name, remove, entity in [
            ("scene", cascade_deletion_service.remove_sequence, parent),
            ("sequence", cascade_deletion_service.remove_sequence, sequence),
            ("episode", cascade_deletion_service.remove_episode, episode),
        ]:
            with self.subTest(name):
                entity_id = str(entity.id)
                with self.assertRaises(ModelWithRelationsDeletionException):
                    remove(entity_id, force=True)
                self.assertIsNotNone(Entity.get(entity_id))

    def test_remove_episode_keeps_the_plugin_rows_of_its_tree(self):
        task_tickets = self.create_plugin_table("task_ticket", "task")
        task_id = self.shot_task.id
        entity_ids = [self.episode.id, self.sequence.id, self.shot.id]
        self.create_plugin_rows(task_tickets, task_id)
        self.create_plugin_rows(self.tickets, *entity_ids)

        cascade_deletion_service.remove_episode(
            str(self.episode.id), force=True
        )

        self.assertEqual(self.get_plugin_rows(task_tickets), {task_id: None})
        self.assertEqual(
            self.get_plugin_rows(self.tickets), dict.fromkeys(entity_ids)
        )


class EditRemovalTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_episode()
        self.generate_fixture_edit(parent_id=self.episode.id)
        self.generate_fixture_asset()

    def the_chain_a_task_needs(self):
        self.generate_fixture_person()
        self.generate_fixture_assigner()
        self.generate_fixture_department()
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()

    def test_remove_edit_with_a_task_cancels_it(self):
        # An edit someone has worked on is canceled rather than deleted.
        self.the_chain_a_task_needs()
        self.generate_fixture_edit_task()

        cascade_deletion_service.remove_edit(str(self.edit.id))

        self.assertTrue(edits_service.get_edit(self.edit.id)["canceled"])

    def test_remove_edit_with_a_task_can_be_forced(self):
        self.the_chain_a_task_needs()
        self.generate_fixture_edit_task()

        cascade_deletion_service.remove_edit(str(self.edit.id), force=True)

        with pytest.raises(EditNotFoundException):
            edits_service.get_edit(self.edit.id)

    def test_remove_edit(self):
        edit_id = str(self.edit.id)
        self.assertIsNotNone(edit_id)
        edits_service.get_edit(edit_id)

        cascade_deletion_service.remove_edit(edit_id)
        with pytest.raises(EditNotFoundException):
            edits_service.get_edit(edit_id)

    def test_remove_edit_deletes_schedule_items(self):
        self.generate_fixture_task_type()
        edit_id = str(self.edit.id)
        schedule_item = ScheduleItem.create(
            project_id=self.project.id,
            task_type_id=self.task_type.id,
            object_id=self.edit.id,
        )
        schedule_item_id = schedule_item.id

        cascade_deletion_service.remove_edit(edit_id)
        self.assertIsNone(ScheduleItem.get(schedule_item_id))


class ShotRemovalTestCase(ShotsTestCase):
    """
    Removing an entity that other rows still point at. A shot that carries
    tasks is canceled rather than deleted, unless the caller forces it.
    """

    def test_a_shot_with_no_task_is_deleted(self):
        """
        The casting of a shot points at it from a link table: leaving the
        links behind would keep the asset cast in a shot that no longer
        exists, and the delete would fail on the foreign key anyway.
        """
        shot_id = str(self.shot.id)
        breakdown_service.create_casting_link(shot_id, str(self.asset.id))

        cascade_deletion_service.remove_shot(shot_id)

        with pytest.raises(ShotNotFoundException):
            shots_service.get_shot(shot_id)
        self.assertEqual(
            EntityLink.query.filter_by(entity_in_id=shot_id).count(), 0
        )

    def test_a_shot_with_tasks_is_canceled(self):
        self.generate_shot_task()
        shot_id = str(self.shot.id)

        cascade_deletion_service.remove_shot(shot_id)

        self.assertTrue(shots_service.get_shot(shot_id)["canceled"])

    def test_a_forced_removal_takes_the_tasks_with_it(self):
        self.generate_shot_task()
        shot_id = str(self.shot.id)

        cascade_deletion_service.remove_shot(shot_id, force=True)

        with pytest.raises(ShotNotFoundException):
            shots_service.get_shot(shot_id)
        self.assertEqual(Task.query.filter_by(entity_id=shot_id).count(), 0)

    def test_a_forced_removal_skips_a_task_deleted_meanwhile(self):
        """
        Another request may delete a task of the shot while the removal
        walks them. Every removal commits, which expires the instances left
        to walk: reading the id of the deleted one reloaded a missing row
        and raised ObjectDeletedError.
        """
        self.generate_fixture_task_status()
        self.generate_fixture_task_type()
        shot_id = str(self.shot.id)
        # No assignee, so that a plain DELETE can take either of them.
        for task_type in [self.task_type_layout, self.task_type_animation]:
            Task.create(
                name=task_type.name,
                project_id=self.project.id,
                task_type_id=task_type.id,
                task_status_id=self.task_status.id,
                entity_id=self.shot.id,
            )
        remove_task = deletion_service.remove_task

        def delete_the_other_task_first(
            task_id, force=False, restore_main=True
        ):
            # Straight on the table, out of sight of the session, as the
            # other request does.
            db.session.execute(
                text(
                    "DELETE FROM task "
                    "WHERE entity_id = :shot_id AND id != :task_id"
                ),
                {"shot_id": shot_id, "task_id": str(task_id)},
            )
            db.session.commit()
            return remove_task(task_id, force=force, restore_main=restore_main)

        with patch.object(
            deletion_service,
            "remove_task",
            side_effect=delete_the_other_task_first,
        ):
            cascade_deletion_service.remove_shot(shot_id, force=True)

        with pytest.raises(ShotNotFoundException):
            shots_service.get_shot(shot_id)
        self.assertEqual(Task.query.filter_by(entity_id=shot_id).count(), 0)

    def test_a_scene_is_deleted(self):
        scene_id = str(self.scene.id)
        cascade_deletion_service.remove_scene(scene_id)
        with pytest.raises(SceneNotFoundException):
            shots_service.get_scene(scene_id)

    def test_a_sequence_still_holding_shots_is_not_removed(self):
        """
        Without force the caller is told, rather than left with a branch of
        the production hanging from nothing.

        Nothing is read back afterwards: the rolled back delete takes the
        fixtures of this test with it, since they were never committed.
        """
        self.assertRaises(
            ModelWithRelationsDeletionException,
            cascade_deletion_service.remove_sequence,
            str(self.sequence.id),
        )

    def test_a_forced_sequence_removal_takes_its_children_with_it(self):
        """
        Scenes hang from a sequence too: walking its children as if they
        were all shots raises halfway through, after part of the sequence
        is already gone.
        """
        sequence_id = str(self.sequence.id)
        shot_id = str(self.shot.id)
        scene_id = str(self.scene.id)

        cascade_deletion_service.remove_sequence(sequence_id, force=True)

        with pytest.raises(SequenceNotFoundException):
            shots_service.get_sequence(sequence_id)
        with pytest.raises(ShotNotFoundException):
            shots_service.get_shot(shot_id)
        with pytest.raises(SceneNotFoundException):
            shots_service.get_scene(scene_id)

    def test_a_forced_sequence_removal_takes_a_scene_in_use(self):
        """
        A scene that carries a task or an instance was only canceled, then
        its sequence was refused once the shots were gone.
        """
        self.generate_shot_task()
        sequence_id = str(self.sequence.id)
        scene_id = str(self.scene.id)
        self.generate_fixture_task(name="scene", entity_id=self.scene.id)
        instance = self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(self.shot, instance)
        EntityVersion.create(name="v1", entity_id=self.sequence.id)

        cascade_deletion_service.remove_sequence(sequence_id, force=True)

        self.assertIsNone(Entity.get(sequence_id))
        self.assertIsNone(Entity.get(scene_id))

    def test_an_asset_with_instances_is_removed(self):
        instance = self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(self.shot, instance)
        asset_id = str(self.asset.id)

        cascade_deletion_service.remove_asset(asset_id)

        self.assertIsNone(Entity.get(asset_id))
        self.assertEqual(Entity.get(self.shot.id).instance_casting, [])

    def test_a_removed_asset_leaves_the_count_of_its_episode(self):
        asset_id = str(self.asset.id)
        breakdown_service.update_casting(
            str(self.episode.id), [{"asset_id": asset_id, "nb_occurences": 1}]
        )
        self.assertEqual(Entity.get(self.episode.id).nb_entities_out, 1)

        cascade_deletion_service.remove_asset(asset_id)

        self.assertEqual(Entity.get(self.episode.id).nb_entities_out, 0)

    def test_an_edit_and_a_concept_with_an_output_file_are_removed(self):
        self.generate_shot_task()
        self.generate_fixture_output_type()
        self.generate_fixture_software()
        edit = self.generate_fixture_edit()
        concept = Entity.create(
            name="Concept",
            project_id=self.project.id,
            entity_type_id=entity_types_service.get_concept_type()["id"],
        )
        for entity, remove in [
            (edit, cascade_deletion_service.remove_edit),
            (concept, cascade_deletion_service.remove_concept),
        ]:
            entity_id = str(entity.id)
            output_file = self.generate_fixture_output_file(
                task=self.shot_task, name=entity.name
            )
            output_file.update({"entity_id": entity_id})
            remove(entity_id)
            self.assertIsNone(Entity.get(entity_id))


class RemoveProjectCastingTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_project_closed()

    def test_a_project_with_a_casting_is_removed(self):
        self.generate_fixture_asset_type()
        self.generate_fixture_asset_types()
        self.generate_assigned_task()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        breakdown_service.create_casting_link(self.shot.id, self.asset.id)

        project_id = str(self.project.id)
        cascade_deletion_service.remove_project(project_id)
        self.assertIsNone(Project.get(project_id))
