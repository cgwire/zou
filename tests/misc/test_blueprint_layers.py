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


class BlueprintLayersTestCase(unittest.TestCase):
    def test_a_blueprint_does_not_import_another_one(self):
        self.assertEqual(imports_between_blueprints(), set())
