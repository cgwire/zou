import copy
import itertools
import os
import re
import tempfile

from tests.base import ApiDBTestCase
from zou.app.exceptions import (
    MalformedFileTreeException,
    TaskNotFoundException,
    WrongFileTreeFileException,
    WrongPathFormatException,
)
from zou.app.models.entity import Entity
from zou.app.models.task_type import TaskType
from zou.app.services import file_tree_service, files_service

KNOWN_TOKENS = {"OutputFile", "WorkingFile", "Revision"} | {
    value
    for name, value in vars(file_tree_service.PathTokens).items()
    if name.isupper()
}


class FileTreeTestCase(ApiDBTestCase):
    """
    One production laid out both ways: an asset under its type, and a shot
    under its sequence in an episode. Every template of the shipped trees
    reads from one of those two branches.
    """

    def setUp(self):
        super().setUp()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_episode()
        self.generate_fixture_sequence()
        self.generate_fixture_shot()
        self.generate_fixture_scene()
        self.generate_fixture_department()
        self.generate_fixture_task_type()
        self.generate_fixture_task()
        self.generate_fixture_shot_task()
        self.generate_fixture_software()
        self.output_type_materials = files_service.get_or_create_output_type(
            "Materials"
        )
        self.output_type_cache = files_service.get_or_create_output_type(
            "Cache"
        )
        self.output_type_image = files_service.get_or_create_output_type(
            "Images"
        )


class TreeLookupTestCase(FileTreeTestCase):
    """
    Reading a tree, and picking the template of an entity inside it.
    """

    def test_a_shipped_tree_is_read_by_name(self):
        self.assertIsNotNone(
            file_tree_service.get_tree_from_file("simple")["working"]
        )

    def test_a_tree_name_that_is_a_path_is_refused(self):
        # The name reaches this from the request body, and the file content
        # ends up in the response: anything but a plain identifier is out.
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False
        ) as secret:
            secret.write('{"stolen": true}')
        stem = secret.name[: -len(".json")]
        try:
            for tree_name in [
                stem,
                f"../../../../{stem.lstrip('/')}",
                "../../file_trees/simple",
                "",
                None,
            ]:
                with self.subTest(tree_name=tree_name):
                    self.assertRaises(
                        WrongFileTreeFileException,
                        file_tree_service.get_tree_from_file,
                        tree_name,
                    )
        finally:
            os.remove(secret.name)

    def test_a_tree_name_with_no_file_is_refused(self):
        self.assertRaises(
            WrongFileTreeFileException,
            file_tree_service.get_tree_from_file,
            "no_such_tree",
        )

    def test_the_tree_of_a_production_is_read_off_the_production(self):
        self.assertIsNotNone(
            file_tree_service.get_tree_from_project(self.project.serialize())[
                "working"
            ]
        )

    def test_the_production_of_an_entity_is_read_off_the_entity(self):
        project = file_tree_service.get_project_of_entity(
            self.asset.serialize()
        )
        self.assertEqual(project["name"], self.project.name)

    def test_the_supplied_trees_use_known_tokens(self):
        for tree_name in ["default", "simple"]:
            tree = file_tree_service.get_tree_from_file(tree_name)
            for mode, part in itertools.product(
                tree, ["folder_path", "file_name"]
            ):
                for template in tree[mode].get(part, {}).values():
                    for token in re.findall("<([^>]*)>", template):
                        with self.subTest(tree=tree_name, token=token):
                            self.assertIn(token.split(".")[0], KNOWN_TOKENS)

    def test_the_root_path_is_the_mountpoint_and_the_root(self):
        tree = file_tree_service.get_tree_from_file("simple")
        self.assertEqual(
            file_tree_service.get_root_path(tree, "working", "/"),
            "/simple/productions/",
        )
        self.assertEqual(
            file_tree_service.get_root_path(tree, "working", "\\"),
            "/simple\\productions\\",
        )

    def test_a_mode_with_no_root_stops_at_the_mountpoint(self):
        tree = copy.deepcopy(file_tree_service.get_tree_from_file("simple"))
        tree["working"]["root"] = ""
        self.assertEqual(
            file_tree_service.get_root_path(tree, "working", "/"), "/simple/"
        )

    def test_a_tree_that_cannot_serve_the_mode_is_malformed(self):
        tree = file_tree_service.get_tree_from_file("simple")
        without_mountpoint = copy.deepcopy(tree)
        del without_mountpoint["working"]["mountpoint"]
        for label, bad_tree, mode in [
            ("no tree", None, "working"),
            ("empty tree", {}, "working"),
            ("unknown mode", tree, "unknown"),
            ("no mountpoint", without_mountpoint, "working"),
        ]:
            with self.subTest(label=label):
                self.assertRaises(
                    MalformedFileTreeException,
                    file_tree_service.get_root_path,
                    bad_tree,
                    mode,
                    "/",
                )

    def test_the_template_lookup_follows_the_entity_type(self):
        """
        Both lookups read their section of the tree keyed by the kind of
        entity: a shot reads "shot", an asset "asset", a sequence
        "sequence".
        """
        lookups = {
            "file_name": ("default", file_tree_service.get_file_name_template),
            "folder_path": (
                "simple",
                file_tree_service.get_folder_path_template,
            ),
        }
        entities = {
            "shot": self.shot,
            "asset": self.asset,
            "sequence": self.sequence,
            "scene": self.scene,
            "episode": self.episode,
        }
        for section, (tree_name, get_template) in lookups.items():
            tree = file_tree_service.get_tree_from_file(tree_name)
            for kind, entity in entities.items():
                with self.subTest(section=section, kind=kind):
                    self.assertEqual(
                        get_template(tree, "working", entity.serialize()),
                        tree["working"][section][kind],
                    )

    def test_an_instance_reads_the_template_of_its_own_kind(self):
        """
        An instance sitting in a temporal entity and an instance sitting in
        an asset are two layouts, told apart by the asset the instance
        targets.
        """
        self.generate_fixture_scene_asset_instance()
        tree = file_tree_service.get_tree_from_file("simple")
        instance = self.asset_instance.serialize()

        self.assertEqual(
            file_tree_service.get_folder_path_template(
                tree, "output", instance
            ),
            tree["output"]["folder_path"]["instance"],
        )
        instance["target_asset_id"] = str(self.asset.id)
        self.assertEqual(
            file_tree_service.get_folder_path_template(
                tree, "output", instance
            ),
            tree["output"]["folder_path"]["instance_asset"],
        )

    def test_a_tree_missing_the_template_of_a_kind_is_malformed(self):
        tree = copy.deepcopy(file_tree_service.get_tree_from_file("simple"))
        del tree["working"]["folder_path"]["shot"]
        self.assertRaises(
            MalformedFileTreeException,
            file_tree_service.get_folder_path_template,
            tree,
            "working",
            self.shot.serialize(),
        )


class TokenTestCase(FileTreeTestCase):
    """
    The dispatch every template rests on: one <Token> in, one folder name
    out.
    """

    def test_every_token_the_templates_accept_is_resolved(self):
        """
        One row per token, so a token absent from this table is a token
        nothing exercises.
        """
        shot = self.shot.serialize()
        sequence = self.sequence.serialize()
        asset = self.asset.serialize()
        task = self.task.serialize()
        shot_task = self.shot_task.serialize()
        cases = [
            (
                "Project",
                {"entity": shot, "task": shot_task},
                self.project.name,
            ),
            ("Shot", {"entity": shot, "task": shot_task}, self.shot.name),
            (
                "Sequence",
                {"entity": shot, "task": shot_task},
                self.sequence.name,
            ),
            (
                "Sequence",
                {"entity": sequence, "task": shot_task},
                self.sequence.name,
            ),
            ("Sequence", {"entity": asset}, ""),
            ("Episode", {"entity": shot, "task": task}, "E01"),
            ("Episode", {"entity": sequence, "task": task}, "E01"),
            ("Episode", {"entity": self.episode.serialize()}, "E01"),
            # An asset leads to no episode: a flat production writes e001.
            ("Episode", {"entity": asset}, "e001"),
            ("Asset", {"entity": asset, "task": task}, self.asset.name),
            ("Asset", {"entity": None}, ""),
            (
                "AssetType",
                {"entity": asset, "task": task},
                self.asset_type.name,
            ),
            (
                "Department",
                {"entity": asset, "task": task},
                self.department.name,
            ),
            ("Department", {"entity": asset}, ""),
            (
                "Department",
                {
                    "entity": shot,
                    "task_type": self.task_type_animation.serialize(),
                },
                self.department_animation.name,
            ),
            ("Task", {"entity": asset, "task": task}, self.task.name),
            ("TaskType", {"entity": asset, "task": task}, self.task_type.name),
            (
                "TaskType",
                {"entity": asset, "task_type": self.task_type.serialize()},
                self.task_type.name,
            ),
            ("TaskType", {"entity": asset}, ""),
            (
                "Software",
                {"entity": asset, "software": self.software.serialize()},
                "Blender",
            ),
            (
                "OutputType",
                {"entity": asset, "output_type": self.output_type_cache},
                "cache",
            ),
            ("TemporalEntity", {"entity": shot}, self.shot.name),
            ("TemporalEntityType", {"entity": shot}, "shot"),
            ("Scene", {"entity": self.scene.serialize()}, self.scene.name),
            ("Scene", {"entity": None}, ""),
            ("Instance", {"asset_instance": None}, ""),
            ("Representation", {"representation": "obj"}, "obj"),
            ("Name", {"name": "main"}, "main"),
            ("OutputFile", {"name": "main"}, "main"),
            ("WorkingFile", {"name": "main"}, "main"),
            ("Version", {"revision": 7}, "007"),
            ("Revision", {"revision": 7}, "007"),
        ]
        for datatype, kwargs, expected in cases:
            with self.subTest(datatype=datatype, kwargs=sorted(kwargs)):
                self.assertEqual(
                    file_tree_service.get_folder_from_datatype(
                        datatype, **kwargs
                    ),
                    expected,
                )

    def test_a_missing_output_type_or_software_falls_back(self):
        """
        A template asking for one when the caller gave none must still
        render: the fallbacks are created on the fly.
        """
        self.assertEqual(
            file_tree_service.get_folder_from_datatype("OutputType"),
            "geometry",
        )
        self.assertEqual(
            file_tree_service.get_folder_from_datatype("Software"), "3dsmax"
        )

    def test_a_token_naming_no_entity_is_malformed(self):
        for datatype, kwargs in [
            ("Unknown", {"entity": self.asset.serialize()}),
            ("TemporalEntity", {"entity": None}),
            ("TemporalEntityType", {"entity": None}),
            ("AssetType", {"entity": None}),
        ]:
            with self.subTest(datatype=datatype):
                self.assertRaises(
                    MalformedFileTreeException,
                    file_tree_service.get_folder_from_datatype,
                    datatype,
                    **kwargs,
                )

    def test_a_shot_outside_any_sequence_falls_back_on_a_flat_episode(self):
        shot = Entity.create(
            name="P99",
            project_id=self.project.id,
            entity_type_id=self.shot_type.id,
        )
        self.assertEqual(
            file_tree_service.get_folder_from_datatype(
                "Episode", entity=shot.serialize()
            ),
            "e001",
        )

    def test_a_token_whose_value_is_empty_is_left_in_place(self):
        task_type = dict(self.task_type.serialize(), short_name=None)
        self.assertEqual(
            file_tree_service.update_variable(
                "<TaskType.short_name>_<TaskType>", task_type=task_type
            ),
            "<TaskType.short_name>_shaders",
        )

    def test_a_sequence_folder_keeps_the_sequence_name(self):
        for name, expected in [("Seq02", "Seq02"), ("MySeq02", "MySeq02")]:
            with self.subTest(name=name):
                sequence = self.generate_fixture_sequence(name=name)
                self.assertEqual(
                    file_tree_service.get_folder_from_datatype(
                        "Sequence", entity=sequence.serialize()
                    ),
                    expected,
                )

    def test_an_instance_falls_back_to_its_number(self):
        instance = {"number": 3, "name": None}
        self.assertEqual(
            file_tree_service.get_folder_from_asset_instance(instance, "name"),
            "0003",
        )
        self.assertEqual(
            file_tree_service.get_folder_from_asset_instance(
                {"number": 3, "name": "hero"}, "name"
            ),
            "hero",
        )
        self.assertEqual(
            file_tree_service.get_folder_from_asset_instance(
                {"number": 3, "name": "hero"}, "number"
            ),
            "0003",
        )

    def test_the_style_of_the_mode_is_applied_to_the_whole_name(self):
        """
        A tree asking for uppercase gets it: the style is applied after the
        template is rendered, so it reaches the values as well as the text
        around them.
        """
        tree = copy.deepcopy(file_tree_service.get_tree_from_file("simple"))
        tree["working"]["file_name"]["style"] = "uppercase"
        self.assertEqual(
            file_tree_service.get_file_name_root(
                tree,
                "working",
                entity=self.asset.serialize(),
                task=self.task.serialize(),
                name="main",
            ),
            "COSMOS_LANDROMAT_PROPS_TREE_SHADERS_MAIN_V001",
        )

    def test_a_token_is_replaced_by_its_styled_value(self):
        self.assertEqual(
            file_tree_service.update_variable(
                "<AssetType>_<Asset>",
                asset=self.asset.serialize(),
                task=self.task.serialize(),
            ),
            "props_tree",
        )

    def test_a_token_can_name_the_field_it_reads(self):
        self.assertEqual(
            file_tree_service.update_variable(
                "<TaskType.short_name>",
                asset=self.asset.serialize(),
                task=self.task.serialize(),
            ),
            "shd",
        )

    def test_a_field_the_templates_do_not_allow_falls_back_to_the_name(self):
        """
        The field comes from the template, which a manager writes in the
        project file tree: only the four listed fields are read.
        """
        self.assertEqual(
            file_tree_service.update_variable(
                "<TaskType.description>",
                task_type=self.task_type.serialize(),
            ),
            file_tree_service.update_variable(
                "<TaskType>", task_type=self.task_type.serialize()
            ),
        )

    def test_an_id_is_kept_verbatim(self):
        """
        Slugifying an id would lowercase and cut it: it has to come out of
        the template still usable as an id.
        """
        self.assertEqual(
            file_tree_service.update_variable(
                "<Asset.id>", asset=self.asset.serialize()
            ),
            str(self.asset.id),
        )
        # Rendering the whole name slugifies it and applies the style of
        # the tree: the id has to come through both untouched.
        tree = copy.deepcopy(file_tree_service.get_tree_from_file("simple"))
        tree["working"]["file_name"]["asset"] = "<Asset>_<Asset.id>_v<Version>"
        self.assertEqual(
            file_tree_service.get_file_name_root(
                tree,
                "working",
                entity=self.asset.serialize(),
                task=self.task.serialize(),
            ),
            f"tree_{self.asset.id}_v001",
        )


class WorkingPathTestCase(FileTreeTestCase):
    """
    The path a DCC saves its working file at.
    """

    def test_the_path_of_an_asset_task(self):
        self.assertEqual(
            file_tree_service.get_working_file_path(
                self.task.serialize(),
                software=self.software.serialize(),
                revision=3,
            ),
            "/simple/productions/cosmos_landromat/assets/props/tree/shaders/"
            "blender/cosmos_landromat_props_tree_shaders_v003",
        )

    def test_the_path_of_a_shot_task(self):
        self.assertEqual(
            file_tree_service.get_working_folder_path(
                self.shot_task.serialize(),
                software=self.software_max.serialize(),
            ),
            "/simple/productions/cosmos_landromat/shots/s01/p01/animation/"
            "3dsmax",
        )
        self.assertEqual(
            file_tree_service.get_working_file_name(
                self.shot_task.serialize(), revision=3
            ),
            "cosmos_landromat_s01_p01_animation_v003",
        )

    def test_an_episode_token_falls_back_on_a_flat_production(self):
        """
        A template carrying <Episode> on a production whose sequences hang
        from no episode resolves the token to e001 instead of failing on
        the missing parent.
        """
        flat_sequence = Entity.create(
            name="SQ01",
            project_id=self.project.id,
            entity_type_id=self.sequence_type.id,
        )
        flat_shot = Entity.create(
            name="P002",
            project_id=self.project.id,
            entity_type_id=self.shot_type.id,
            parent_id=flat_sequence.id,
        )
        flat_task = self.generate_fixture_shot_task(
            name="flat", shot_id=flat_shot.id
        )
        tree = copy.deepcopy(self.project.file_tree)
        tree["working"]["folder_path"][
            "shot"
        ] = "<Project>/<Episode>/<Sequence>/<Shot>/<TaskType>"
        self.project.update({"file_tree": tree})
        self.assertEqual(
            file_tree_service.get_working_folder_path(flat_task.serialize()),
            "/simple/productions/cosmos_landromat/e001/sq01/p002/animation",
        )

    def test_the_path_of_a_scene_task(self):
        scene_task = self.generate_fixture_scene_task()
        self.assertEqual(
            file_tree_service.get_working_file_path(
                scene_task.serialize(),
                software=self.software_max.serialize(),
                revision=3,
            ),
            "/simple/productions/cosmos_landromat/scenes/s01/sc01/animation/"
            "3dsmax/cosmos_landromat_sc01_animation_v003",
        )

    def test_the_separator_of_the_target_platform_is_used_throughout(self):
        self.assertEqual(
            file_tree_service.get_working_folder_path(
                self.shot_task.serialize(),
                software=self.software_max.serialize(),
                sep="\\",
            ),
            "/simple\\productions\\cosmos_landromat\\shots\\s01\\p01\\"
            "animation\\3dsmax",
        )


class OutputPathTestCase(FileTreeTestCase):
    """
    The path a publish lands at. It starts from the entity, not from a
    task: an output file belongs to the entity and carries its task type.
    """

    def test_the_path_of_a_shot_output(self):
        self.assertEqual(
            file_tree_service.get_output_file_path(
                self.shot.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                name="main",
                revision=3,
                sep="/",
            ),
            "/simple/productions/export/cosmos_landromat/shots/s01/p01/"
            "animation/cache/"
            "cosmos_landromat_s01_p01_animation_cache_main_v003",
        )

    def test_the_folder_of_a_shot_output(self):
        self.assertEqual(
            file_tree_service.get_output_folder_path(
                self.shot.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                sep="/",
            ),
            "/simple/productions/export/cosmos_landromat/shots/s01/p01/"
            "animation/cache",
        )

    def test_the_name_of_an_asset_output(self):
        self.assertEqual(
            file_tree_service.get_output_file_name(
                self.asset.serialize(), name="main", revision=3
            ),
            "cosmos_landromat_props_tree_geometry_main_v003",
        )

    def test_an_output_covering_several_elements_carries_the_range(self):
        """
        The _[1-N] suffix is the notation the DCCs expand into one file per
        element.
        """
        self.assertEqual(
            file_tree_service.get_output_file_name(
                self.shot.serialize(),
                name="main",
                revision=3,
                output_type=self.output_type_image,
                nb_elements=50,
            ),
            "cosmos_landromat_s01_p01_images_main_v003_[1-50]",
        )
        self.assertEqual(
            file_tree_service.get_output_file_name(
                self.shot.serialize(),
                name="main",
                revision=3,
                output_type=self.output_type_image,
                nb_elements=1,
            ),
            "cosmos_landromat_s01_p01_images_main_v003",
        )


class InstancePathTestCase(FileTreeTestCase):
    """
    The path of what an instance of an asset publishes. The asset comes
    from the instance, the production from the entity it sits in.
    """

    def test_an_instance_in_a_shot(self):
        self.generate_fixture_scene_asset_instance()
        self.generate_fixture_shot_asset_instance(
            self.shot, self.asset_instance
        )
        self.assertEqual(
            file_tree_service.get_instance_folder_path(
                self.asset_instance.serialize(),
                self.shot.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                representation="abc",
            ),
            "/simple/productions/export/cosmos_landromat/shot/s01/p01/"
            "animation/cache/props/tree/instance_0001/abc",
        )
        self.assertEqual(
            file_tree_service.get_instance_file_name(
                self.asset_instance.serialize(),
                self.shot.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                name="main",
                revision=3,
            ),
            "cosmos_landromat_s01_p01_animation_cache_main_tree_0001_v003",
        )
        self.assertEqual(
            file_tree_service.get_instance_file_name(
                self.asset_instance.serialize(),
                self.shot.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                name="main",
                revision=3,
                nb_elements=50,
            ),
            "cosmos_landromat_s01_p01_animation_cache_main_tree_0001_v003"
            "_[1-50]",
        )

    def test_an_instance_in_a_scene(self):
        self.generate_fixture_scene_asset_instance()
        self.assertEqual(
            file_tree_service.get_instance_folder_path(
                self.asset_instance.serialize(),
                self.scene.serialize(),
                task_type=self.task_type_animation.serialize(),
                output_type=self.output_type_cache,
                representation="abc",
            ),
            "/simple/productions/export/cosmos_landromat/scene/s01/sc01/"
            "animation/cache/props/tree/instance_0001/abc",
        )
        self.assertEqual(
            file_tree_service.get_instance_file_name(
                self.asset_instance.serialize(),
                self.scene.serialize(),
                output_type=self.output_type_cache,
                task_type=self.task_type_animation.serialize(),
                name="main",
                revision=3,
            ),
            "cosmos_landromat_s01_sc01_animation_cache_main_tree_0001_v003",
        )

    def test_an_instance_follows_the_tree_of_the_entity_it_sits_in(self):
        """
        An instance is a copy of an asset dropped into a shot or a scene,
        and a shared asset comes from another production. The file tree
        that applies is the one of the production the instance sits in, not
        the one of the production the asset was borrowed from.
        """
        self.generate_fixture_project_standard()
        borrowed = self.generate_fixture_asset(
            name="Borrowed", project_id=self.project_standard.id
        )
        self.generate_fixture_scene_asset_instance(asset=borrowed)
        tree = copy.deepcopy(self.project.file_tree)
        tree["output"]["mountpoint"] = "/elsewhere"
        self.project.update({"file_tree": tree})

        path = file_tree_service.get_instance_folder_path(
            self.asset_instance.serialize(),
            self.scene.serialize(),
            task_type=self.task_type_animation.serialize(),
            output_type=self.output_type_cache,
            representation="abc",
        )

        self.assertTrue(path.startswith("/elsewhere/"), path)

    def test_an_instance_in_an_asset(self):
        self.generate_fixture_asset_types()
        self.generate_fixture_asset_character()
        self.generate_fixture_asset_asset_instance()
        self.assertEqual(
            file_tree_service.get_instance_folder_path(
                self.asset_instance.serialize(),
                self.asset.serialize(),
                task_type=self.task_type.serialize(),
                output_type=self.output_type_materials,
                representation="ml",
            ),
            "/simple/productions/export/cosmos_landromat/assets/props/tree/"
            "shaders/materials/character/rabbit/instance_0001/ml",
        )
        self.assertEqual(
            file_tree_service.get_instance_file_name(
                self.asset_instance.serialize(),
                self.asset.serialize(),
                output_type=self.output_type_materials,
                task_type=self.task_type.serialize(),
                name="main",
                revision=3,
            ),
            "cosmos_landromat_props_tree_shaders_materials_main_"
            "rabbit_0001_v003",
        )


class PathToTaskTestCase(FileTreeTestCase):
    """
    The other direction: a path a DCC hands over, and the task it points
    at.
    """

    def test_an_asset_path_resolves_to_its_task(self):
        task = file_tree_service.get_asset_task_from_path(
            "/simple/productions/cosmos_landromat/assets/Props/Tree/Shaders/"
            "blender",
            self.project.serialize(),
        )
        self.assertEqual(task["id"], str(self.task.id))

    def flat_shot_task(self):
        """
        A shot outside any episode. The shot template carries no <Episode>
        token, so the sequence is looked up with no parent: only a flat
        production resolves.
        """
        sequence = Entity.create(
            name="Seq1",
            project_id=self.project.id,
            entity_type_id=self.sequence_type.id,
        )
        shot = Entity.create(
            name="P002",
            project_id=self.project.id,
            entity_type_id=self.shot_type.id,
            parent_id=sequence.id,
        )
        return self.generate_fixture_shot_task(name="main", shot_id=shot.id)

    def test_a_shot_path_resolves_to_its_task(self):
        # The tokens are matched against entity names as they are stored,
        # not against the lowercase style the templates render paths with.
        shot_task = self.flat_shot_task()

        task = file_tree_service.get_shot_task_from_path(
            "/simple/productions/cosmos_landromat/shots/Seq1/P002/Animation/"
            "max",
            self.project.serialize(),
        )
        self.assertEqual(task["id"], str(shot_task.id))

    def test_a_path_of_another_shape_is_refused(self):
        """
        The path is matched element by element against the template, so it
        has to hold exactly as many. The longer one is the case worth
        naming: its head resolves, so read loosely it would answer with a
        task for a path pointing somewhere else entirely.
        """
        self.flat_shot_task()
        for label, path in [
            (
                "too short",
                "/simple/productions/cosmos_landromat/shots/Seq1/P002",
            ),
            (
                "too long",
                "/simple/productions/cosmos_landromat/shots/Seq1/P002/"
                "Animation/max/extra",
            ),
        ]:
            with self.subTest(label=label):
                self.assertRaises(
                    WrongPathFormatException,
                    file_tree_service.get_shot_task_from_path,
                    path,
                    self.project.serialize(),
                )

    def test_a_path_naming_no_asset_is_refused(self):
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.get_asset_task_from_path,
            "/simple/productions/cosmos_landromat/assets/Props/Nowhere/"
            "Shaders/blender",
            self.project.serialize(),
        )

    def test_a_path_naming_no_shot_is_refused(self):
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.guess_shot,
            self.project.serialize(),
            "",
            "S01",
            "",
        )

    def test_an_unknown_department_only_stops_narrowing(self):
        """
        The department disambiguates two task types sharing a name. A path
        naming one this instance does not have still resolves, the way an
        unknown asset type does.
        """
        tree = copy.deepcopy(self.project.file_tree)
        tree["working"]["folder_path"][
            "asset"
        ] = "<Project>/assets/<AssetType>/<Asset>/<Department>/<TaskType>"
        self.project.update({"file_tree": tree})

        task = file_tree_service.get_asset_task_from_path(
            "/simple/productions/cosmos_landromat/assets/Props/Tree/Nowhere/"
            "Shaders",
            self.project.serialize(),
        )

        self.assertEqual(task["id"], str(self.task.id))

    def test_a_path_naming_no_task_type_is_refused(self):
        """
        Every token of the path comes from a client: one that matches
        nothing is a malformed path, not a crash.
        """
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.get_asset_task_from_path,
            "/simple/productions/cosmos_landromat/assets/Props/Tree/Nowhere/"
            "blender",
            self.project.serialize(),
        )

    def test_a_path_whose_task_does_not_exist_yet_is_reported(self):
        self.generate_fixture_asset(name="Rock")
        self.assertRaises(
            TaskNotFoundException,
            file_tree_service.get_asset_task_from_path,
            "/simple/productions/cosmos_landromat/assets/Props/Rock/Shaders/"
            "blender",
            self.project.serialize(),
        )

    def test_a_token_is_read_without_its_prefix_and_suffix(self):
        """
        A template element may wrap its token, as `v<Version>` does: only
        the value is kept.
        """
        self.assertEqual(
            file_tree_service.extract_variable_values_from_path(
                ["cosmos_landromat", "shots", "v003"],
                ["<Project>", "shots", "v<Version>"],
            ),
            {"Project": "cosmos landromat", "Version": "003"},
        )

    def test_a_fixed_element_that_differs_is_refused(self):
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.extract_variable_values_from_path,
            ["cosmos_landromat", "assets"],
            ["<Project>", "shots"],
        )

    def test_the_first_occurrence_of_a_token_wins(self):
        """
        A template may name the same token twice. The value read the first
        time is the one every later lookup is narrowed by, so a second
        reading must not overwrite it.
        """
        self.assertEqual(
            file_tree_service.extract_variable_values_from_path(
                ["s01", "p01", "s02"],
                ["<Sequence>", "<Shot>", "<Sequence>"],
            ),
            {"Sequence": "s01", "Shot": "p01"},
        )

    def test_a_path_shorter_than_the_template_is_read_up_to_its_end(self):
        self.assertEqual(
            file_tree_service.extract_variable_values_from_path(
                ["cosmos_landromat"], ["<Project>", "shots", "<Sequence>"]
            ),
            {"Project": "cosmos landromat"},
        )

    def test_an_asset_path_of_another_shape_is_refused(self):
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.get_asset_task_from_path,
            "/simple/productions/cosmos_landromat/assets/Props/Tree",
            self.project.serialize(),
        )

    def test_the_episode_of_the_path_narrows_the_sequence(self):
        project = self.project.serialize()
        self.assertEqual(
            file_tree_service.guess_shot(project, "E01", "S01", "P01").id,
            self.shot.id,
        )
        # Without the episode, only a sequence with no parent matches.
        self.assertIsNone(
            file_tree_service.guess_shot(project, "", "S01", "P01")
        )

    def test_a_path_naming_no_asset_name_is_refused(self):
        self.assertRaises(
            WrongPathFormatException,
            file_tree_service.guess_asset,
            self.project.serialize(),
            "Props",
            "",
        )

    def test_the_department_picks_between_task_types_of_the_same_name(self):
        same_name = TaskType.create(
            name="Shaders",
            for_entity="Asset",
            department_id=self.department_animation.id,
        )
        self.assertEqual(
            file_tree_service.guess_task_type("Animation", "Shaders").id,
            same_name.id,
        )
        self.assertEqual(
            file_tree_service.guess_task_type("Modeling", "Shaders").id,
            self.task_type.id,
        )

    def test_the_task_name_picks_between_tasks_of_the_same_type(self):
        master = self.task
        second = self.generate_fixture_task(name="Second")
        for name, expected in [("Master", master), ("Second", second)]:
            with self.subTest(name=name):
                self.assertEqual(
                    file_tree_service.guess_task(
                        self.asset, self.task_type, name
                    ).id,
                    expected.id,
                )


class GuessFromPathTestCase(FileTreeTestCase):
    """
    The route a DCC calls to find out what a path it holds stands for. It
    returns one entry per template of the tree, filled left to right and
    stopping at the first token that resolves to nothing.
    """

    def guess(self, path, project=None, sep="/"):
        matches = file_tree_service.guess_from_path(
            str((project or self.project).id), path, sep=sep
        )
        return {match["Template"]: match for match in matches}

    def test_an_asset_path_is_resolved_down_to_its_task_type(self):
        matches = self.guess(
            "/simple/productions/cosmos landromat/assets/props/tree/shaders/"
            "blender"
        )
        self.assertEqual(
            matches["asset"],
            {
                "Template": "asset",
                "Project": str(self.project.id),
                "AssetType": str(self.asset_type.id),
                "Asset": str(self.asset.id),
                "TaskType": str(self.task_type.id),
            },
        )

    def test_a_shot_path_is_resolved_down_to_its_task_type(self):
        """
        The shipped templates carry no <Episode> token: requiring one to
        resolve a sequence left every shot path stopping at the production.
        """
        matches = self.guess(
            "/simple/productions/cosmos landromat/shots/s01/p01/animation/max"
        )
        self.assertEqual(
            matches["shot"],
            {
                "Template": "shot",
                "Project": str(self.project.id),
                "Sequence": str(self.sequence.id),
                "Shot": str(self.shot.id),
                "TaskType": str(self.task_type_animation.id),
            },
        )

    def test_a_scene_path_is_resolved_down_to_its_scene(self):
        matches = self.guess(
            "/simple/productions/cosmos landromat/scenes/s01/sc01/animation/"
            "max"
        )
        self.assertEqual(matches["scene"]["Scene"], str(self.scene.id))

    def test_an_episode_narrows_the_sequence_when_the_path_carries_one(self):
        """
        Two episodes may hold a sequence of the same name, and then the
        episode is the only thing telling them apart.
        """
        other_episode = self.generate_fixture_episode(name="E02")
        other_sequence = self.generate_fixture_sequence(
            name="S01", episode_id=other_episode.id
        )
        project = self.project
        tree = copy.deepcopy(project.file_tree)
        tree["working"]["folder_path"][
            "shot"
        ] = "<Project>/<Episode>/<Sequence>/<Shot>"
        project.update({"file_tree": tree})

        matches = self.guess(
            "/simple/productions/cosmos landromat/e02/s01/p01"
        )

        self.assertEqual(matches["shot"]["Sequence"], str(other_sequence.id))

    def test_a_path_of_another_production_resolves_to_nothing(self):
        """
        The permission was checked against the production the caller named:
        a path naming another one must not come back carrying its ids.
        """
        self.generate_fixture_project_standard()

        matches = file_tree_service.guess_from_path(
            str(self.project_standard.id),
            "/simple/productions/cosmos landromat/assets/props/tree/shaders/"
            "blender",
        )

        self.assertEqual(
            [set(match) for match in matches],
            [{"Template"} for _ in matches],
        )

    def test_a_path_outside_the_root_resolves_to_nothing(self):
        self.assertEqual(
            file_tree_service.guess_from_path(
                str(self.project.id), "/elsewhere/cosmos landromat/assets"
            ),
            [],
        )

    def test_the_path_is_read_in_the_style_of_the_mode(self):
        """
        A tree rendering its paths in lowercase is handed back paths in
        lowercase, but the DCC may have kept the case of the disk.
        """
        matches = self.guess(
            "/SIMPLE/PRODUCTIONS/COSMOS LANDROMAT/ASSETS/PROPS/TREE/SHADERS/"
            "BLENDER"
        )
        self.assertEqual(matches["asset"]["Asset"], str(self.asset.id))

    def test_a_token_that_resolves_to_nothing_stops_the_template(self):
        """
        Every lookup below is narrowed by what was read above it: going on
        after a hole would answer with an entity found in the wrong place.
        """
        matches = self.guess(
            "/simple/productions/cosmos landromat/shots/nowhere/p01/"
            "animation/max"
        )
        self.assertEqual(
            matches["shot"],
            {"Template": "shot", "Project": str(self.project.id)},
        )

    def test_a_token_is_not_resolved_without_its_production(self):
        self.assertIsNone(
            file_tree_service.get_data_from_token("Sequence", "s01")
        )
        self.assertIsNone(
            file_tree_service.get_data_from_token("Scene", "sc01")
        )

    def test_a_task_token_is_resolved_on_the_entity_of_the_path(self):
        """
        A task name repeats on every entity: the scene, asset or shot the
        path read before is what tells the tasks apart.
        """
        asset_task = self.task
        shot_task = self.shot_task
        scene_task = self.generate_fixture_task(
            entity_id=self.scene.id, task_type_id=self.task_type_animation.id
        )
        project_id = str(self.project.id)
        shaders = {"Project": project_id, "TaskType": str(self.task_type.id)}
        animation = {
            "Project": project_id,
            "TaskType": str(self.task_type_animation.id),
        }
        for label, constraints, expected in [
            ("asset", dict(shaders, Asset=str(self.asset.id)), asset_task),
            ("shot", dict(animation, Shot=str(self.shot.id)), shot_task),
            ("scene", dict(animation, Scene=str(self.scene.id)), scene_task),
        ]:
            with self.subTest(label=label):
                self.assertEqual(
                    file_tree_service.get_data_from_token(
                        "Task", "master", constraints
                    ).id,
                    expected.id,
                )
        for label, constraints in [
            ("no entity", animation),
            ("no task type", {"Project": project_id, "Shot": self.shot.id}),
        ]:
            with self.subTest(label=label):
                self.assertIsNone(
                    file_tree_service.get_data_from_token(
                        "Task", "master", constraints
                    )
                )

    def test_every_path_token_is_resolved(self):
        project_id = str(self.project.id)
        cases = [
            ("Department", "modeling", {}, self.department.id),
            (
                "OutputType",
                "cache",
                {},
                self.output_type_cache["id"],
            ),
            ("TemporalEntityType", "shot", {}, self.shot_type.id),
            (
                "TemporalEntity",
                "p01",
                {
                    "Project": project_id,
                    "TemporalEntityType": str(self.shot_type.id),
                },
                self.shot.id,
            ),
        ]
        for token, value, constraints, expected_id in cases:
            with self.subTest(token=token):
                self.assertEqual(
                    str(
                        file_tree_service.get_data_from_token(
                            token, value, constraints
                        ).id
                    ),
                    str(expected_id),
                )
        for token, value, expected in [
            ("Name", "main", "main"),
            ("Representation", "abc", "abc"),
            ("Version", "003", 3),
        ]:
            with self.subTest(token=token):
                self.assertEqual(
                    file_tree_service.get_data_from_token(token, value),
                    expected,
                )

    def test_a_path_token_missing_its_constraints_resolves_to_nothing(self):
        project_id = str(self.project.id)
        for token, value, constraints in [
            ("Asset", "tree", {"Project": project_id}),
            ("Episode", "e01", {}),
            ("Shot", "p01", {"Project": project_id}),
            ("TemporalEntity", "p01", {"Project": project_id}),
            ("Instance", "tree", {"Project": project_id}),
            ("Version", "latest", {}),
        ]:
            with self.subTest(token=token):
                self.assertIsNone(
                    file_tree_service.get_data_from_token(
                        token, value, constraints
                    )
                )

    def test_the_name_and_the_version_of_a_path_are_returned_as_text(self):
        tree = copy.deepcopy(self.project.file_tree)
        tree["working"]["folder_path"][
            "shot"
        ] = "<Project>/shots/<Sequence>/<Shot>/<Name>/v<Version>"
        self.project.update({"file_tree": tree})

        matches = self.guess(
            "/simple/productions/cosmos landromat/shots/s01/p01/main/v003"
        )

        self.assertEqual(
            matches["shot"],
            {
                "Template": "shot",
                "Project": str(self.project.id),
                "Sequence": str(self.sequence.id),
                "Shot": str(self.shot.id),
                "Name": "main",
                "Version": "3",
            },
        )

    def test_a_rendered_path_finds_its_names_again(self):
        """
        The rendering slugifies the names: each special character is an
        underscore in the path, whatever it is in the database.
        """
        self.generate_fixture_shot("SH1010")
        expected = self.generate_fixture_shot("SH-010")
        for path, sep in [
            (
                "/simple/productions/cosmos_landromat/shots/s01/sh_010/"
                "animation/max",
                "/",
            ),
            (
                "/simple\\productions\\cosmos_landromat\\shots\\s01\\sh_010"
                "\\animation\\max",
                "\\",
            ),
        ]:
            with self.subTest(sep=sep):
                self.assertEqual(
                    self.guess(path, sep=sep)["shot"]["Shot"],
                    str(expected.id),
                )
        self.assertNotIn(
            "Shot",
            self.guess(
                "/simple/productions/cosmos_landromat/shots/s01/%/animation"
                "/max"
            )["shot"],
        )

    def test_a_token_with_a_field_is_read_on_this_field(self):
        tree = copy.deepcopy(self.project.file_tree)
        tree["working"]["folder_path"][
            "shot"
        ] = "<Project>/shots/<Sequence>/<Shot.id>/<TaskType.short_name>"
        self.project.update({"file_tree": tree})
        self.task_type_animation.update({"short_name": "anim"})
        root = "/simple/productions/cosmos landromat/shots/s01"

        shot = self.guess(f"{root}/{self.shot.id}/anim")["shot"]
        self.assertEqual(shot["Shot"], str(self.shot.id))
        self.assertEqual(shot["TaskType"], str(self.task_type_animation.id))
        self.assertNotIn("Shot", self.guess(f"{root}/p01/anim")["shot"])

    def test_a_project_without_a_tree_is_refused(self):
        self.project.update({"file_tree": None})
        with self.assertRaises(MalformedFileTreeException):
            self.guess("/simple")

    def test_the_style_key_of_a_tree_is_not_a_template(self):
        """
        The style sits among the templates of folder_path: a path element
        spelling it must not come back as a "style" template.
        """
        matches = self.guess("/simple/productions/lowercase")
        self.assertNotIn("style", matches)

    def test_a_template_matched_in_two_modes_is_returned_once(self):
        """
        The preview root sits under the working root: a path that resolves
        nothing in either mode gives the same entry twice.
        """
        matches = file_tree_service.guess_from_path(
            str(self.project.id), "/simple/productions/previews/shots"
        )
        templates = [match["Template"] for match in matches]
        self.assertEqual(len(templates), len(set(templates)))


class HelpersTestCase(ApiDBTestCase):
    """
    The string helpers the rendering is built on.
    """

    def test_a_path_is_joined_without_an_empty_element(self):
        self.assertEqual(file_tree_service.join_path("", "PROD"), "PROD")
        self.assertEqual(file_tree_service.join_path("ROOT", ""), "ROOT")
        self.assertEqual(
            file_tree_service.join_path("ROOT", "PROD"), "ROOT/PROD"
        )
        self.assertEqual(
            file_tree_service.join_path("ROOT", "PROD", "\\"), "ROOT\\PROD"
        )

    def test_the_separators_of_a_template_are_rewritten(self):
        self.assertEqual(
            file_tree_service.change_folder_path_separators(
                "/simple/big_buck_bunny/props", "\\"
            ),
            "\\simple\\big_buck_bunny\\props",
        )

    def test_the_style_of_a_tree_is_applied(self):
        self.assertEqual(
            file_tree_service.apply_style("Shaders", "uppercase"), "SHADERS"
        )
        self.assertEqual(
            file_tree_service.apply_style("Shaders", "lowercase"), "shaders"
        )
        # Anything else is how a tree opts out.
        self.assertEqual(
            file_tree_service.apply_style("Shaders", ""), "Shaders"
        )
