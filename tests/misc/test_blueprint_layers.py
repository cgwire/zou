import ast
import pathlib
import unittest

BLUEPRINTS = pathlib.Path(__file__).parents[2] / "zou" / "app" / "blueprints"


def imports_between_blueprints():
    """
    Return the (file, imported blueprint) pairs where a blueprint imports the
    code of another one. The modules at the root of the package are common to
    all the blueprints, and a blueprint can use the schemas of another one.
    """
    found = set()
    packages = {path.name for path in BLUEPRINTS.iterdir() if path.is_dir()}
    for path in sorted(BLUEPRINTS.rglob("*.py")):
        relative = path.relative_to(BLUEPRINTS)
        for node in ast.walk(ast.parse(path.read_text())):
            module = getattr(node, "module", None) or ""
            if not module.startswith("zou.app.blueprints."):
                continue
            if module.endswith(".schemas"):
                continue
            target = module.split(".")[3]
            if target in packages and target != relative.parts[0]:
                found.add((str(relative), target))
    return found


# The imports from Shotgun and from another Kitsu write the rows as they come.
# Do not add a file here: put the query in a service.
FILES_WITH_MODELS = {
    "source/kitsu.py",
    *(
        f"source/shotgun/{name}.py"
        for name in (
            "assets",
            "base",
            "episode",
            "import_errors",
            "notes",
            "person",
            "project",
            "scene",
            "sequence",
            "shot",
            "status",
            "steps",
            "tasks",
            "team",
            "versions",
        )
    ),
}


def files_with_models():
    """
    Return the files of the blueprints that import a model class or the
    database. The CRUD routes are not in the result: each one has its model.
    """
    found = set()
    for path in sorted(BLUEPRINTS.rglob("*.py")):
        relative = path.relative_to(BLUEPRINTS)
        if relative.parts[0] == "crud":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            names = {alias.name for alias in node.names}
            if (node.module == "zou.app" and "db" in names) or (
                node.module.startswith("zou.app.models")
                # The constants and the functions of a model make no query.
                and any(
                    name[0].isupper() and not name.isupper() for name in names
                )
            ):
                found.add(str(relative))
    return found


class BlueprintLayersTestCase(unittest.TestCase):
    def test_a_blueprint_does_not_import_another_one(self):
        self.assertEqual(imports_between_blueprints(), set())

    def test_only_the_known_files_use_the_models(self):
        self.assertEqual(files_with_models(), FILES_WITH_MODELS)
