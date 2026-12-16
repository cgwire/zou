from tests.base import ApiDBTestCase
from zou.app.models.metadata_descriptor import MetadataDescriptor
from zou.app.services import (
    metadata_descriptors_service,
    persons_service,
    projects_service,
)
from zou.app.utils import fields


class MetadataTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset()
        self.generate_fixture_metadata_descriptor()

    def test_get_metadata_descriptors(self):
        descriptors = self.get("data/metadata-descriptors")
        self.assertEqual(len(descriptors), 1)

    def add_published_descriptor(self):
        return metadata_descriptors_service.add_metadata_descriptor(
            self.project.id, "Asset", "Delivery", "string", [], True
        )

    def test_a_client_lists_the_published_descriptors_only(self):
        # The read check meant to refuse a vendor returned instead of
        # raising: every member listed all the descriptors of their
        # productions, the ones kept to the studio included.
        published = self.add_published_descriptor()
        client_id = self.generate_fixture_user_client()["id"]
        projects_service.add_team_member(self.project.id, client_id)
        self.log_in_client()

        descriptors = self.get("data/metadata-descriptors")

        self.assertEqual(
            [descriptor["id"] for descriptor in descriptors],
            [published["id"]],
        )
        # The query string filters cannot reach the ones left out.
        descriptors = self.get(
            f"data/metadata-descriptors?project_id={self.project.id}"
            "&field_name=contractor"
        )
        self.assertEqual(descriptors, [])

    def test_a_client_on_the_project_lists_the_published_descriptors(self):
        published = self.add_published_descriptor()
        manager_id = self.generate_fixture_user_manager()["id"]
        projects_service.add_team_member(
            self.project.id, manager_id, role="client"
        )
        self.log_in_manager()

        descriptors = self.get("data/metadata-descriptors")

        self.assertEqual(
            [descriptor["id"] for descriptor in descriptors],
            [published["id"]],
        )

    def test_a_vendor_lists_the_descriptors_of_their_departments(self):
        self.generate_fixture_department()
        theirs = metadata_descriptors_service.add_metadata_descriptor(
            self.project.id,
            "Asset",
            "Rig",
            "string",
            [],
            False,
            [str(self.department.id)],
        )
        metadata_descriptors_service.add_metadata_descriptor(
            self.project.id,
            "Asset",
            "Layout",
            "string",
            [],
            False,
            [str(self.department_animation.id)],
        )
        vendor_id = self.generate_fixture_user_vendor()["id"]
        projects_service.add_team_member(self.project.id, vendor_id)
        persons_service.add_to_department(str(self.department.id), vendor_id)
        self.log_in_vendor()

        descriptors = self.get("data/metadata-descriptors")

        self.assertEqual(
            {descriptor["id"] for descriptor in descriptors},
            {str(self.meta_descriptor.id), theirs["id"]},
        )

    def test_get_metadata_descriptor(self):
        descriptor = self.get_first("data/metadata-descriptors")
        descriptor_again = self.get(
            f"data/metadata-descriptors/{descriptor['id']}"
        )
        self.assertEqual(descriptor, descriptor_again)
        self.get_404(f"data/metadata-descriptors/{fields.gen_uuid()}")

    def test_create_metadata_descriptor(self):
        data = {
            "name": "Descriptor test",
            "field_name": "descriptor-test",
            "data_type": "string",
            "entity_type": "Asset",
            "project_id": self.project.id,
        }
        descriptor = self.post("data/metadata-descriptors", data)
        self.assertIsNotNone(descriptor["id"])
        descriptors = self.get("data/metadata-descriptors")
        self.assertEqual(len(descriptors), 2)
        data = {
            "name": "Descriptor test 2",
            "field_name": "descriptor-test",
            "data_type": "wrongdatatype",
            "entity_type": "Asset",
            "project_id": self.project.id,
        }
        descriptor = self.post("data/metadata-descriptors", data, 400)

    def test_update_metadatad_descriptor(self):
        descriptor = self.get_first("data/metadata-descriptors")
        data = {"name": "Descriptor test update"}
        self.put(f"data/metadata-descriptors/{descriptor['id']}", data)
        descriptor_again = self.get(
            f"data/metadata-descriptors/{descriptor['id']}"
        )
        self.assertEqual(data["name"], descriptor_again["name"])
        self.put_404(f"data/metadata-descriptors/{fields.gen_uuid()}", data)
        data = {"data_type": "wrongdatatype"}
        self.put(f"data/metadata-descriptors/{descriptor['id']}", data, 400)

    def test_a_descriptor_cannot_take_the_key_of_a_built_in_field(self):
        # This route takes the field name as is: on the key of a built-in
        # field, an entity column shared its values.
        data = {
            "name": "Resolution",
            "field_name": "resolution",
            "data_type": "string",
            "entity_type": "Shot",
            "project_id": self.project.id,
        }
        self.post("data/metadata-descriptors", data, 400)
        self.put(
            f"data/metadata-descriptors/{self.meta_descriptor.id}",
            {"field_name": "fps"},
            400,
        )
        descriptor = self.post(
            "data/metadata-descriptors", {**data, "entity_type": "Project"}
        )
        self.assertEqual(descriptor["field_name"], "resolution")

    def test_a_descriptor_on_the_key_of_a_built_in_field_stays_editable(
        self,
    ):
        legacy = MetadataDescriptor.create(
            project_id=self.project.id,
            entity_type="Shot",
            name="Resolution",
            data_type="string",
            field_name="resolution",
        )
        descriptor = self.put(
            f"data/metadata-descriptors/{legacy.id}",
            {"field_name": "resolution", "for_client": True},
        )
        self.assertTrue(descriptor["for_client"])

    def test_an_updated_descriptor_lists_its_departments(self):
        self.generate_fixture_department()
        department_id = str(self.department.id)
        descriptor = self.put(
            f"data/metadata-descriptors/{self.meta_descriptor.id}",
            {"departments": [department_id]},
        )
        self.assertEqual(descriptor["departments"], [department_id])

    def test_delete_metadadescriptor(self):
        descriptors = self.get("data/metadata-descriptors")
        self.assertEqual(len(descriptors), 1)
        descriptor = descriptors[0]
        self.delete(f"data/metadata-descriptors/{descriptor['id']}")
        self.assertIsNone(MetadataDescriptor.get(descriptor["id"]))
        self.delete(f"data/metadata-descriptors/{fields.gen_uuid()}", 404)

    def test_the_stored_values_follow_the_field_name(self):
        path = f"data/metadata-descriptors/{self.meta_descriptor.id}"
        field_name = self.meta_descriptor.field_name
        self.asset.update({"data": {field_name: "value", "other": 1}})

        self.put(path, {"field_name": "renamed"})
        self.assertEqual(self.asset.data, {"renamed": "value", "other": 1})

        self.delete(path)
        self.assertEqual(self.asset.data, {"other": 1})

    def test_each_write_drops_the_cache_of_the_project(self):
        def get_names():
            return [
                descriptor["name"]
                for descriptor in projects_service.open_projects()[0][
                    "descriptors"
                ]
            ]

        self.assertEqual(len(get_names()), 1)
        descriptor = self.post(
            "data/metadata-descriptors",
            {
                "name": "Cached",
                "field_name": "cached",
                "data_type": "string",
                "entity_type": "Asset",
                "project_id": self.project.id,
            },
        )
        self.assertIn("Cached", get_names())
        path = f"data/metadata-descriptors/{descriptor['id']}"
        self.put(path, {"name": "Other"})
        self.assertIn("Other", get_names())
        self.delete(path)
        self.assertEqual(len(get_names()), 1)

    def test_a_name_or_a_department_out_of_bounds_is_refused(self):
        path = f"data/projects/{self.project.id}/metadata-descriptors"
        data = {"name": "Name", "entity_type": "Asset"}
        self.post(path, {**data, "name": "n" * 200}, 400)
        self.post(path, {**data, "departments": [fields.gen_uuid()]}, 404)
