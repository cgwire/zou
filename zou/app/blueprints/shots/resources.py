from flask import request
from flask.views import MethodView
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from zou.app.blueprints.shots.schemas import (
    AddShotToSceneSchema,
    NewEpisodeSchema,
    NewSceneSchema,
    NewSequenceSchema,
    NewShotSchema,
    UpdateShotSchema,
)
from zou.app.exceptions import (
    WrongParameterException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    breakdown_service,
    cascade_deletion_service,
    entities_service,
    entity_types_service,
    permissions_service,
    persons_service,
    playlists_service,
    projects_service,
    quotas_service,
    scenes_service,
    shots_service,
    stats_service,
    tasks_service,
    user_service,
)
from zou.app.utils import (
    fields,
    flask_utils,
    http_cache,
    permissions,
    query,
    validation,
)
from zou.app.utils.dbhelpers import build_db_error_message
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


class ShotResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ShotResource_get"])
    def get(self, shot_id):
        """
        Get shot
        """
        shot = shots_service.get_full_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        return permissions_service.mask_entity_metadata(
            "Shot", entities_service.blank_entity_tasks_for_current_user(shot)
        )

    @jwt_required()
    @swag_from(SPECS["ShotResource_put"])
    def put(self, shot_id):
        """
        Update shot
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_manager_project_access(shot["project_id"])
        data = validation.validate_request_body(UpdateShotSchema).model_dump(
            mode="json", exclude_unset=True
        )
        for field in [
            "id",
            "created_at",
            "updated_at",
            "instance_casting",
            "project_id",
            "entities_in",
            "entities_out",
            "type",
            "shotgun_id",
            "created_by",
        ]:
            data.pop(field, None)

        try:
            return shots_service.update_shot(shot_id, data)
        except TypeError as exception:
            # The schema lets the other columns of the entity through, so a
            # relation of a bad shape reaches the model.
            raise WrongParameterException(str(exception))
        except IntegrityError as exception:
            # For example, another shot of the sequence has this name.
            raise WrongParameterException(build_db_error_message(exception))

    @jwt_required()
    @swag_from(SPECS["ShotResource_delete"])
    def delete(self, shot_id):
        """
        Delete shot
        """
        force = self.get_force()
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_entity_delete_access(shot, force=force)
        cascade_deletion_service.remove_shot(shot_id, force=force)
        return "", 204


class SceneResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SceneResource_get"])
    def get(self, scene_id):
        """
        Get scene
        """
        scene = shots_service.get_full_scene(scene_id)
        permissions_service.check_project_access(scene["project_id"])
        permissions_service.check_entity_access(scene["id"])
        return permissions_service.mask_entity_metadata("Scene", scene)

    @jwt_required()
    @swag_from(SPECS["SceneResource_delete"])
    def delete(self, scene_id):
        """
        Delete scene
        """
        scene = shots_service.get_scene(scene_id)
        permissions_service.check_entity_delete_access(scene)
        cascade_deletion_service.remove_scene(scene_id)
        return "", 204


class AllShotsResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["AllShotsResource_get"])
    def get(self):
        """
        Get all shots
        """
        criterions = query.get_query_criterions_from_request(request)
        if "sequence_id" in criterions:
            sequence = shots_service.get_sequence(criterions["sequence_id"])
            criterions["project_id"] = sequence["project_id"]
            criterions["parent_id"] = sequence["id"]
            del criterions["sequence_id"]
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        permissions_service.scope_criterions_to_role(criterions)
        return shots_service.get_shots(criterions, **self.get_paging())


class ScenesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ScenesResource_get"])
    def get(self):
        """
        Get scenes
        """
        criterions = query.get_query_criterions_from_request(request)
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        if permissions.has_vendor_permissions():
            raise permissions.PermissionDenied
        return permissions_service.mask_metadata(
            "Scene", shots_service.get_scenes(criterions, **self.get_paging())
        )


class ShotAssetsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ShotAssetsResource_get"])
    def get(self, shot_id):
        """
        Get shot assets
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        return permissions_service.mask_metadata(
            "Asset", breakdown_service.get_entity_casting(shot_id)
        )


class ShotTaskTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ShotTaskTypesResource_get"])
    def get(self, shot_id):
        """
        Get shot task types
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        return tasks_service.get_task_types_for_entity(shot_id)


class ShotTasksResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ShotTasksResource_get"])
    def get(self, shot_id):
        """
        Get shot tasks
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        relations = self.get_relations()
        return tasks_service.get_tasks_for_shot(shot_id, relations=relations)


class SequenceShotTasksResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["SequenceShotTasksResource_get"])
    def get(self, sequence_id):
        """
        Get sequence shot tasks
        """
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        permissions_service.check_entity_access(sequence["id"])
        if permissions.has_vendor_permissions():
            raise permissions.PermissionDenied
        relations = self.get_relations()
        return tasks_service.get_shot_tasks_for_sequence(
            sequence_id, relations=relations
        )


class EpisodeShotTasksResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EpisodeShotTasksResource_get"])
    def get(self, episode_id):
        """
        Get episode shot tasks
        """
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        permissions_service.check_entity_access(episode["id"])
        if permissions.has_vendor_permissions():
            raise permissions.PermissionDenied
        relations = self.get_relations()
        return tasks_service.get_shot_tasks_for_episode(
            episode_id, relations=relations
        )


class EpisodeAssetTasksResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EpisodeAssetTasksResource_get"])
    def get(self, episode_id):
        """
        Get episode asset tasks
        """
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        permissions_service.check_entity_access(episode["id"])
        if permissions.has_vendor_permissions():
            raise permissions.PermissionDenied
        relations = self.get_relations()
        return tasks_service.get_asset_tasks_for_episode(
            episode_id, relations=relations
        )


class EpisodeShotsResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EpisodeShotsResource_get"])
    def get(self, episode_id):
        """
        Get episode shots
        """
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        relations = self.get_relations()
        return permissions_service.mask_metadata(
            "Shot",
            permissions_service.keep_entities_a_vendor_reaches(
                shots_service.get_shots_for_episode(
                    episode_id, relations=relations
                )
            ),
        )


class ShotPreviewsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ShotPreviewsResource_get"])
    def get(self, shot_id):
        """
        Get shot previews
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        return playlists_service.get_entity_previews_by_task_type(
            shot_id, for_client=permissions.has_client_permissions()
        )


class SequenceTasksResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["SequenceTasksResource_get"])
    def get(self, sequence_id):
        """
        Get sequence tasks
        """
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        permissions_service.check_entity_access(sequence["id"])
        relations = self.get_relations()
        if permissions.has_vendor_permissions():
            return user_service.get_tasks_for_entity(sequence["id"])
        return tasks_service.get_tasks_for_sequence(
            sequence_id, relations=relations
        )


class SequenceTaskTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SequenceTaskTypesResource_get"])
    def get(self, sequence_id):
        """
        Get sequence task types
        """
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        permissions_service.check_entity_access(sequence_id)
        return tasks_service.get_task_types_for_sequence(sequence_id)


class ShotsAndTasksResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["ShotsAndTasksResource_get"])
    def get(self):
        """
        Get shots and tasks
        """
        criterions = query.get_query_criterions_from_request(request)
        # Kitsu options for the views of a full project. The compact option
        # makes the payload half the size: positional rows, and the field names
        # in the header. The stream option sends NDJSON and does not keep the
        # response in memory. These are response options, not filters: pop them
        # before the criterions reach the service.
        stream = criterions.pop("stream", "false") == "true"
        compact = criterions.pop("compact", "false") == "true"
        query.check_criterion_id_format(criterions)
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        permissions_service.scope_criterions_to_role(criterions)
        etag = entities_service.get_project_board_etag(criterions)
        if etag is not None and http_cache.is_fresh(etag):
            return http_cache.not_modified(etag)
        if not stream and not compact:
            body = shots_service.get_shots_and_tasks(
                criterions, for_client=permissions.has_client_permissions()
            )
            if etag is None:
                return body
            return http_cache.json_response(body, etag)

        rows = shots_service.prepare_shots_and_tasks(
            criterions,
            compact=compact,
            for_client=permissions.has_client_permissions(),
        )
        header = {"compact": compact}
        if compact:
            header["shot_fields"] = shots_service.SHOTS_AND_TASKS_SHOT_FIELDS
            header["task_fields"] = shots_service.SHOTS_AND_TASKS_TASK_FIELDS
        response = flask_utils.rows_response(header, rows, stream)
        if etag is not None:
            # If the response is not a stream, rows_response returns a plain
            # dict.
            if stream:
                http_cache.mark(response, etag)
            else:
                response = http_cache.json_response(response, etag)
        return response


class SceneAndTasksResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SceneAndTasksResource_get"])
    def get(self):
        """
        Get scenes and tasks
        """
        criterions = query.get_query_criterions_from_request(request)
        query.check_criterion_id_format(
            criterions, ["project_id", "episode_id"]
        )
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        if permissions.has_vendor_permissions():
            raise permissions.PermissionDenied
        criterions["entity_type_id"] = entity_types_service.get_scene_type()[
            "id"
        ]
        return entities_service.get_entities_and_tasks(
            criterions, for_client=permissions.has_client_permissions()
        )


class SequenceAndTasksResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SequenceAndTasksResource_get"])
    def get(self):
        """
        Get sequences and tasks
        """
        criterions = query.get_query_criterions_from_request(request)
        query.check_criterion_id_format(
            criterions, ["project_id", "episode_id"]
        )
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        criterions["entity_type_id"] = (
            entity_types_service.get_sequence_type()["id"]
        )
        if permissions.has_vendor_permissions():
            # Vendors see only the sequences that contain a shot with a task
            # assigned to them. They see only their own tasks on those
            # sequences.
            if criterions.get("episode_id") not in (None, "all", "main"):
                sequences = shots_service.get_sequences_for_episode(
                    criterions["episode_id"], only_assigned=True
                )
            else:
                sequences = shots_service.get_sequences_for_project(
                    criterions["project_id"], only_assigned=True
                )
            criterions["entity_ids"] = [
                sequence["id"] for sequence in sequences
            ]
            criterions["assigned_to"] = persons_service.get_current_user()[
                "id"
            ]
        return permissions_service.mask_metadata(
            "Sequence",
            entities_service.get_entities_and_tasks(
                criterions, for_client=permissions.has_client_permissions()
            ),
            criterions.get("project_id"),
        )


class EpisodeAndTasksResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["EpisodeAndTasksResource_get"])
    def get(self):
        """
        Get episodes and tasks
        """
        criterions = query.get_query_criterions_from_request(request)
        query.check_criterion_id_format(
            criterions, ["project_id", "episode_id"]
        )
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        criterions["entity_type_id"] = entity_types_service.get_episode_type()[
            "id"
        ]
        if permissions.has_vendor_permissions():
            # Vendors see only the episodes that contain a shot with a task
            # assigned to them. They see only their own tasks on those
            # episodes.
            episodes = shots_service.get_episodes_for_project(
                criterions["project_id"], only_assigned=True
            )
            criterions["entity_ids"] = [episode["id"] for episode in episodes]
            criterions["assigned_to"] = persons_service.get_current_user()[
                "id"
            ]
        return permissions_service.mask_metadata(
            "Episode",
            entities_service.get_entities_and_tasks(
                criterions, for_client=permissions.has_client_permissions()
            ),
            criterions.get("project_id"),
        )


class ProjectShotsResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ProjectShotsResource_get"])
    def get(self, project_id):
        """
        Get project shots
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        return permissions_service.mask_metadata(
            "Shot",
            shots_service.get_shots_for_project(
                project_id,
                only_assigned=permissions.has_vendor_permissions(),
                **self.get_paging(),
            ),
            project_id,
        )

    @jwt_required()
    @swag_from(SPECS["ProjectShotsResource_post"])
    def post(self, project_id):
        """
        Create project shot
        """
        body = validation.validate_request_body(NewShotSchema)
        projects_service.get_project(project_id)
        permissions_service.check_manager_project_access(project_id)

        shot = shots_service.create_shot(
            project_id,
            str(body.sequence_id) if body.sequence_id else None,
            body.name,
            data=body.data,
            nb_frames=body.nb_frames,
            description=body.description,
            created_by=persons_service.get_current_user()["id"],
        )
        return shot, 201


class ProjectSequencesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ProjectSequencesResource_get"])
    def get(self, project_id):
        """
        Get project sequences
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        return permissions_service.mask_metadata(
            "Sequence",
            shots_service.get_sequences_for_project(
                project_id,
                only_assigned=permissions.has_vendor_permissions(),
                **self.get_paging(),
            ),
            project_id,
        )

    @jwt_required()
    @swag_from(SPECS["ProjectSequencesResource_post"])
    def post(self, project_id):
        """
        Create project sequence
        """
        body = validation.validate_request_body(NewSequenceSchema)
        projects_service.get_project(project_id)
        permissions_service.check_manager_project_access(project_id)
        sequence = shots_service.create_sequence(
            project_id,
            str(body.episode_id) if body.episode_id else None,
            body.name,
            description=body.description,
            data=body.data,
            created_by=persons_service.get_current_user()["id"],
        )
        return sequence, 201


class ProjectEpisodesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ProjectEpisodesResource_get"])
    def get(self, project_id):
        """
        Get project episodes
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        return permissions_service.mask_metadata(
            "Episode",
            shots_service.get_episodes_for_project(
                project_id,
                only_assigned=permissions.has_vendor_permissions(),
                **self.get_paging(),
            ),
            project_id,
        )

    @jwt_required()
    @swag_from(SPECS["ProjectEpisodesResource_post"])
    def post(self, project_id):
        """
        Create project episode
        """
        body = validation.validate_request_body(NewEpisodeSchema)
        projects_service.get_project(project_id)
        permissions_service.check_manager_project_access(project_id)
        return (
            shots_service.create_episode(
                project_id,
                body.name,
                body.status,
                body.description,
                body.data,
                created_by=persons_service.get_current_user()["id"],
            ),
            201,
        )


class ProjectEpisodeStatsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectEpisodeStatsResource_get"])
    def get(self, project_id):
        """
        Get episode stats
        """
        project = projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        if (
            permissions.has_client_permissions()
            and project.get("is_client_stats_visible") is False
        ):
            raise permissions.PermissionDenied
        return stats_service.get_episode_stats_for_project(
            project_id,
            only_assigned=permissions.has_vendor_permissions(),
            for_client=permissions.has_client_permissions(),
        )


class ProjectEpisodeRetakeStatsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["ProjectEpisodeRetakeStatsResource_get"])
    def get(self, project_id):
        """
        Get episode retake stats
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        permissions_service.block_access_to_client()
        return stats_service.get_episode_retake_stats_for_project(
            project_id, only_assigned=permissions.has_vendor_permissions()
        )


class EpisodeResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EpisodeResource_get"])
    def get(self, episode_id):
        """
        Get episode
        """
        episode = shots_service.get_full_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        permissions_service.check_entity_access(episode["id"])
        return permissions_service.mask_entity_metadata("Episode", episode)

    @jwt_required()
    @swag_from(SPECS["EpisodeResource_delete"])
    def delete(self, episode_id):
        """
        Delete episode
        """
        force = self.get_force()
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_entity_delete_access(episode, force=force)
        cascade_deletion_service.remove_episode(episode_id, force=force)
        return "", 204


class EpisodesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["EpisodesResource_get"])
    def get(self):
        """
        Get episodes
        """
        criterions = query.get_query_criterions_from_request(request)
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        if permissions.has_vendor_permissions():
            project_id = criterions.get("project_id", None)
            if project_id is not None:
                return permissions_service.mask_metadata(
                    "Episode",
                    shots_service.get_episodes_for_project(
                        project_id, only_assigned=True, **self.get_paging()
                    ),
                    project_id,
                )
            return []
        return permissions_service.mask_metadata(
            "Episode",
            shots_service.get_episodes(criterions, **self.get_paging()),
        )


class EpisodeSequencesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["EpisodeSequencesResource_get"])
    def get(self, episode_id):
        """
        Get episode sequences
        """
        if not fields.is_valid_id(episode_id):
            return []
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        criterions = query.get_query_criterions_from_request(request)
        criterions["parent_id"] = episode_id
        if permissions.has_vendor_permissions():
            return permissions_service.mask_metadata(
                "Sequence",
                shots_service.get_sequences_for_episode(
                    episode_id, only_assigned=True
                ),
            )
        else:
            return permissions_service.mask_metadata(
                "Sequence", shots_service.get_sequences(criterions)
            )


class EpisodeTaskTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["EpisodeTaskTypesResource_get"])
    def get(self, episode_id):
        """
        Get episode task types
        """
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        permissions_service.check_entity_access(episode_id)
        return tasks_service.get_task_types_for_episode(episode_id)


class EpisodeTasksResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["EpisodeTasksResource_get"])
    def get(self, episode_id):
        """
        Get episode tasks
        """
        episode = shots_service.get_episode(episode_id)
        permissions_service.check_project_access(episode["project_id"])
        permissions_service.check_entity_access(episode["id"])
        if permissions.has_vendor_permissions():
            return user_service.get_tasks_for_entity(episode["id"])
        return tasks_service.get_tasks_for_episode(episode_id)


class SequenceResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["SequenceResource_get"])
    def get(self, sequence_id):
        """
        Get sequence
        """
        sequence = shots_service.get_full_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        permissions_service.check_entity_access(sequence["id"])
        return permissions_service.mask_entity_metadata("Sequence", sequence)

    @jwt_required()
    @swag_from(SPECS["SequenceResource_delete"])
    def delete(self, sequence_id):
        """
        Delete sequence
        """
        force = self.get_force()
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_entity_delete_access(sequence, force=force)
        cascade_deletion_service.remove_sequence(sequence_id, force=force)
        return "", 204


class SequencesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["SequencesResource_get"])
    def get(self):
        """
        Get sequences
        """
        criterions = query.get_query_criterions_from_request(request)
        if "episode_id" in criterions:
            episode = shots_service.get_episode(criterions["episode_id"])
            criterions["project_id"] = episode["project_id"]
            criterions["parent_id"] = episode["id"]
            del criterions["episode_id"]
        permissions_service.check_project_access(
            criterions.get("project_id", None)
        )
        if permissions.has_vendor_permissions():
            project_id = criterions.get("project_id", None)
            if project_id is not None:
                return permissions_service.mask_metadata(
                    "Sequence",
                    shots_service.get_sequences_for_project(
                        project_id, only_assigned=True, **self.get_paging()
                    ),
                    project_id,
                )
            return []
        return permissions_service.mask_metadata(
            "Sequence",
            shots_service.get_sequences(criterions, **self.get_paging()),
        )


class SequenceShotsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SequenceShotsResource_get"])
    def get(self, sequence_id):
        """
        Get sequence shots
        """
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        criterions = query.get_query_criterions_from_request(request)
        criterions["parent_id"] = sequence_id
        permissions_service.scope_criterions_to_role(criterions)
        return shots_service.get_shots(criterions)


class ProjectScenesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["ProjectScenesResource_get"])
    def get(self, project_id):
        """
        Get project scenes
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        only_assigned = permissions.has_vendor_permissions()
        return permissions_service.mask_metadata(
            "Scene",
            shots_service.get_scenes_for_project(
                project_id, only_assigned=only_assigned, **self.get_paging()
            ),
            project_id,
        )

    @jwt_required()
    @swag_from(SPECS["ProjectScenesResource_post"])
    def post(self, project_id):
        """
        Create project scene
        """
        body = validation.validate_request_body(NewSceneSchema)
        projects_service.get_project(project_id)
        permissions_service.check_manager_project_access(project_id)
        scene = shots_service.create_scene(
            project_id,
            str(body.sequence_id) if body.sequence_id else None,
            body.name,
            created_by=persons_service.get_current_user()["id"],
        )
        return scene, 201


class SequenceScenesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SequenceScenesResource_get"])
    def get(self, sequence_id):
        """
        Get sequence scenes
        """
        sequence = shots_service.get_sequence(sequence_id)
        permissions_service.check_project_access(sequence["project_id"])
        permissions_service.check_entity_access(sequence_id)
        return permissions_service.mask_metadata(
            "Scene",
            permissions_service.keep_entities_a_vendor_reaches(
                shots_service.get_scenes_for_sequence(sequence_id)
            ),
        )


class SceneTaskTypesResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SceneTaskTypesResource_get"])
    def get(self, scene_id):
        """
        Get scene task types
        """
        scene = shots_service.get_scene(scene_id)
        permissions_service.check_project_access(scene["project_id"])
        permissions_service.check_entity_access(scene["id"])
        return tasks_service.get_task_types_for_entity(scene_id)


class SceneTasksResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SceneTasksResource_get"])
    def get(self, scene_id):
        """
        Get scene tasks
        """
        scene = shots_service.get_scene(scene_id)
        permissions_service.check_project_access(scene["project_id"])
        permissions_service.check_entity_access(scene["id"])
        return tasks_service.get_tasks_for_scene(scene_id)


class SceneShotsResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["SceneShotsResource_get"])
    def get(self, scene_id):
        """
        Get scene shots
        """
        scene = shots_service.get_scene(scene_id)
        permissions_service.check_project_access(scene["project_id"])
        permissions_service.check_entity_access(scene["id"])
        return permissions_service.mask_metadata(
            "Shot",
            permissions_service.keep_entities_a_vendor_reaches(
                scenes_service.get_shots_by_scene(scene_id)
            ),
        )

    @jwt_required()
    @swag_from(SPECS["SceneShotsResource_post"])
    def post(self, scene_id):
        """
        Link shot to scene
        """
        body = validation.validate_request_body(AddShotToSceneSchema)

        scene = shots_service.get_scene(scene_id)
        permissions_service.check_project_edition_access(scene["project_id"])
        shot = shots_service.get_shot(str(body.shot_id))
        if shot["project_id"] != scene["project_id"]:
            raise permissions.PermissionDenied
        return scenes_service.add_shot_to_scene(scene, shot), 201


class RemoveShotFromSceneResource(MethodView):
    @jwt_required()
    @swag_from(SPECS["RemoveShotFromSceneResource_delete"])
    def delete(self, scene_id, shot_id):
        """
        Delete given shot from given scene.
        """
        scene = shots_service.get_scene(scene_id)
        permissions_service.check_project_edition_access(scene["project_id"])
        shot = shots_service.get_shot(shot_id)
        if shot["project_id"] != scene["project_id"]:
            raise permissions.PermissionDenied
        scenes_service.remove_shot_from_scene(scene, shot)
        return "", 204


class ShotVersionsResource(MethodView):
    """
    Get the versions of a shot.
    """

    @jwt_required()
    @swag_from(SPECS["ShotVersionsResource_get"])
    def get(self, shot_id):
        """
        Get shot versions
        """
        shot = shots_service.get_shot(shot_id)
        permissions_service.check_project_access(shot["project_id"])
        permissions_service.check_entity_access(shot["id"])
        return permissions_service.mask_metadata(
            "Shot",
            shots_service.get_shot_versions(shot_id),
            project_id=shot["project_id"],
        )


def get_quotas(resource, project_id, task_type_id=None, person_id=None):
    """
    Read the `count_mode` and `studio_id` query parameters of the request
    and return the matching quotas: weighted or raw, from the feedback
    dates or from the done dates.
    """
    args = resource.get_args(
        [
            ("count_mode", "weighted", False, str),
            ("studio_id", None, False, str),
        ]
    )
    count_mode = args["count_mode"]
    if count_mode not in ["weighted", "weighteddone", "feedback", "done"]:
        raise WrongParameterException(
            "count_mode must be equal to weighted, weigtheddone, feedback"
            ", or done"
        )

    if "weighted" in count_mode:
        get_quotas_for_mode = quotas_service.get_weighted_quotas
    else:
        get_quotas_for_mode = quotas_service.get_raw_quotas
    return get_quotas_for_mode(
        project_id,
        task_type_id=task_type_id,
        person_id=person_id,
        studio_id=args["studio_id"],
        feedback="done" not in count_mode,
    )


class ProjectQuotasResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectQuotasResource_get"])
    def get(self, project_id, task_type_id):
        """
        Get project quotas
        """
        projects_service.get_project(project_id)
        permissions_service.check_project_access(project_id)
        permissions_service.block_access_to_client()
        permissions_service.block_access_to_vendor()
        quotas = get_quotas(self, project_id, task_type_id=task_type_id)
        if permissions.has_at_least_supervisor_permissions():
            return quotas
        # An artist reads their own productivity, not that of the others.
        person_id = persons_service.get_current_user()["id"]
        if person_id not in quotas:
            return {}
        return {person_id: quotas[person_id], "total": quotas[person_id]}


class ProjectPersonQuotasResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["ProjectPersonQuotasResource_get"])
    def get(self, project_id, person_id):
        """
        Get project person quotas
        """
        projects_service.get_project(project_id)
        permissions_service.resolve_project_role(project_id)
        permissions_service.block_access_to_client()
        if (
            permissions.has_manager_permissions()
            or permissions.has_supervisor_permissions()
        ):
            permissions_service.check_project_access(project_id)
        else:
            permissions_service.check_person_access(person_id)
        return get_quotas(self, project_id, person_id=person_id)


class SetShotsFramesResource(MethodView, ArgsMixin):
    @jwt_required()
    @swag_from(SPECS["SetShotsFramesResource_post"])
    def post(self, project_id, task_type_id):
        """
        Set shots frames
        """
        permissions_service.check_manager_project_access(project_id)
        if not fields.is_valid_id(task_type_id) or not fields.is_valid_id(
            project_id
        ):
            raise WrongParameterException("Invalid project or task type id")

        episode_id = self.get_episode_id()
        if not episode_id in ["", None] and not fields.is_valid_id(episode_id):
            raise WrongParameterException("Invalid episode id")

        if episode_id == "":
            episode_id = None

        return shots_service.set_frames_from_task_type_preview_files(
            project_id,
            task_type_id,
            episode_id=episode_id,
        )
