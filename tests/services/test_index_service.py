import unittest
from unittest.mock import MagicMock, patch

import pytest

from tests.base import ApiDBTestCase, indexer_is_up
from tests.services.cases import AssetsTestCase, PersonsTestCase, ShotsTestCase
from zou.app import config, db
from zou.app.indexer import indexing
from zou.app.models.entity import Entity
from zou.app.models.person import Person
from zou.app.services import (
    assets_service,
    cascade_deletion_service,
    index_service,
    persons_service,
    projects_service,
)

# The gate is on the class that talks to the indexer, not on the module: the
# document builders below need no Meilisearch and must run everywhere.
needs_indexer = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not indexer_is_up(),
        reason="Needs a running Meilisearch (integration test)",
    ),
]


class SearchTestCase(ApiDBTestCase):
    pytestmark = needs_indexer

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_character("Sprite")
        self.generate_fixture_asset_character("Cat")
        self.generate_fixture_asset_character("Dog")
        self.generate_fixture_asset_character("Fox")
        self.generate_fixture_asset_character("Lémo")
        self.generate_fixture_asset_character("L'ustensile")
        self.project_ids = [str(self.project.id)]
        self.asset_type_id = str(self.asset_type.id)
        self.wait_for_the_indexer()
        index_service.reset_index()

    def test_search_assets_exact(self):
        self.assertEqual(
            len(index_service.search_assets("rabbit", self.project_ids)), 1
        )

    def test_search_assets_partial(self):
        self.assertEqual(
            len(index_service.search_assets("rabb", self.project_ids)), 1
        )
        self.assertEqual(
            len(index_service.search_assets("usten", self.project_ids)), 1
        )

    def test_search_assets_after_creation(self):
        self.assertEqual(
            index_service.search_assets("girafe", self.project_ids), []
        )

        assets_service.create_asset(
            self.project_id, self.asset_type_id, "Girafe", "", {}
        )

        self.assertEqual(
            len(index_service.search_assets("girafe", self.project_ids)), 1
        )

    def test_search_assets_after_update(self):
        asset = assets_service.create_asset(
            self.project_id, self.asset_type_id, "Girafe", "", {}
        )

        assets_service.update_asset(asset["id"], {"name": "Elephant"})

        self.assertEqual(index_service.search_assets("girafe"), [])
        self.assertEqual(len(index_service.search_assets("elephant")), 1)

    def test_search_assets_after_deletion(self):
        asset = assets_service.create_asset(
            self.project_id, self.asset_type_id, "Girafe", "", {}
        )
        self.assertEqual(len(index_service.search_assets("girafe")), 1)

        cascade_deletion_service.remove_asset(asset["id"])

        self.assertEqual(index_service.search_assets("girafe"), [])

    def test_search_drops_a_hit_whose_row_is_gone(self):
        """
        The index and the database drift apart the moment a row leaves
        without a reindex. The stale hit is dropped rather than answered as
        a half built asset.
        """
        asset = assets_service.create_asset(
            self.project_id, self.asset_type_id, "Girafe", "", {}
        )
        Entity.get(asset["id"]).delete()

        self.assertEqual(index_service.search_assets("girafe"), [])

    def test_search_shots_of_a_tv_show_carry_their_episode(self):
        self.project.update({"production_type": "tvshow"})
        projects_service.clear_project_cache(str(self.project.id))

        shot = index_service.search_shots("P01", self.project_ids)[0]

        self.assertEqual(shot["episode"], self.episode.name)
        self.assertEqual(shot["episode_id"], str(self.episode.id))

    def test_search_shots_of_a_film_carry_no_episode(self):
        shot = index_service.search_shots("P01", self.project_ids)[0]

        self.assertNotIn("episode", shot)


class PrepareDocumentTestCase(ApiDBTestCase):
    """
    The documents pushed to the index. No indexer involved: they are plain
    dicts built from a model, and what a studio can search on is decided
    here rather than in the query.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_person()

    def test_prepare_asset(self):
        asset = self.generate_fixture_asset(name="main_character")
        asset.update({"data": {"size": 3, "handle_in": 5, "handle_out": 80}})

        document = index_service.prepare_asset(asset)

        self.assertEqual(document["id"], str(asset.id))
        # The name is repeated with its separators spelled out, so that a
        # search on "main character" reaches an asset named "main_character",
        # and prefixed with the asset type so that a search on the type
        # reaches its assets.
        self.assertEqual(
            document["name"], "Props main_character main character"
        )
        self.assertEqual(document["project_id"], str(self.project.id))
        # Stored as strings: the index has one type per field. The trim
        # handles are not worth searching on.
        self.assertEqual(document["metadatas"], {"size": "3"})

    def test_prepare_person(self):
        document = index_service.prepare_person(self.person)

        self.assertEqual(document["id"], str(self.person.id))
        self.assertEqual(document["name"], self.person.full_name)

    def test_prepare_shot(self):
        """
        A shot is named after where it sits: the episode and the sequence
        are part of what the studio types to find it, the same way the
        asset type is for an asset.
        """
        self.shot.update(
            {
                "data": {
                    "fps": 25,
                    "handle_in": 5,
                    "max_retakes": 3,
                    "camera": "A",
                }
            }
        )

        document = index_service.prepare_shot(self.shot)

        self.assertEqual(document["id"], str(self.shot.id))
        self.assertEqual(document["name"], "E01 S01 P01 P01")
        self.assertEqual(document["sequence_id"], str(self.sequence.id))
        self.assertEqual(document["episode_id"], str(self.episode.id))
        self.assertEqual(document["project_id"], str(self.project.id))
        # The technical fields are not worth searching on.
        self.assertEqual(document["metadatas"], {"camera": "A"})

    def test_index_assets_sends_one_batch(self):
        asset = self.generate_fixture_asset(name="main_character")
        with patch.object(
            index_service.indexing, "get_index", return_value="assets-index"
        ):
            with patch.object(
                index_service.indexing, "index_documents"
            ) as index_documents:
                documents = index_service.index_assets([asset.id])

        self.assertEqual(
            [document["id"] for document in documents], [str(asset.id)]
        )
        index_documents.assert_called_once_with(
            "assets-index", documents, wait=False
        )

    def test_index_shots_sends_one_batch(self):
        # A bulk import indexes its shots at the end, in one call, without
        # waiting for Meilisearch to process them.
        with patch.object(
            index_service.indexing, "get_index", return_value="shots-index"
        ):
            with patch.object(
                index_service.indexing, "index_documents"
            ) as index_documents:
                documents = index_service.index_shots(
                    [self.shot.id, self.shot.id]
                )

        self.assertEqual(
            [document["id"] for document in documents], [str(self.shot.id)]
        )
        index_documents.assert_called_once_with(
            "shots-index", documents, wait=False
        )

    def test_prepare_shot_outside_an_episode(self):
        # A production that is not a series has sequences and no episode:
        # the generator hangs one off self.episode, so this one is built by
        # hand.
        sequence = Entity.create(
            name="S02",
            project_id=self.project.id,
            entity_type_id=self.sequence_type.id,
        )
        shot = self.generate_fixture_shot("P02", sequence_id=sequence.id)

        document = index_service.prepare_shot(shot)

        self.assertEqual(document["name"], "S02 P02 P02")
        # Null rather than the empty string the two paths below give: the
        # sequence was found and simply has no parent. Nothing filters on
        # this field, so the difference is recorded, not corrected.
        self.assertIsNone(document["episode_id"])

    def test_prepare_shot_with_missing_sequence(self):
        with patch.object(index_service.Entity, "get", return_value=None):
            document = index_service.prepare_shot(self.shot)

        self.assertEqual(document["name"], "P01 P01")
        self.assertEqual(document["sequence_id"], "")
        self.assertEqual(document["episode_id"], "")

    def test_prepare_shot_with_missing_episode(self):
        sequence = self.sequence

        def get(entity_id):
            return sequence if str(entity_id) == str(sequence.id) else None

        with patch.object(index_service.Entity, "get", side_effect=get):
            document = index_service.prepare_shot(self.shot)

        self.assertEqual(document["name"], "S01 P01 P01")
        self.assertEqual(document["sequence_id"], str(self.shot.parent_id))
        self.assertEqual(document["episode_id"], "")


class WithoutIndexerTestCase(ApiDBTestCase):
    """
    Most studios run no Meilisearch. Indexation is a side effect of writes
    it must never break, so every call answers an empty document rather
    than raising.
    """

    def setUp(self):
        super().setUp()

        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_person()

    @pytest.mark.skipif(indexer_is_up(), reason="Needs no running Meilisearch")
    def test_indexing_without_an_indexer_is_a_no_op(self):
        self.assertEqual(index_service.index_asset(self.asset), {})
        self.assertEqual(index_service.index_person(self.person), {})
        self.assertEqual(
            index_service.remove_asset_index(str(self.asset.id)), {}
        )
        self.assertEqual(
            index_service.remove_person_index(str(self.person.id)), {}
        )
        self.assertEqual(index_service.index_assets([self.asset.id]), [])

    def test_an_indexer_that_stops_answering_is_swallowed_too(self):
        """
        A configured Meilisearch that goes down mid-run is the other half of
        the same promise: an unreachable one is logged, never raised, so the
        write that triggered the indexation still goes through.

        The index handle is faked so that this holds whether or not the
        machine running the tests has an indexer.
        """
        with patch.object(
            index_service.indexing, "get_index", return_value=object()
        ):
            with patch.object(
                index_service.indexing,
                "index_documents",
                side_effect=ConnectionError("indexer is down"),
            ):
                self.assertEqual(index_service.index_asset(self.asset), {})
            with patch.object(
                index_service.indexing,
                "remove_document",
                side_effect=ConnectionError("indexer is down"),
            ):
                self.assertEqual(
                    index_service.remove_asset_index(str(self.asset.id)), {}
                )

    def test_an_update_does_not_wait_for_the_indexer(self):
        with (
            patch.object(index_service.indexing, "get_index") as get_index,
            patch.object(index_service.indexing, "get_client") as get_client,
        ):
            assets_service.update_asset(str(self.asset.id), {"name": "Hare"})

        (documents,) = get_index.return_value.add_documents.call_args.args
        self.assertIn("Hare", documents[0]["name"])
        get_index.return_value.delete_document.assert_not_called()
        get_client.assert_not_called()

    def test_a_bulk_indexation_swallows_an_indexer_that_stops_answering(self):
        # A shots import indexes in a finally: a raise there would replace
        # the import answer (the 201, or the 400 naming the failing line).
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        with patch.object(
            index_service.indexing, "get_index", return_value=object()
        ):
            with patch.object(
                index_service.indexing,
                "index_documents",
                side_effect=ConnectionError("indexer is down"),
            ) as index_documents:
                self.assertEqual(index_service.index_shots([self.shot.id]), [])
                index_documents.assert_called_once()

    def test_a_bulk_indexation_of_nothing_leaves_the_indexer_alone(self):
        with patch.object(index_service.indexing, "get_index") as get_index:
            self.assertEqual(index_service.index_shots([]), [])
        get_index.assert_not_called()


class AssetListTestCase(AssetsTestCase):
    def test_get_all_raw_assets(self):
        # The indexer walks every asset of the instance, productions included.
        assets = index_service.get_all_raw_assets()
        self.assertEqual([asset.id for asset in assets], [self.asset.id])


class PersonListTestCase(PersonsTestCase):
    def a_preview_account(self):
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        return Person.create(
            first_name="Preview",
            last_name="Account",
            email="preview-0@preview.kitsu.invalid",
            preview_project_id=self.project.id,
        )

    def indexed_person_ids(self):
        return [
            str(person.id)
            for person in index_service.get_all_raw_active_persons()
        ]

    def test_get_all_raw_active_persons(self):
        persons_service.update_person(self.person_id, {"active": False})
        self.assertNotIn(self.person_id, self.indexed_person_ids())

    def test_guests_and_preview_accounts_stay_out_of_the_index(self):
        guest = self.a_guest()
        preview_account = self.a_preview_account()

        indexed_ids = self.indexed_person_ids()

        self.assertIn(self.person_id, indexed_ids)
        self.assertNotIn(str(guest.id), indexed_ids)
        self.assertNotIn(str(preview_account.id), indexed_ids)

    def test_a_preview_account_is_never_indexed(self):
        self.assertIsNone(index_service.index_person(self.a_preview_account()))


class ListingTestCase(ShotsTestCase):
    def test_every_shot_of_the_instance_is_walked_for_the_index(self):
        # The indexer walks every shot, productions included.
        self.assertEqual(
            [shot.id for shot in index_service.get_all_raw_shots()],
            [self.shot.id],
        )


class SearchPersonsSerializationTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update(
            {
                "phone": "0600000000",
                "daily_salary": 400,
                "totp_secret": "JBSWY3DPEHPK3PXP",
            }
        )

    def search(self, minimal):
        results = [(str(self.person.id), ["john"])]
        with patch.object(
            index_service, "get_person_index", return_value=None
        ):
            with patch(
                "zou.app.indexer.indexing.search", return_value=results
            ):
                return index_service.search_persons("john", minimal=minimal)[0]

    def test_minimal_hides_the_personal_fields(self):
        person = self.search(minimal=True)
        for field in ["email", "phone", "daily_salary", "expiration_date"]:
            self.assertNotIn(field, person)
        self.assertEqual(person["matched_terms"], ["john"])

    def test_admins_still_get_the_full_record(self):
        person = self.search(minimal=False)
        for field in ["email", "phone", "daily_salary"]:
            self.assertIn(field, person)

    def test_secrets_never_come_out(self):
        for minimal in [True, False]:
            person = self.search(minimal=minimal)
            self.assertNotIn("totp_secret", person)
            self.assertNotIn("password", person)


class SearchConnectionTestCase(ApiDBTestCase):
    def test_a_search_holds_no_connection_while_the_indexer_answers(self):
        in_transaction = []

        def get_index(name):
            in_transaction.append(db.session.registry().in_transaction())

        for search in [
            index_service.search_assets,
            index_service.search_shots,
            index_service.search_persons,
        ]:
            Person.query.first()
            self.assertTrue(db.session.registry().in_transaction())
            with (
                patch.object(indexing, "get_index", get_index),
                patch.object(indexing, "search", return_value=[]),
            ):
                search("rabbit")

        self.assertEqual(in_transaction, [False, False, False])


class IndexerClientTestCase(unittest.TestCase):
    def test_client_timeout_is_in_seconds(self):
        with patch.dict(config.INDEXER, {"timeout": 5000}):
            client = indexing.init_client()
        self.assertEqual(client.config.timeout, 5)

    def test_a_search_keeps_to_the_given_projects(self):
        """
        The project filter is what keeps the hits of the other projects
        away from the user: it goes with the query to Meilisearch.
        """
        index = MagicMock()
        index.search.return_value = {"hits": []}
        indexing.search(index, "rabbit", ["project-a", "project-b"])
        self.assertEqual(
            index.search.call_args.args[1].get("filter"),
            "project_id IN [project-a,project-b]",
        )

    def test_a_search_in_no_project_finds_nothing(self):
        index = MagicMock()
        self.assertEqual(indexing.search(index, "rabbit", []), [])
        index.search.assert_not_called()
        index.search.return_value = {"hits": []}
        indexing.search(index, "rabbit")
        self.assertNotIn("filter", index.search.call_args.args[1])


class IndexAfterImportTestCase(ApiDBTestCase):
    """
    The writes that go around the services must also reach the index.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.documents = []
        for name, value in [
            ("get_index", lambda name: name),
            (
                "index_documents",
                lambda index, documents, wait: self.documents.extend(
                    (index, document["id"]) for document in documents
                ),
            ),
        ]:
            patcher = patch.object(indexing, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_only_assets_and_shots_are_indexed(self):
        index_service.index_entities(
            [self.asset.id, self.shot.id, self.sequence.id]
        )
        self.assertEqual(
            self.documents,
            [("assets", str(self.asset.id)), ("shots", str(self.shot.id))],
        )

    def test_a_new_parent_name_reaches_the_shots(self):
        for parent in [self.sequence, self.episode]:
            with self.subTest(parent=parent.name):
                self.documents.clear()
                self.put(f"data/entities/{parent.id}", {"name": "Renamed"})
                self.assertEqual(
                    self.documents, [("shots", str(self.shot.id))]
                )

    def test_a_new_type_name_reaches_the_assets(self):
        path = f"data/entity-types/{self.asset_type.id}"
        self.put(path, {"name": self.asset_type.name})
        self.assertEqual(self.documents, [])
        self.put(path, {"name": "Renamed"})
        self.assertIn(("assets", str(self.asset.id)), self.documents)

    def test_the_kitsu_import_is_indexed(self):
        asset = self.asset.serialize(relations=True)
        self.post("import/kitsu/entities", [asset], 200)
        self.assertEqual(self.documents, [("assets", asset["id"])])
