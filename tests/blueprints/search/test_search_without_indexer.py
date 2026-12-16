from unittest import mock

from tests.base import ApiDBTestCase
from zou.app.utils import cache


class SearchWithoutIndexerTestCase(ApiDBTestCase):
    def test_a_search_without_an_indexer_says_so(self):
        extensions = {
            name: extension
            for name, extension in self.flask_app.extensions.items()
            if name != "indexer_client"
        }
        cache.clear()
        with mock.patch.object(self.flask_app, "extensions", extensions):
            result = self.post("data/search", {"query": "tree"}, 400)
        self.assertIn("indexer", result["message"])
