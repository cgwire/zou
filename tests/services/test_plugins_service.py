# -*- coding: UTF-8 -*-
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.models.plugin import Plugin
from zou.app.services import plugins_service
from zou.app.utils.plugins import PluginManifest


class PluginsServiceTestCase(ApiDBTestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.mkdtemp()
        self.plugin_folder = Path(self.temp_dir) / "plugins"
        self.plugin_folder.mkdir(parents=True, exist_ok=True)

        self.original_plugin_folder = config.PLUGIN_FOLDER
        config.PLUGIN_FOLDER = str(self.plugin_folder)

    def tearDown(self):
        super().tearDown()
        config.PLUGIN_FOLDER = self.original_plugin_folder
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    def _create_test_plugin(self, plugin_id="test_plugin", version="0.1.0"):
        plugin_template_path = (
            Path(__file__).parent.parent.parent / "zou" / "plugin_template"
        )
        plugin_path = Path(self.temp_dir) / plugin_id

        shutil.copytree(plugin_template_path, plugin_path)
        manifest = PluginManifest.from_file(plugin_path / "manifest.toml")
        manifest.id = plugin_id
        manifest.name = "Test Plugin"
        manifest.description = "A test plugin"
        manifest.version = version
        manifest.maintainer = "Test Author <test@example.com>"
        manifest.website = "https://example.com"
        manifest.license = "MIT"
        manifest.validate()
        manifest.write_to_path(plugin_path)

        return plugin_path

    def a_plugin_row(self, plugin_id, version="0.1.0", **overrides):
        """
        A plugin already recorded in the database, without any files.
        """
        return Plugin.create(
            plugin_id=plugin_id,
            name=f"Plugin {plugin_id}",
            version=version,
            maintainer_name="Test Author",
            maintainer_email="test@example.com",
            **{"license": "MIT", **overrides},
        )

    def test_install_plugin_new(self):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")

        result = plugins_service.install_plugin(str(plugin_path))

        self.assertIsNotNone(result)
        self.assertEqual(result["plugin_id"], "test_plugin")
        self.assertEqual(result["name"], "Test Plugin")
        self.assertEqual(result["version"], "0.1.0")

        plugin = Plugin.query.filter_by(plugin_id="test_plugin").first()
        self.assertIsNotNone(plugin)
        self.assertEqual(plugin.version, "0.1.0")

        installed_path = self.plugin_folder / "test_plugin"
        self.assertTrue(installed_path.exists())
        self.assertTrue((installed_path / "manifest.toml").exists())

    def test_install_plugin_keeps_existing_loggers_enabled(self):
        from zou.app import app

        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        plugins_service.install_plugin(str(plugin_path))
        self.assertFalse(app.logger.disabled)

    def test_install_plugin_upgrade(self):
        self.a_plugin_row("test_plugin", "0.1.0")
        plugin_path = self._create_test_plugin("test_plugin", "0.2.0")

        result = plugins_service.install_plugin(str(plugin_path), force=True)

        self.assertEqual(result["version"], "0.2.0")
        plugin = Plugin.query.filter_by(plugin_id="test_plugin").first()
        self.assertEqual(plugin.version, "0.2.0")

    def test_an_older_version_needs_force(self):
        self.a_plugin_row("test_plugin", "0.2.0")
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")

        with self.assertRaises(ValueError):
            plugins_service.install_plugin(str(plugin_path))
        plugin = Plugin.query.filter_by(plugin_id="test_plugin").first()
        self.assertEqual(plugin.version, "0.2.0")
        self.assertFalse((self.plugin_folder / "test_plugin").exists())

        result = plugins_service.install_plugin(str(plugin_path), force=True)
        self.assertEqual(result["version"], "0.1.0")

    def test_a_failed_migration_keeps_the_installed_version(self):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        plugins_service.install_plugin(str(plugin_path))
        shutil.rmtree(plugin_path)
        plugin_path = self._create_test_plugin("test_plugin", "0.2.0")

        with patch.object(
            plugins_service,
            "run_plugin_migrations",
            side_effect=RuntimeError("broken migration"),
        ):
            with self.assertRaises(RuntimeError):
                plugins_service.install_plugin(str(plugin_path))

        plugin = Plugin.query.filter_by(plugin_id="test_plugin").first()
        self.assertEqual(plugin.version, "0.1.0")
        manifest = PluginManifest.from_plugin_path(
            self.plugin_folder / "test_plugin"
        )
        self.assertEqual(manifest.version, "0.1.0")

    def test_an_upgrade_removes_the_files_of_the_former_version(self):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        (plugin_path / "former.py").touch()
        plugins_service.install_plugin(str(plugin_path))
        (plugin_path / "former.py").unlink()

        plugins_service.install_plugin(str(plugin_path))

        installed_path = self.plugin_folder / "test_plugin"
        self.assertTrue((installed_path / "manifest.toml").exists())
        self.assertFalse((installed_path / "former.py").exists())

    def test_a_failed_downgrade_stops_the_uninstall(self):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        plugins_service.install_plugin(str(plugin_path))
        installed_path = self.plugin_folder / "test_plugin"

        with patch.object(
            plugins_service,
            "downgrade_plugin_migrations",
            side_effect=RuntimeError("broken migration"),
        ):
            with self.assertRaises(RuntimeError):
                plugins_service.uninstall_plugin("test_plugin")
            self.assertTrue(installed_path.exists())
            self.assertIsNotNone(Plugin.get_by(plugin_id="test_plugin"))

            plugins_service.uninstall_plugin("test_plugin", force=True)
        self.assertFalse(installed_path.exists())

    @patch("zou.app.services.plugins_service.download_zip_url")
    def test_install_plugin_from_zip_url(self, mock_download):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")

        zip_path = Path(self.temp_dir) / "download" / "plugin.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "w") as zf:
            for file in plugin_path.rglob("*"):
                if file.is_file():
                    zf.write(file, file.relative_to(plugin_path))

        mock_download.return_value = zip_path

        url = (
            "https://github.com/org/repo/releases/"
            "download/v0.1.0/test_plugin.zip"
        )
        result = plugins_service.install_plugin(url)

        self.assertIsNotNone(result)
        self.assertEqual(result["plugin_id"], "test_plugin")
        self.assertEqual(result["version"], "0.1.0")
        self.assertEqual(mock_download.call_args.args[0], url)

        installed_path = self.plugin_folder / "test_plugin"
        self.assertTrue(installed_path.exists())
        self.assertTrue((installed_path / "manifest.toml").exists())

    @patch("zou.app.services.plugins_service.clone_git_repo")
    def test_install_plugin_from_git_url(self, mock_clone):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        clone_root = Path(self.temp_dir) / "clone"
        clone_root.mkdir(parents=True, exist_ok=True)
        cloned = clone_root / "test_plugin"
        shutil.copytree(plugin_path, cloned)
        mock_clone.return_value = cloned

        url = "git@github.com:org/repo.git"
        result = plugins_service.install_plugin(url)

        self.assertEqual(result["plugin_id"], "test_plugin")
        self.assertEqual(mock_clone.call_args.args[0], url)
        self.assertTrue((self.plugin_folder / "test_plugin").exists())
        # What was cloned is a working copy: it goes when the install ends.
        self.assertFalse(Path(mock_clone.call_args.args[1]).exists())

    def test_install_plugin_nonexistent_path(self):
        with self.assertRaises(FileNotFoundError):
            plugins_service.install_plugin("/nonexistent/path")

    def test_uninstall_plugin(self):
        plugin_path = self._create_test_plugin("test_plugin", "0.1.0")
        plugins_service.install_plugin(str(plugin_path))

        plugin = Plugin.query.filter_by(plugin_id="test_plugin").first()
        self.assertIsNotNone(plugin)

        installed_path = self.plugin_folder / "test_plugin"
        self.assertTrue(installed_path.exists())

        result = plugins_service.uninstall_plugin("test_plugin")

        self.assertTrue(result)

        deleted_plugin = Plugin.query.filter_by(
            plugin_id="test_plugin"
        ).first()
        self.assertIsNone(deleted_plugin)
        self.assertFalse(installed_path.exists())

    def test_uninstall_plugin_not_installed(self):
        with self.assertRaises(ValueError) as context:
            plugins_service.uninstall_plugin("nonexistent_plugin")
        self.assertIn("is not installed", str(context.exception))

    def test_a_plugin_row_without_files_is_uninstalled(self):
        self.a_plugin_row("lost_plugin")

        self.assertTrue(plugins_service.uninstall_plugin("lost_plugin"))

        self.assertIsNone(
            Plugin.query.filter_by(plugin_id="lost_plugin").first()
        )

    def test_a_plugin_with_an_unreadable_manifest_stays_installed(self):
        self.a_plugin_row("broken_plugin")
        plugin_path = self.plugin_folder / "broken_plugin"
        plugin_path.mkdir(parents=True)
        (plugin_path / "manifest.toml").write_text("not = [valid")

        with self.assertRaises(ValueError):
            plugins_service.uninstall_plugin("broken_plugin")

        self.assertTrue(plugin_path.exists())
        self.assertIsNotNone(
            Plugin.query.filter_by(plugin_id="broken_plugin").first()
        )

    def test_hooks_run_while_the_files_exist_and_never_stop_the_lifecycle(
        self,
    ):
        """
        post_uninstall needs its module on disk, so it runs before the
        files go. A hook that fails is logged and the install goes on.
        """
        plugin_path = self._create_test_plugin("hooked_plugin", "0.1.0")
        # The template module imports its own models, which do not import
        # here: hold only the hooks.
        with open(plugin_path / "__init__.py", "w") as init_file:
            init_file.write(
                "from pathlib import Path\n"
                "from zou.app import config\n"
                "files_seen_by_post_uninstall = []\n\n\n"
                "def pre_install(manifest):\n"
                "    raise RuntimeError('broken hook')\n\n\n"
                "def post_uninstall(manifest):\n"
                "    files_seen_by_post_uninstall.append(\n"
                "        (Path(config.PLUGIN_FOLDER) / 'hooked_plugin'"
                " / 'manifest.toml').exists()\n"
                "    )\n"
            )
        self.addCleanup(sys.modules.pop, "hooked_plugin", None)

        result = plugins_service.install_plugin(str(plugin_path))
        self.assertEqual(result["plugin_id"], "hooked_plugin")

        plugins_service.uninstall_plugin("hooked_plugin")

        self.assertEqual(
            sys.modules["hooked_plugin"].files_seen_by_post_uninstall, [True]
        )
        self.assertFalse((self.plugin_folder / "hooked_plugin").exists())

    def test_get_plugins(self):
        self.assertEqual(plugins_service.get_plugins(), [])
        self.a_plugin_row("plugin1")
        self.a_plugin_row("plugin2", "0.2.0", license="GPL-3.0-only")

        plugins = plugins_service.get_plugins()

        self.assertEqual(
            sorted(plugin["plugin_id"] for plugin in plugins),
            ["plugin1", "plugin2"],
        )
