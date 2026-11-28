from tests.base import ApiDBTestCase
from zou.app.models.hardware_item import HardwareItem
from zou.app.services import departments_service, persons_service


class DepartmentRoutesTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_department()
        self.generate_fixture_software()
        self.hardware_item = HardwareItem.create(
            name="Wacom Tablet", short_name="wacom"
        )

    # --- Software routes ---

    def test_get_all_department_software(self):
        departments_service.add_software_to_department(
            str(self.department.id), str(self.software.id)
        )
        result = self.get("/data/departments/software-licenses")
        self.assertIn(str(self.department.id), result)
        self.assertEqual(len(result[str(self.department.id)]), 1)

    def test_get_all_department_software_empty(self):
        result = self.get("/data/departments/software-licenses")
        self.assertEqual(result, {})

    def test_add_software_to_department(self):
        result = self.post(
            f"/data/departments/{self.department.id}/software-licenses",
            {"software_id": str(self.software.id)},
        )
        self.assertEqual(result["department_id"], str(self.department.id))
        self.assertEqual(result["software_id"], str(self.software.id))
        software_list = departments_service.get_software_for_department(
            str(self.department.id)
        )
        self.assertEqual(len(software_list), 1)
        self.assertEqual(software_list[0]["name"], "Blender")

    def test_get_software_of_department(self):
        # The handler called a service function that does not exist and
        # took one path parameter where the route gives two: 500 whatever
        # the ids.
        departments_service.add_software_to_department(
            str(self.department.id), str(self.software.id)
        )
        result = self.get(
            f"/data/departments/{self.department.id}"
            f"/software-licenses/{self.software.id}"
        )
        self.assertEqual(result["id"], str(self.software.id))
        self.get(
            f"/data/departments/{self.department_animation.id}"
            f"/software-licenses/{self.software.id}",
            404,
        )

    def test_delete_software_from_department(self):
        departments_service.add_software_to_department(
            str(self.department.id), str(self.software.id)
        )
        self.delete(
            f"/data/departments/{self.department.id}"
            f"/software-licenses/{self.software.id}"
        )
        result = departments_service.get_software_for_department(
            str(self.department.id)
        )
        self.assertEqual(result, [])

    # --- Hardware routes ---

    def test_get_all_department_hardware_items(self):
        departments_service.add_hardware_item_to_department(
            str(self.department.id), str(self.hardware_item.id)
        )
        result = self.get("/data/departments/hardware-items")
        self.assertIn(str(self.department.id), result)
        self.assertEqual(len(result[str(self.department.id)]), 1)

    def test_get_all_department_hardware_items_empty(self):
        result = self.get("/data/departments/hardware-items")
        self.assertEqual(result, {})

    def test_add_hardware_item_to_department(self):
        result = self.post(
            f"/data/departments/{self.department.id}/hardware-items",
            {"hardware_item_id": str(self.hardware_item.id)},
        )
        self.assertEqual(result["department_id"], str(self.department.id))
        self.assertEqual(
            result["hardware_item_id"], str(self.hardware_item.id)
        )
        items = departments_service.get_hardware_items_for_department(
            str(self.department.id)
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "Wacom Tablet")

    def test_get_department_hardware_item(self):
        path = (
            f"/data/departments/{self.department.id}"
            f"/hardware-items/{self.hardware_item.id}"
        )
        self.get(path, 404)
        departments_service.add_hardware_item_to_department(
            str(self.department.id), str(self.hardware_item.id)
        )
        result = self.get(path)
        self.assertEqual(result["id"], str(self.hardware_item.id))

    def test_delete_hardware_item_from_department(self):
        departments_service.add_hardware_item_to_department(
            str(self.department.id), str(self.hardware_item.id)
        )
        self.delete(
            f"/data/departments/{self.department.id}"
            f"/hardware-items/{self.hardware_item.id}"
        )
        result = departments_service.get_hardware_items_for_department(
            str(self.department.id)
        )
        self.assertEqual(result, [])

    # --- Person routes ---

    def test_get_department_persons(self):
        person = self.generate_fixture_person()
        persons_service.add_to_department(
            str(self.department.id), str(person.id)
        )
        result = self.get(f"/data/departments/{self.department.id}/persons")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], str(person.id))
        self.assertEqual(result[0]["departments"], [str(self.department.id)])

    def test_get_department_persons_empty(self):
        self.generate_fixture_person()
        result = self.get(f"/data/departments/{self.department.id}/persons")
        self.assertEqual(result, [])

    def test_get_department_persons_excludes_other_departments(self):
        person = self.generate_fixture_person()
        persons_service.add_to_department(
            str(self.department.id), str(person.id)
        )
        result = self.get(
            f"/data/departments/{self.department_animation.id}/persons"
        )
        self.assertEqual(result, [])

    def test_get_department_persons_unknown_department(self):
        self.get(
            "/data/departments/8d1ea9e5-4e4c-4e4c-8b2e-4e4c8b2e4e4c/persons",
            404,
        )

    # --- Permissions ---

    def test_department_equipment_writes_refuse_a_manager(self):
        departments_service.add_software_to_department(
            str(self.department.id), str(self.software.id)
        )
        departments_service.add_hardware_item_to_department(
            str(self.department.id), str(self.hardware_item.id)
        )
        self.generate_fixture_user_manager()
        self.log_in_manager()
        path = f"/data/departments/{self.department_animation.id}"
        with self.subTest(route="add software"):
            self.post(
                f"{path}/software-licenses",
                {"software_id": str(self.software.id)},
                403,
            )
        with self.subTest(route="add hardware item"):
            self.post(
                f"{path}/hardware-items",
                {"hardware_item_id": str(self.hardware_item.id)},
                403,
            )
        path = f"/data/departments/{self.department.id}"
        with self.subTest(route="remove software"):
            self.delete(f"{path}/software-licenses/{self.software.id}", 403)
        with self.subTest(route="remove hardware item"):
            self.delete(f"{path}/hardware-items/{self.hardware_item.id}", 403)
        for department_id, count in [
            (self.department.id, 1),
            (self.department_animation.id, 0),
        ]:
            department_id = str(department_id)
            self.assertEqual(
                len(
                    departments_service.get_software_for_department(
                        department_id
                    )
                ),
                count,
            )
            self.assertEqual(
                len(
                    departments_service.get_hardware_items_for_department(
                        department_id
                    )
                ),
                count,
            )

    def test_get_department_persons_hides_the_email_from_a_non_admin(self):
        person = self.generate_fixture_person()
        persons_service.add_to_department(
            str(self.department.id), str(person.id)
        )
        path = f"/data/departments/{self.department.id}/persons"
        self.assertEqual(self.get(path)[0]["email"], person.email)
        self.generate_fixture_user_cg_artist()
        self.log_in_cg_artist()
        (member,) = self.get(path)
        self.assertEqual(member["id"], str(person.id))
        self.assertNotIn("email", member)

    def test_get_department_persons_refuses_a_client(self):
        self.generate_fixture_user_client()
        self.log_in_client()
        self.get(f"/data/departments/{self.department.id}/persons", 403)
