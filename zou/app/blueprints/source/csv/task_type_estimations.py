import math
from datetime import timedelta

from flask_jwt_extended import jwt_required
from slugify import slugify

from zou.app import config
from zou.app.blueprints.source.csv.base import (
    BaseCsvProjectImportResource,
    RowException,
)
from zou.app.services import (
    assets_service,
    closures_service,
    edits_service,
    organisation_service,
    permissions_service,
    shots_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import date_helpers, permissions
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi.yml")


def snap_to_whole(value):
    """
    If the given float is very near a whole number, return that whole number.
    Otherwise, return the value. For example, 2.05 hours make
    122.99999999999999 minutes, and 22.8 hours at 7.6 hours a day make
    3.0000000000000004 days.
    """
    whole = round(value)
    return whole if abs(value - whole) < 1e-6 else value


def parse_number(value):
    """
    Return the value as a float. If it is not a finite number, raise
    ValueError.
    """
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(value)
    return number


def parse_real_date(value):
    """
    Return the day at 10:00 UTC. Each user counts a real date on their own
    calendar day. From UTC-10 (Hawaii) to UTC+13 (New Zealand in summer), 10:00
    UTC stays on that day. West of UTC, midnight would fall on the day before.
    """
    return date_helpers.get_date_from_string(value) + timedelta(hours=10)


def parse_changed_real_date(value):
    """
    Return a real date that changes the stored one. A typo in the year, such as
    0024, would spread the task over centuries of quota days. Thus the year
    must be from 2000 to 2100.
    """
    real_date = parse_real_date(value)
    if not 2000 <= real_date.year <= 2100:
        raise ValueError(value)
    return real_date


DATE_FORMAT = (date_helpers.get_date_from_string, "YYYY-MM-DD")
REAL_DATE_FORM = "a YYYY-MM-DD date from 2000 to 2100"
REAL_DATE_FORMAT = (parse_real_date, REAL_DATE_FORM)
CHANGED_REAL_DATE_FORMAT = (parse_changed_real_date, REAL_DATE_FORM)
NUMBER_FORMAT = (parse_number, "a number with a dot, such as 1.5")
WHOLE_NUMBER_FORMAT = (int, "a whole number")

# The real dates of a task, by the column name that Kitsu gives them. Status
# changes set these dates.
REAL_DATE_COLUMNS = {
    "WIP date": "real_start_date",
    "Feedback date": "end_date",
    "Approval date": "done_date",
}


class TaskTypeEstimationsCsvImportResource(BaseCsvProjectImportResource):

    def check_permissions(self, project_id, task_type, episode_id=None):
        return permissions_service.check_supervisor_project_task_type_access(
            project_id, task_type["id"]
        )

    # The task type is read before the base class checks the session.
    @jwt_required()
    @swag_from(SPECS["TaskTypeEstimationsCsvImportResource_post"])
    def post(self, project_id, task_type_id, episode_id=None):
        """
        Import task type estimations csv
        """
        task_type = task_types_service.get_task_type(task_type_id)
        return super().post(project_id, task_type, episode_id)

    def prepare_import(self, project_id, task_type, episode_id=None):
        self.organisation = organisation_service.get_organisation()
        self.working_days = organisation_service.get_working_days()
        self.closed_dates = closures_service.get_closed_dates()
        self.reads_real_dates = (
            config.EXPERT_MODE_ENABLED and permissions.has_admin_permissions()
        )
        self.for_entity = task_type["for_entity"]
        self.own_episode_id = None
        self.candidates = {}
        self.tasks_map = {}
        self.entity_label = f"{self.for_entity.lower()}s"
        self.no_episode_label = (
            "main pack" if self.for_entity == "Asset" else "no episode"
        )
        episodes = shots_service.get_episodes({"project_id": project_id})
        self.episode_names = {
            episode["id"]: episode["name"] for episode in episodes
        }
        self.descriptor_fields = {
            name: descriptor
            for name, descriptor in self.get_descriptor_field_map(
                project_id, "Task"
            ).items()
            if descriptor["task_type_id"] == task_type["id"]
        }

        if self.for_entity == "Asset":
            self.add_asset_candidates(project_id, episode_id)
        elif self.for_entity == "Shot":
            self.add_shot_candidates(project_id, episode_id)
        elif self.for_entity == "Episode":
            # Ignore the episode of the route: older Kitsu versions post the
            # import of an episode task type under the current episode.
            for episode in episodes:
                self.add_candidate(episode, "", episode["id"])
        elif self.for_entity in ["Sequence", "Edit"]:
            self.add_episode_child_candidates(project_id, episode_id)

        for task in tasks_service.get_tasks_for_project_and_task_type(
            project_id, task_type["id"]
        ):
            self.tasks_map[task["entity_id"]] = task

    def add_asset_candidates(self, project_id, episode_id):
        asset_type_names = {
            asset_type["id"]: asset_type["name"]
            for asset_type in assets_service.get_asset_types_for_project(
                project_id
            )
        }
        criterions = {"project_id": project_id}
        if episode_id not in [None, "main", "all"]:
            # Get the assets of the episode and the assets cast into it, as the
            # task type page of the episode lists them. get_assets compares the
            # ID without a type conversion: a malformed ID would fail with a
            # 500.
            self.check_id_parameter(episode_id)
            criterions["episode_id"] = episode_id
            self.own_episode_id = episode_id
        assets = assets_service.get_assets(criterions)
        if episode_id == "main":
            # A None criterion would compile to "= NULL" and match nothing.
            assets = [asset for asset in assets if asset["source_id"] is None]
        for asset in assets:
            self.add_candidate(
                asset,
                asset_type_names[asset["entity_type_id"]],
                asset["source_id"],
            )

    def add_shot_candidates(self, project_id, episode_id):
        criterions = {"project_id": project_id}
        if episode_id is not None and episode_id not in ["main", "all"]:
            criterions["parent_id"] = episode_id
        sequences = shots_service.get_sequences(criterions)
        if episode_id == "main":
            # A None criterion would compile to "= NULL" and match nothing.
            sequences = [
                sequence
                for sequence in sequences
                if sequence["parent_id"] is None
            ]
        sequences = {sequence["id"]: sequence for sequence in sequences}
        for shot in shots_service.get_shots({"project_id": project_id}):
            sequence = sequences.get(shot["parent_id"])
            if sequence is not None:
                self.add_candidate(
                    shot, sequence["name"], sequence["parent_id"]
                )

    def add_episode_child_candidates(self, project_id, episode_id):
        """
        Register the sequences or the edits under the name of their episode as
        parent. If they have no episode, use an empty parent name.
        """
        criterions = {"project_id": project_id}
        if episode_id not in [None, "main", "all"]:
            criterions["parent_id"] = episode_id
        if self.for_entity == "Sequence":
            entities = shots_service.get_sequences(criterions)
        else:
            entities = edits_service.get_edits(criterions)
        if episode_id == "main":
            # A None criterion would compile to "= NULL" and match nothing.
            entities = [
                entity for entity in entities if entity["parent_id"] is None
            ]
        for entity in entities:
            self.add_candidate(
                entity,
                self.episode_names.get(entity["parent_id"], ""),
                entity["parent_id"],
            )

    def add_candidate(self, entity, parent_name, episode_id):
        """
        Register an entity that a row can name, under the slug of its name.
        Keep the episode ID (the source of an asset) to tell the candidates
        apart.
        """
        self.candidates.setdefault(slugify(entity["name"]), []).append(
            {
                "id": entity["id"],
                "name": entity["name"],
                "parent_name": parent_name,
                "parent_key": slugify(parent_name),
                "episode_id": episode_id,
                # Kitsu hides both from the task type page and its export.
                "canceled": bool(entity.get("canceled"))
                or entity.get("status") == "canceled",
            }
        )

    def find_entity(self, parent, name):
        """
        Return the candidate that a row names, or None if there is no
        candidate. Compare the parent and the name separately, each through its
        slug: case, spaces and accents do not matter. If two or more candidates
        share the slugs, apply these rules in this order:
        - the candidates with exactly the name of the row win,
        - then the candidates that are not canceled win,
        - then, in an episode, its own assets win over the assets cast into it.
        If more than one candidate stays, refuse the row.
        """
        if name == "":
            return None
        parent_ignored = self.is_parent_ignored(parent)
        parent_key = slugify(parent)
        candidates = [
            candidate
            for candidate in self.candidates.get(slugify(name), [])
            if parent_ignored or candidate["parent_key"] == parent_key
        ]
        if len(candidates) > 1:
            candidates = [
                candidate
                for candidate in candidates
                if self.is_exact_match(candidate, parent, name)
            ] or candidates
        if len(candidates) > 1:
            candidates = [
                candidate
                for candidate in candidates
                if not candidate["canceled"]
            ] or candidates
        if len(candidates) > 1 and self.own_episode_id is not None:
            # The own assets of the episode win: a file that names only them
            # must still import, now that the cast assets match too.
            candidates = [
                candidate
                for candidate in candidates
                if candidate["episode_id"] == self.own_episode_id
            ] or candidates
        if len(candidates) > 1:
            raise RowException(
                f"{self.describe_row(parent, name)} matches "
                f"{len(candidates)} {self.entity_label}"
                f"{self.describe_episodes(candidates)}"
            )
        return candidates[0] if candidates else None

    def describe_row(self, parent, name):
        """
        Return the entity of the row as the error messages name it. If the
        parent counts, add the parent.
        """
        if self.is_parent_ignored(parent):
            return f"Entity '{name}'"
        return f"Entity '{name}' with parent '{parent}'"

    def describe_episodes(self, candidates):
        """
        Return the episodes of the candidates for an error message. If the
        project has no episodes, or for Episode rows, return an empty string.
        """
        if not self.episode_names or self.for_entity == "Episode":
            return ""
        labels = sorted(
            {
                self.episode_names.get(
                    candidate["episode_id"], self.no_episode_label
                )
                for candidate in candidates
            }
        )
        if len(labels) == 1:
            return f", all in {labels[0]}"
        return f", in episodes {', '.join(labels[:-1])} and {labels[-1]}"

    def is_parent_ignored(self, parent):
        """
        Tell whether the parent of the row does not count. Episode rows have no
        parent. A sequence or an edit row with an empty Parent names any
        episode in scope.
        """
        return self.for_entity == "Episode" or (
            self.for_entity in ["Sequence", "Edit"] and parent == ""
        )

    def is_exact_match(self, candidate, parent, name):
        """
        Tell whether the candidate has exactly the name and the parent name of
        the row. If the parent does not count, ignore it.
        """
        return candidate["name"].strip() == name and (
            self.is_parent_ignored(parent)
            or candidate["parent_name"].strip() == parent
        )

    def import_row(self, row, project_id, task_type, episode_id=None):
        # A column missing from the file raises the KeyError the base class
        # names. Only asset and shot rows need a parent.
        if self.for_entity in ["Asset", "Shot"]:
            parent = (row["Parent"] or "").strip()
        else:
            parent = (row.get("Parent") or "").strip()
        name = (row["Entity"] or "").strip()
        entity = self.find_entity(parent, name)
        if entity is None:
            raise RowException(f"{self.describe_row(parent, name)} not found")

        new_data = {}
        estimation = self.read_cell(row, "Estimation", NUMBER_FORMAT)
        if estimation is not None:
            new_data["estimation"] = self.get_estimation_minutes(estimation)

        nb_drawings = self.read_cell(row, "Drawings", WHOLE_NUMBER_FORMAT)
        if nb_drawings is not None:
            new_data["nb_drawings"] = nb_drawings

        start_date = self.read_cell(row, "Start date", DATE_FORMAT)
        if start_date is not None:
            new_data["start_date"] = start_date

        due_date = self.read_cell(row, "Due date", DATE_FORMAT)
        if due_date is not None:
            new_data["due_date"] = due_date
        elif new_data.get("start_date") and new_data.get("estimation"):
            new_data["due_date"] = date_helpers.add_business_days_to_date(
                new_data["start_date"],
                self.get_estimation_days(estimation) - 1,
                self.working_days,
                self.closed_dates,
            )

        difficulty = self.read_cell(row, "Difficulty", WHOLE_NUMBER_FORMAT)
        if difficulty is not None:
            new_data["difficulty"] = difficulty

        task = self.tasks_map.get(entity["id"])
        if task is None:
            raise RowException(
                f"{self.describe_row(parent, name)} "
                f"has no '{task_type['name']}' task"
            )

        if self.reads_real_dates:
            for column, field in REAL_DATE_COLUMNS.items():
                real_date = self.read_cell(row, column, REAL_DATE_FORMAT)
                stored_day = (task[field] or "")[:10]
                # An export gives the day of a real date, not its time. If the
                # import gets the same day back, the date keeps its time, for
                # all years. isoformat pads a year below 1000 as the stored day
                # does. On Linux, strftime does not.
                if (
                    real_date is not None
                    and real_date.date().isoformat() != stored_day
                ):
                    new_data[field] = self.read_cell(
                        row, column, CHANGED_REAL_DATE_FORMAT
                    )
            self.check_real_dates(task, new_data, parent, name)

        # Merge the descriptor cells into the metadata of the task, do not
        # replace it. Thus the metadata of the columns that the CSV does not
        # have stays.
        if any(field in row for field in self.descriptor_fields):
            new_data["data"] = self.get_descriptor_values(row, task["data"])

        # A later line for the same entity compares with what this one wrote.
        self.tasks_map[entity["id"]] = tasks_service.update_task(
            task["id"], new_data
        )

    def check_real_dates(self, task, new_data, parent, name):
        """
        Refuse the real dates that do not agree with the task status or
        with each other. A status change sets these dates with the same
        rules. A Feedback date needs a feedback status or a done status. An
        Approval date needs a done status. The WIP date comes first, then
        the Feedback date, then the Approval date. This check looks only at
        the dates that the row changes. Thus an export that you import
        again without changes passes.
        """
        status = task_types_service.get_task_status(task["task_status_id"])
        if "end_date" in new_data and not (
            status["is_feedback_request"] or status["is_done"]
        ):
            raise RowException(
                f"{self.describe_row(parent, name)} cannot get a Feedback "
                f"date: its task status '{status['name']}' is not a feedback "
                "or done status"
            )
        if "done_date" in new_data and not status["is_done"]:
            raise RowException(
                f"{self.describe_row(parent, name)} cannot get an Approval "
                f"date: its task status '{status['name']}' is not a done "
                "status"
            )
        days = {
            field: (
                new_data[field].date().isoformat()
                if field in new_data
                else (task[field] or "")[:10]
            )
            for field in REAL_DATE_COLUMNS.values()
        }
        columns = list(REAL_DATE_COLUMNS.items())
        for index, (column, field) in enumerate(columns):
            for later_column, later_field in columns[index + 1 :]:
                if (
                    (field in new_data or later_field in new_data)
                    and days[field]
                    and days[later_field]
                    and days[field] > days[later_field]
                ):
                    raise RowException(
                        f"{self.describe_row(parent, name)}: the {column} "
                        f"({days[field]}) comes after the {later_column} "
                        f"({days[later_field]})"
                    )

    def read_cell(self, row, column, value_format):
        """
        Return the parsed value of a cell, or None if the cell is empty. If the
        value does not parse, refuse it with the name of its column and the
        expected form.
        """
        value = (row.get(column) or "").strip()
        if value == "":
            return None
        parse, expected = value_format
        try:
            return parse(value)
        except ValueError:
            raise RowException(
                f"Invalid value in column '{column}': '{value}' "
                f"(expected {expected})"
            )

    def get_estimation_minutes(self, estimation):
        """
        Return in minutes an estimation in the unit that Kitsu uses to show and
        export estimations. This unit is hours if the organisation shows
        durations in hours, days otherwise.
        """
        if self.organisation["format_duration_in_hours"]:
            # Do not round: Kitsu stores the hours typed in its lists without
            # rounding. Whole minutes would bring 0.66 hours back as 0.67.
            return snap_to_whole(estimation * 60)
        return round(estimation * self.organisation["hours_by_day"] * 60)

    def get_estimation_days(self, estimation):
        """
        Return in days an estimation in the unit that Kitsu uses to show and
        export estimations.
        """
        if self.organisation["format_duration_in_hours"]:
            return snap_to_whole(
                estimation / self.organisation["hours_by_day"]
            )
        return estimation


class TaskTypeEstimationsEpisodeCsvImportResource(
    TaskTypeEstimationsCsvImportResource
):
    @swag_from(SPECS["TaskTypeEstimationsEpisodeCsvImportResource_post"])
    def post(self, project_id, task_type_id, episode_id):
        """
        Import episode task type estimations csv
        """
        return super().post(project_id, task_type_id, episode_id)
