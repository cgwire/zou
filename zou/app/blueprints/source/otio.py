import os
import pathlib
import re
from string import Template

from flask import current_app, request
from flask.views import MethodView
from flask_jwt_extended import jwt_required

from zou.app import config
from zou.app.blueprints.crud.base import build_db_error_message
from zou.app.exceptions import WrongParameterException
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    index_service,
    permissions_service,
    persons_service,
    projects_service,
    shots_service,
)
from zou.app.services.tasks_service import (
    create_tasks,
)
from zou.app.utils import fields
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")

# The time to match a clip name grows fast with its length.
MAX_CLIP_NAME_LENGTH = 255

mapping_substitutions_to_regex = {
    "${project_name}": r"(?P<project_name>\w*)",
    "$project_name": r"(?P<project_name>\w*)",
    "${episode_name}": r"(?P<episode_name>\w*)",
    "$episode_name": r"(?P<episode_name>\w*)",
    "${sequence_name}": r"(?P<sequence_name>\w*)",
    "$sequence_name": r"(?P<sequence_name>\w*)",
    "${shot_name}": r"(?P<shot_name>\w*)",
    "$shot_name": r"(?P<shot_name>\w*)",
}


def get_timecode_rate(fps):
    """
    Return the rate at which OTIO reads the timecodes. OTIO reads timecodes at
    SMPTE rates only, but a production stores a rounded NTSC rate: 29.97 for
    30000/1001, 23.976 or 23.98 for 24000/1001. If the rate is within a
    hundredth of an SMPTE rate, return the SMPTE rate. Otherwise, return the
    rate as is, and OTIO refuses it. A read at the nearest SMPTE rate would
    count the frames at another rate.
    """
    import opentimelineio as otio

    rate = otio.opentime.RationalTime.nearest_smpte_timecode_rate(fps)
    return rate if abs(rate - fps) < 0.01 else fps


def check_drop_frame_separators(file_path, rate):
    """
    If a drop-frame EDL at a drop-frame rate has no ';' timecode, raise
    ValueError. OTIO skips the FCM line of an EDL. It finds drop-frame
    timecodes only from their ';' separator. The drop-frame rates are
    30000/1001 and 60000/1001 fps. At these rates, OTIO would read a drop-frame
    EDL with ':' as non-drop-frame. At 29.97 fps, the error is 18 frames every
    10 minutes.
    """
    if rate not in (30000 / 1001, 60000 / 1001):
        return
    with open(file_path, encoding="utf-8", errors="replace") as edl_file:
        edl = edl_file.read()
    is_drop_frame = re.search(r"^\s*FCM:\s*DROP FRAME", edl, re.I | re.M)
    if is_drop_frame and not re.search(r"\d\d:\d\d:\d\d;\d\d", edl):
        raise ValueError(
            "the EDL declares drop frame without HH:MM:SS;FF timecodes"
        )


class OTIOBaseResource(MethodView, ArgsMixin):

    @jwt_required()
    @swag_from(SPECS["OTIOBaseResource_post"])
    def post(self, project_id, episode_id=None):
        """
        Import otio base
        """
        args = self.post_args()
        permissions_service.check_manager_project_access(project_id)
        if (
            episode_id is not None
            and shots_service.get_episode(episode_id)["project_id"]
            != project_id
        ):
            raise WrongParameterException(
                "The episode is not an episode of the project."
            )
        uploaded_file = request.files["file"]
        # run_import selects the OTIO adapter from the extension.
        extension = os.path.splitext(uploaded_file.filename or "")[1]
        extension = re.sub(r"[^A-Za-z0-9.]", "", extension)
        file_path = os.path.join(
            config.TMP_DIR, f"{fields.gen_uuid()}{extension}"
        )
        uploaded_file.save(file_path)
        try:
            result = self.run_import(
                file_path,
                project_id,
                episode_id,
                args["naming_convention"],
                args["match_case"],
            )
        except WrongParameterException:
            # This is a user input error (unsupported or unparseable file). The
            # global handler answers 400 and writes no server error log.
            raise
        except Exception as e:
            # An unparseable timeline is client input: write a warning and
            # answer 400. Do not report it as a server error.
            current_app.logger.warning(
                f"Import OTIO failed: {type(e).__name__}: {str(e)}"
            )
            return {
                "error": True,
                "message": f"{type(e).__name__}: {build_db_error_message(e)}",
            }, 400
        finally:
            os.remove(file_path)
        return result, 201

    def post_args(self):
        return {}

    def prepare_import(
        self, project_id, episode_id, naming_convention, match_case
    ):
        """
        Load the project, its sequences and its shots (the shots of the episode
        in a TV show). Map each shot name that the naming convention gives to
        the shot ID.
        """
        self.sequence_map = {}
        self.shot_map = {}
        self.project_id = project_id
        self.project = projects_service.get_project(project_id)
        self.is_tv_show = projects_service.is_tv_show(self.project)
        self.episode_id = episode_id
        self.task_types_in_project_for_shots = (
            projects_service.get_project_task_types_raw(project_id, "Shot")
        )
        self.current_user_id = persons_service.get_current_user()["id"]

        self.naming_convention = naming_convention
        # The text around the tokens is literal: a regular expression of the
        # client could hold the process for minutes on one clip name.
        regex_naming_convention = re.escape(naming_convention)
        for k, v in mapping_substitutions_to_regex.items():
            regex_naming_convention = regex_naming_convention.replace(
                re.escape(k), v
            )
        self.regex_pattern = re.compile(regex_naming_convention)
        self.match_case = match_case

        if self.is_tv_show:
            self.episode = shots_service.get_episode(episode_id)
            sequences = shots_service.get_sequences_for_episode(episode_id)
            shots = shots_service.get_shots_for_episode(episode_id)
        else:
            sequences = shots_service.get_sequences({"project_id": project_id})
            shots = shots_service.get_shots({"project_id": project_id})
        # Same lookup as the one of create_sequence, so that a sequence
        # found here is the one create_sequence would return.
        self.sequence_ids_by_name = {
            sequence["name"]: sequence["id"]
            for sequence in sequences
            if sequence["parent_id"] == episode_id
            and sequence["project_id"] == project_id
        }
        for sequence in sequences:
            self.sequence_map[sequence["id"]] = sequence["name"]

        template = Template(self.naming_convention)
        for shot in shots:
            sequence_key = self.sequence_map.get(shot["parent_id"], "")
            substitutions = {
                "project_name": self.project["name"],
                "sequence_name": sequence_key,
                "shot_name": shot["name"],
            }
            if self.is_tv_show:
                substitutions["episode_name"] = self.episode["name"]
            key = template.substitute(substitutions)
            if not self.match_case:
                key = key.lower()
            self.shot_map[key] = shot["id"]

    def run_import(
        self,
        file_path,
        project_id,
        episode_id,
        naming_convention,
        match_case,
    ):
        """
        Read the timeline file, then create or update the shot of each clip.
        Index the saved shots and create the tasks of the new shots, also if a
        clip fails. Return the created and updated shots. If the file type is
        not supported or the file does not parse, raise
        WrongParameterException.
        """
        result = {"updated_shots": [], "created_shots": []}
        import opentimelineio as otio

        suffix = pathlib.Path(file_path).suffix.lstrip(".").lower()
        supported = otio.adapters.suffixes_with_defined_adapters(read=True)
        if suffix not in supported:
            raise WrongParameterException(
                f"Unsupported file type '.{suffix}'. Supported formats: "
                f"{', '.join(sorted(supported))}."
            )
        try:
            kwargs = {}
            if suffix == "edl":
                kwargs["rate"] = get_timecode_rate(
                    projects_service.get_project_fps(project_id)
                )
                check_drop_frame_separators(file_path, kwargs["rate"])
                kwargs["ignore_timecode_mismatch"] = True
            timeline = otio.adapters.read_from_file(file_path, **kwargs)
        except Exception as e:
            raise WrongParameterException(
                f"Failed to parse OTIO file: {str(e)}"
            )

        self.prepare_import(
            project_id,
            episode_id,
            naming_convention,
            match_case,
        )
        self.shot_ids_to_index = []
        try:
            self.import_clips(timeline, result)
        finally:
            # Index at the end, so that each clip does not wait for the
            # indexer. The shots saved before a failing clip stay imported: the
            # index gets them too.
            index_service.index_shots(self.shot_ids_to_index)
            # A new import would not create the tasks of the shots created
            # before a failing clip: they get them here.
            for task_type in self.task_types_in_project_for_shots:
                create_tasks(task_type.serialize(), result["created_shots"])

        return result

    def import_clips(self, timeline, result):
        """
        Create or update the shot of every clip of the timeline, and list
        them in result.
        """
        import opentimelineio as otio

        for video_track in timeline.video_tracks():
            for track in video_track:
                if isinstance(track, otio.schema.Clip):
                    name = os.path.splitext(track.name)[0]
                    if not name:
                        if getattr(track.media_reference, "name_prefix", None):
                            name = track.media_reference.name_prefix
                        elif getattr(track.media_reference, "name", None):
                            name = os.path.splitext(
                                track.media_reference.name
                            )[0]
                        elif getattr(
                            track.media_reference, "target_url", None
                        ):
                            name = os.path.splitext(
                                os.path.basename(
                                    track.media_reference.target_url
                                )
                            )[0]
                    name_to_search = name if self.match_case else name.lower()
                    if name_to_search in self.shot_map:
                        shot_id = self.shot_map[name_to_search]
                        future_shot_values = shots_service.get_shot(shot_id)
                    else:
                        shot_id = None
                        matched_values = None
                        if len(name) <= MAX_CLIP_NAME_LENGTH:
                            matched_values = re.match(self.regex_pattern, name)
                        if matched_values is None:
                            raise KeyError(
                                "No matched value while extracting shot informations."
                            )
                        shot_infos_extracted = matched_values.groupdict()
                        if "sequence_name" not in shot_infos_extracted.keys():
                            raise KeyError(
                                "No sequence name found while extracting shot informations."
                            )
                        if "shot_name" not in shot_infos_extracted.keys():
                            raise KeyError(
                                "No shot name found while extracting shot informations."
                            )

                        sequence_id = self.sequence_ids_by_name.get(
                            shot_infos_extracted["sequence_name"]
                        )
                        if sequence_id is None:
                            sequence_id = shots_service.create_sequence(
                                self.project_id,
                                self.episode_id,
                                shot_infos_extracted["sequence_name"],
                                created_by=self.current_user_id,
                            )["id"]
                            self.sequence_ids_by_name[
                                shot_infos_extracted["sequence_name"]
                            ] = sequence_id

                        future_shot_values = {
                            "project_id": self.project_id,
                            "sequence_id": sequence_id,
                            "name": shot_infos_extracted["shot_name"],
                            "data": None,
                        }

                    data = future_shot_values["data"] or {}
                    try:
                        try:
                            data["frame_in"] = (
                                track.range_in_parent().start_time.to_frames()
                            )
                        except Exception:
                            data["frame_in"] = (
                                track.trimmed_range().start_time.to_frames()
                            )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Parsing frame_in failed: {type(e).__name__}: {str(e)}"
                        )
                    try:
                        try:
                            data["frame_out"] = (
                                track.range_in_parent()
                                .end_time_inclusive()
                                .to_frames()
                            )
                        except Exception:
                            data["frame_out"] = (
                                track.trimmed_range()
                                .end_time_inclusive()
                                .to_frames()
                            )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Parsing frame_out failed: {type(e).__name__}: {str(e)}"
                        )

                    future_shot_values["data"] = data

                    try:
                        future_shot_values["nb_frames"] = (
                            track.source_range.duration.to_frames()
                        )
                    except Exception as e:
                        current_app.logger.warning(
                            f"Parsing nb_frames failed: {type(e).__name__}: {str(e)}"
                        )

                    if shot_id is None:
                        shot = shots_service.create_shot(
                            **future_shot_values,
                            created_by=self.current_user_id,
                            index=False,
                        )
                        result["created_shots"].append(shot)
                        # A timeline can use the same shot many times.
                        self.shot_map[name_to_search] = shot["id"]
                    else:
                        shot = shots_service.update_shot(
                            shot_id, future_shot_values, index=False
                        )
                        result["updated_shots"].append(shot)
                    self.shot_ids_to_index.append(shot["id"])


class OTIOImportResource(OTIOBaseResource):

    @jwt_required()
    @swag_from(SPECS["OTIOImportResource_post"])
    def post(self, **kwargs):
        """
        Import otio EDL
        """
        return super().post(**kwargs)

    def post_args(self):
        return self.get_args(
            [
                (
                    "naming_convention",
                    "${project_name}_${sequence_name}-${shot_name}",
                    False,
                    str,
                ),
                ("match_case", True, False, fields.boolean),
            ]
        )


class OTIOImportEpisodeResource(OTIOBaseResource):

    @jwt_required()
    @swag_from(SPECS["OTIOImportEpisodeResource_post"])
    def post(self, **kwargs):
        """
        Import episode otio
        """
        return super().post(**kwargs)

    def post_args(self):
        return self.get_args(
            [
                (
                    "naming_convention",
                    "${project_name}_${episode_name}-${sequence_name}-${shot_name}",
                    False,
                    str,
                ),
                ("match_case", True, False, fields.boolean),
            ]
        )
