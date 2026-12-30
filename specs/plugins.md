# Plugin System

## Structure

Plugins are Python packages in the `PLUGIN_FOLDER` directory. Each plugin can provide API routes, database models, migrations, and a Vue.js frontend.

```
my-plugin/
├── manifest.toml        # Required: metadata
├── __init__.py          # Required: routes list
├── models.py            # Optional: SQLAlchemy models
├── migrations/          # Optional: Alembic revisions only
│   └── versions/        # Plugin's revision files (.py)
└── frontend/            # Optional: Vue.js SPA
    └── dist/
```

> **Note** — plugins do **not** ship `env.py`, `alembic.ini` or `script.py.mako`. Zou owns those files under `zou/app/utils/plugin_alembic_template/` and points alembic at them via `script_location` while overriding `version_locations` to the plugin's own `migrations/versions/` directory. This avoids the "Table is already defined for this MetaData instance" class of bugs that comes from re-executing `models.py` from a plugin-owned `env.py` after the install hook has already imported the plugin module. See `zou/app/utils/plugins.py:_build_plugin_alembic_config` for the wiring.

## Manifest

```toml
[project]
id = "my-plugin"
name = "My Plugin"
version = "1.0.0"
license = "MIT"
description = "Plugin description"
maintainer = "Name <email>"
website = "https://example.com"
frontend_project_enabled = false
frontend_studio_enabled = false
```

## Routes

The plugin module must expose a `routes` list:

```python
from flask.views import MethodView
from flask_jwt_extended import jwt_required

class MyResource(MethodView):
    @jwt_required()
    def get(self):
        return {"data": "response"}

routes = [
    ("/endpoint", MyResource),
]
```

Routes are mounted at `/plugins/<plugin-id>/`.

## Database

Plugin tables are prefixed `plugin_<plugin_id>_` to avoid collisions. Each plugin has its own alembic version table named `alembic_version_<plugin_id>` so different plugins can advance independently.

When Zou removes a person, a task, or an entity with `force`, the foreign key of a plugin row that points to it decides what happens to this row:

- The row stays, and its key becomes NULL. This is the default, also with `ondelete="RESTRICT"`.
- The row goes too if its column is not nullable, also with `ondelete="RESTRICT"`, or if its key has `ondelete="CASCADE"`.
- With `ondelete="SET DEFAULT"`, the database sets the default value.

Set the rule on the foreign key: the `cascade` of an SQLAlchemy relationship is not enough. If the key has a rule and the model adds a backref to a Zou model, write `backref=db.backref("tickets", passive_deletes=True)`. Without this option, SQLAlchemy clears the key before the rule applies.

When Zou removes a project with `force`, it removes all the plugin rows that point to it, with the rows that need them.

A plugin row can still block a removal, mainly in these cases. To prevent it, set `ondelete="CASCADE"` or `ondelete="SET NULL"` on its key:

- The key points to another table of Zou, such as the comments or the preview files. The removal of their task, also with `force`, then stops halfway.
- The key points to a reply that goes with its parent, and this reply has no key of its own to the removed row.
- The removal is not forced. Zou then only clears the nullable keys to an asset, a shot, an edit, or a concept.

Migrations use Alembic and are run via `run_plugin_migrations()`. The shared `env.py` (in `zou/app/utils/plugin_alembic_template/`) loads the plugin's `models.py` lazily — it skips re-execution if the plugin's tables are already in `db.metadata`, which is the normal case after `install_plugin` has already imported the plugin package to call its lifecycle hooks. The plugin path is passed in via `alembic_cfg.attributes["plugin_path"]` so the shared env.py knows which manifest to load.

To create a new revision after changing `models.py`:

```bash
zou migrate-plugin --path /path/to/my-plugin --message "Add foo column"
```

This calls `migrate_plugin_db()`, which uses the same shared template via `_build_plugin_alembic_config()` and writes the new revision file into `migrations/versions/`.

## Loading

Plugins are loaded at app startup in `zou/app/api.py` → `load_plugins(app)`. The loader:

1. Scans `PLUGIN_FOLDER` for subdirectories
2. Validates `manifest.toml` (semver version, SPDX license)
3. Imports the module and reads `routes`
4. Creates a Flask blueprint with prefix `/plugins/<id>`
5. Serves frontend static files from `frontend/dist/`
6. Logs errors without crashing the app

## Frontend

If the plugin has a `frontend/dist/` directory, files are served as static resources. The `index.html` is the SPA entry point. Frontend flags in the manifest control where the plugin UI appears in Kitsu.
