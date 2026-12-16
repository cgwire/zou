import meilisearch
from flask import current_app
from meilisearch.errors import MeilisearchApiError

from zou.app import config
from zou.app.utils import cache


def init_client():
    """
    Return a Meilisearch client built from config.INDEXER.
    """
    protocol = config.INDEXER["protocol"]
    host = config.INDEXER["host"]
    port = config.INDEXER["port"]
    return meilisearch.Client(
        f"{protocol}://{host}:{port}",
        config.INDEXER["key"],
        # INDEXER["timeout"] is in ms, requests reads seconds.
        timeout=config.INDEXER["timeout"] / 1000,
    )


class IndexerNotInitializedError(Exception):
    pass


def get_client():
    """
    Get the Meilisearch client of the current app. Raise
    IndexerNotInitializedError when the app has none.
    """
    try:
        return current_app.extensions["indexer_client"]
    except KeyError:
        raise IndexerNotInitializedError()


def create_index(index_name, searchable_fields=None, filterable_fields=None):
    """
    Get the index, or create it and wait for its creation. Then set its
    searchable fields and its filterable fields, and set name as its
    sortable field.
    """
    if searchable_fields is None:
        searchable_fields = []
    if filterable_fields is None:
        filterable_fields = []
    index = None
    try:
        index = get_index(index_name)
    except MeilisearchApiError:
        pass
    if index is None:
        client = get_client()
        task = client.create_index(index_name, {"primaryKey": "id"})
        client.wait_for_task(
            task.task_uid, timeout_in_ms=config.INDEXER["timeout"]
        )
        index = get_index(index_name)
    index.update_searchable_attributes(searchable_fields)
    index.update_settings(
        {
            "filterableAttributes": filterable_fields,
            "sortableAttributes": [
                "name",
            ],
        }
    )

    return index


@cache.memoize_function(120)
def get_index(index_name):
    """
    Get the index that has the given name.
    """
    index = get_client().get_index(index_name)
    return index


def clear_index(index_name):
    """
    Delete all the documents of the index that has the given name, and
    wait until Meilisearch has done it.
    """
    cache.cache.delete_memoized(get_index, index_name)
    index = get_index(index_name)
    task = index.delete_all_documents()
    get_client().wait_for_task(
        task.task_uid, timeout_in_ms=config.INDEXER["timeout"]
    )
    return index


def index_document(index, document):
    """
    Add the given document to the given index and wait until Meilisearch
    has indexed it. Return the index.
    """
    task = index.add_documents([document])
    get_client().wait_for_task(
        task.task_uid, timeout_in_ms=config.INDEXER["timeout"]
    )
    return index


def index_documents(index, documents, wait=True):
    """
    Add the given documents to the given index and return them. If wait
    is False, return when Meilisearch has queued them.
    """
    task = index.add_documents(documents)
    if wait:
        get_client().wait_for_task(
            task.task_uid, timeout_in_ms=config.INDEXER["timeout"]
        )
    return documents


def search(ix, query, project_ids=None, limit=10, offset=0):
    """
    Search the given index and keep only the results of the given project
    IDs. None means no filter, and an empty list no result. Meilisearch sorts
    the results by name. Return a list of (document id, matched field names)
    tuples.
    """
    if project_ids is not None and len(project_ids) == 0:
        return []
    search_options = {
        "limit": limit,
        "offset": offset,
        "sort": ["name:asc"],
        "showMatchesPosition": True,
    }
    if project_ids is not None:
        search_options["filter"] = f"project_id IN [{','.join(project_ids)}]"
    search_results = ix.search(query, search_options)

    results = []
    for result in search_results["hits"]:
        document_id = result["id"]
        matched_fields = []
        for field in result["_matchesPosition"].keys():
            if "metadatas" in field:
                matched_fields.append(field[10:])
            else:
                matched_fields.append(field)
        results.append((document_id, matched_fields))

    return results


def remove_document(index, entry_id):
    """
    Remove the document that has the given id from the given index. Do
    not wait for Meilisearch to do it.
    """
    index.delete_document(entry_id)
    return entry_id
