from tests.base import ApiDBTestCase


class NewsPagingTestCase(ApiDBTestCase):
    def test_a_page_or_a_limit_below_one_is_refused(self):
        self.generate_fixture_project()
        path = f"data/projects/{self.project.id}/news"
        for query in ["limit=0", "limit=-1", "page=0"]:
            with self.subTest(query=query):
                self.get(f"{path}?{query}", 400)
        self.assertEqual(self.get(f"{path}?limit=100000")["limit"], 1000)
