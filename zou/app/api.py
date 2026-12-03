import importlib
import sys

from zou.app import config
from zou.app.utils import events
from zou.app.utils.plugins import load_plugins

# The blueprint packages of zou.app.blueprints to register, in the order
# of registration. Each package has a `blueprint` object.
BLUEPRINT_MODULES = [
    "auth",
    "assets",
    "breakdown",
    "chats",
    "comments",
    "crud",
    "departments",
    "entities",
    "export",
    "events",
    "files",
    "source",
    "index",
    "news",
    "persons",
    "playlists",
    "shared",
    "projects",
    "project_templates",
    "shots",
    "tasks",
    "previews",
    "user",
    "edits",
    "search",
    "concepts",
    "untracked",
]


def configure(app, with_plugins=True):
    """
    Make the Flask app a REST API: register the routes, the event
    handlers and, if with_plugins is True, the plugins. The caller
    configures the auth (see zou.app.load_api).
    """
    app.url_map.strict_slashes = False
    configure_api_routes(app)
    register_event_handlers(app)
    if with_plugins:
        load_plugins(app)
    return app


def configure_api_routes(app):
    """
    Register the blueprints listed in BLUEPRINT_MODULES. If ADMIN_TOKEN
    is set, also register the admin blueprint. Each blueprint describes
    routes and their resources (controllers).
    """
    for module_name in BLUEPRINT_MODULES:
        module = importlib.import_module(f"zou.app.blueprints.{module_name}")
        app.register_blueprint(module.blueprint)

    if config.ADMIN_TOKEN:
        from zou.app.blueprints.admin import blueprint as admin_blueprint

        app.register_blueprint(admin_blueprint)

    return app


def register_event_handlers(app):
    """
    Add the event handlers folder to sys.path and import its
    `event_handlers` package, if it exists. Then register in the event
    manager each event handler listed in its `event_map`.
    """
    event_handlers_folder = app.config["EVENT_HANDLERS_FOLDER"]
    if event_handlers_folder not in sys.path:
        sys.path.insert(0, event_handlers_folder)
    try:
        import event_handlers
    except ModuleNotFoundError as exception:
        # The handlers are optional: a missing event handlers folder is
        # not an error. But if an import inside the handlers fails, do not
        # hide this error.
        if exception.name != "event_handlers":
            raise
        return app
    events.register_all(event_handlers.event_map, app)
    return app
