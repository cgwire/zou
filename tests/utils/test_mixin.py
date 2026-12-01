import unittest

from zou.app import app
from zou.app.exceptions import WrongParameterException
from zou.app.mixin import ArgsMixin


class ArgsMixinTestCase(unittest.TestCase):
    """
    get_args reads query parameters from descriptors of one to five
    elements. The one element form is a list holding the name only.
    """

    def test_every_descriptor_shape_reads_the_parameter(self):
        with app.test_request_context("/?name=Tree&limit=3&flag=true"):
            args = ArgsMixin().get_args(
                [
                    ["name"],
                    ("limit", 0),
                    ("flag", False, False, bool),
                    "missing",
                ]
            )
        self.assertEqual(args["name"], "Tree")
        self.assertEqual(args["limit"], "3")
        self.assertTrue(args["flag"])
        self.assertIsNone(args["missing"])

    def test_a_wrong_date_names_its_parameter(self):
        with app.test_request_context("/?due_date=tomorrow"):
            with self.assertRaises(WrongParameterException) as context:
                ArgsMixin().get_date_parameter("due_date")
        self.assertIn(
            "for due_date argument. Expected", str(context.exception)
        )

    def test_a_project_id_that_is_not_an_id_is_refused(self):
        with app.test_request_context("/?project_id=not-a-uuid"):
            with self.assertRaises(WrongParameterException):
                ArgsMixin().get_project_id()
