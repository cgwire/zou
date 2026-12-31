from slugify import slugify

from zou.app.blueprints.source.csv.base import (
    BaseCsvProjectImportResource,
    RowException,
)
from zou.app.services import (
    assets_service,
    breakdown_service,
    entities_service,
    entity_types_service,
    projects_service,
    shots_service,
)
from zou.app.utils import events, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class CastingCsvImportResource(BaseCsvProjectImportResource):
    @swag_from(SPECS["CastingCsvImportResource_post"])
    def post(self, project_id):
        """
        Import casting csv
        """
        return super().post(project_id)

    def prepare_import(self, project_id):
        self.asset_type_map = {}
        self.asset_map = {}
        self.library_map = {}
        self.episode_map = {}
        self.episode_name_map = {}
        self.sequence_map = {}
        self.shot_map = {}

        asset_types = entity_types_service.get_asset_types()
        for asset_type in asset_types:
            self.asset_type_map[asset_type["id"]] = slugify(asset_type["name"])

        project = projects_service.get_project(project_id)
        self.is_tv_show = projects_service.is_tv_show(project)
        if self.is_tv_show:
            episodes = shots_service.get_episodes({"project_id": project_id})
            for episode in episodes:
                self.episode_map[episode["id"]] = slugify(episode["name"])
                self.episode_name_map[slugify(episode["name"])] = episode["id"]

        assets = assets_service.get_assets({"project_id": project_id})
        self.removed_asset_ids = {a["id"] for a in assets if a["canceled"]}
        # The removed assets come last: `get_asset_id` can take the first one.
        for asset in sorted(assets, key=lambda a: bool(a["canceled"])):
            episode_key = self.episode_map.get(asset["source_id"], "")
            key = self.get_asset_key(asset)
            episode_assets = self.asset_map.setdefault(key, {})
            if not asset["canceled"] or episode_key not in episode_assets:
                episode_assets[episode_key] = asset["id"]

        library_assets = breakdown_service.get_castable_library_assets(
            project_id,
            only_user_projects=not permissions.has_admin_permissions(),
        )
        for asset in library_assets:
            key = self.get_asset_key(asset)
            self.library_map.setdefault(key, []).append(asset)

        sequences = shots_service.get_sequences({"project_id": project_id})
        for sequence in sequences:
            key = self.get_sequence_key(sequence)
            self.sequence_map[sequence["id"]] = key

        shots = shots_service.get_shots({"project_id": project_id})
        for shot in shots:
            key = self.get_shot_key(shot)
            self.shot_map[key] = shot["id"]

    def get_asset_key(self, asset):
        asset_type_name = self.asset_type_map[asset["entity_type_id"]]
        return asset_type_name, slugify(asset["name"])

    def get_asset_id(self, asset_key, episode_key):
        """
        Return the ID of the asset that has the given type and name. Two
        episodes can each have one: take the asset of the given episode, else
        the one of the main pack, else the one of any other episode.
        """
        assets = self.asset_map.get(asset_key, {})
        return (
            assets.get(episode_key)
            or assets.get("")
            or next(iter(assets.values()), None)
        )

    def get_replacement_id(self, asset_key, target_id):
        """
        Return the ID of the asset of the project that takes the place of a
        removed one with the given type and name: the one that the target of
        the row already casts, else the one of the main pack.
        """
        assets = {
            episode_key: asset_id
            for episode_key, asset_id in self.asset_map.get(
                asset_key, {}
            ).items()
            if asset_id not in self.removed_asset_ids
        }
        return next(
            (
                asset_id
                for asset_id in assets.values()
                if breakdown_service.get_entity_link_raw(target_id, asset_id)
            ),
            assets.get(""),
        )

    def get_library_asset_id(self, asset_key, asset_name, target_id):
        """
        Return the ID of the library asset that has the given type and name.
        If two or more have it, the ones that the project already casts win,
        then the ones with exactly this name, then the ones that the target of
        the row already casts. If more than one stays, refuse the row.
        """
        assets = self.library_map.get(asset_key, [])
        assets = [a for a in assets if a["is_already_cast"]] or assets
        assets = [a for a in assets if a["name"] == asset_name] or assets
        assets = [
            a
            for a in assets
            if breakdown_service.get_entity_link_raw(target_id, a["id"])
        ] or assets
        if len(assets) > 1:
            raise RowException(
                f"Several library assets are named '{asset_name}'"
            )
        return assets[0]["id"] if assets else None

    def get_sequence_key(self, sequence):
        episode_name = ""
        if sequence["parent_id"] in self.episode_map:
            episode_name = self.episode_map[sequence["parent_id"]]
        return episode_name, slugify(sequence["name"])

    def get_shot_key(self, shot):
        # A shot can have no sequence.
        sequence_key = self.sequence_map.get(shot["parent_id"], ("", ""))
        return *sequence_key, slugify(shot["name"])

    def import_row(self, row, project_id):
        asset_key = slugify(row["Asset Type"]), slugify(row["Asset"])
        episode_name = row.get("Episode") or ""
        if episode_name == "MP":
            episode_name = ""
        episode_key = slugify(episode_name)
        parent_key = slugify(row["Parent"])
        name_key = slugify(row["Name"])
        occurences = int(row["Occurences"] or 1)

        asset_id = self.get_asset_id(asset_key, episode_key)
        target_id = self.shot_map.get(
            (episode_key, parent_key, name_key), None
        )
        if target_id is None:
            target_id = self.get_asset_id((parent_key, name_key), episode_key)
        if target_id is None and not episode_name and parent_key == "episode":
            target_id = self.episode_name_map.get(name_key, None)
        if target_id is not None and (
            asset_id is None or asset_id in self.removed_asset_ids
        ):
            # Another asset can have taken the place of a removed one.
            asset_id = (
                self.get_replacement_id(asset_key, target_id)
                or self.get_library_asset_id(
                    asset_key, row["Asset"], target_id
                )
                or asset_id
            )

        # Without this column, the links keep their label.
        label = slugify(row["Label"] or "") if "Label" in row else None

        if asset_id is not None and target_id is not None:
            entity = entities_service.get_entity_raw(target_id)
            breakdown_service.import_casting_link(
                entity, asset_id, occurences, label
            )
            entity_id = str(entity.id)
            if entity_types_service.is_shot(entity.serialize()):
                breakdown_service.refresh_shot_casting_stats(
                    entity.serialize()
                )
                events.emit(
                    "shot:casting-update",
                    {
                        "shot_id": entity_id,
                        "nb_entities_out": entity.nb_entities_out,
                    },
                    project_id=str(entity.project_id),
                )
            elif entity_types_service.is_episode(entity.serialize()):
                events.emit(
                    "episode:casting-update",
                    {
                        "episode_id": entity_id,
                        "nb_entities_out": entity.nb_entities_out,
                    },
                    project_id=str(entity.project_id),
                )
            else:
                events.emit(
                    "asset:casting-update",
                    {"asset_id": entity_id},
                    project_id=str(entity.project_id),
                )
