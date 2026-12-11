from tests.base import ApiDBTestCase
from zou.app.models.project_template import ProjectTemplate


class CrudBodyTestCase(ApiDBTestCase):
    """
    The creation and update routes take a JSON object. Most other JSON values
    used to fail inside the update routes, and inside the creation routes
    whose hooks read the body, and answer a 500.
    """

    def setUp(self):
        super().setUp()
        self.generate_base_context()
        self.generate_fixture_asset()

    def check_refused(self, method, path):
        for body in ([1, 2], [], "text", 12, None):
            with self.subTest(path=path, body=body):
                result = method(path, body, 400)
                self.assertEqual(
                    result["message"], "A JSON object is expected."
                )

    def test_create_refuses_a_body_that_is_not_an_object(self):
        for path in (
            "data/project-templates",
            "data/schedule-items",
            "data/task-status",
            "data/tasks",
        ):
            self.check_refused(self.post, path)

    def test_update_refuses_a_body_that_is_not_an_object(self):
        template = ProjectTemplate.create(name="Short Film")
        for path in (
            f"data/entities/{self.asset.id}",
            f"data/projects/{self.project.id}",
            f"data/project-templates/{template.id}",
        ):
            self.check_refused(self.put, path)
