import ast
import pathlib
import unittest
from collections import defaultdict

ZOU = pathlib.Path(__file__).parents[2] / "zou"


def base_names(class_node):
    names = []
    for base in class_node.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
    return names


PASSES_SELF = "<self passed to a call>"


def self_attributes(class_node):
    """
    Return the self attributes the methods read. A method that passes self
    to a helper (`get_quotas(self, ...)`) can use the mixin through it: the
    marker PASSES_SELF then counts as a use.
    """
    attributes = set()
    for node in ast.walk(class_node):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            attributes.add(node.attr)
        elif isinstance(node, ast.Call) and any(
            isinstance(arg, ast.Name) and arg.id == "self"
            for arg in node.args
        ):
            attributes.add(PASSES_SELF)
    return attributes


def collect_classes():
    """
    Map each class of the zou package, keyed by its location, to its name,
    its bases and the self attributes its methods read.
    """
    classes = {}
    for path in sorted(ZOU.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                location = f"{path.relative_to(ZOU.parent)}:{node.lineno}"
                classes[location] = (
                    node.name,
                    set(base_names(node)),
                    self_attributes(node),
                )
    return classes


def args_mixin_methods():
    tree = ast.parse((ZOU / "app" / "mixin.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ArgsMixin":
            return {
                item.name
                for item in node.body
                if isinstance(item, ast.FunctionDef)
            }
    raise AssertionError("ArgsMixin not found in zou/app/mixin.py")


def related_classes(location, classes):
    """
    Return the class, its ancestors and its descendants defined in zou. A
    parent can call a mixin method that a child provides, and a child can
    call the methods that its parent inherits. Bases resolve by name, so
    two classes with the same name both count.
    """
    by_name = defaultdict(set)
    children = defaultdict(set)
    for other, (name, bases, _) in classes.items():
        by_name[name].add(other)
        for base in bases:
            children[base].add(other)

    def parents(current):
        return {
            parent
            for base in classes[current][1]
            if base != "ArgsMixin"
            for parent in by_name[base]
        }

    def descendants(current):
        return children[classes[current][0]]

    related = {location}
    for step in (parents, descendants):
        stack = [location]
        while stack:
            for other in step(stack.pop()):
                if other not in related:
                    related.add(other)
                    stack.append(other)
    return related


def unused_args_mixin_classes():
    classes = collect_classes()
    methods = args_mixin_methods()
    unused = []
    for location, (_, bases, _) in classes.items():
        if "ArgsMixin" not in bases:
            continue
        used = set()
        for other in related_classes(location, classes):
            used |= classes[other][2]
        if not used & (methods | {PASSES_SELF}):
            unused.append(location)
    return sorted(unused)


class ArgsMixinUsageTestCase(unittest.TestCase):
    def test_classes_inherit_args_mixin_only_to_use_it(self):
        """
        Inheriting ArgsMixin tells the reader that the resource reads query
        parameters. A class that uses none of its methods must drop it.
        """
        self.assertEqual(unused_args_mixin_classes(), [])
