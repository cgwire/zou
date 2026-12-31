import csv
import io
import os
import re
import uuid

from flask import current_app, request
from flask.views import MethodView
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from zou.app import app
from zou.app.exceptions import WrongParameterException
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    comments_service,
    entities_service,
    entity_types_service,
    metadata_descriptors_service,
    permissions_service,
    persons_service,
    projects_service,
    shots_service,
    task_types_service,
    tasks_service,
)
from zou.app.utils import csv_utils, permissions, string
from zou.app.utils.dbhelpers import build_db_error_message


class ImportRowException(Exception):
    message = ""
    line_number = 0

    def __init__(self, message, line_number, imported_rows=0):
        Exception.__init__(self, message)
        self.message = message
        self.line_number = line_number
        self.imported_rows = imported_rows


class RowException(Exception):
    message = ""

    def __init__(self, message):
        Exception.__init__(self, message)
        self.message = message


# The delimiters that the sniffer prefers, with the pipe and without the space:
# names hold spaces.
DELIMITERS = ",;\t|:"

# A control character that text does not hold, as is_single_column checks.
# Each line is a single cell, whatever delimiter the writer of the file used.
SINGLE_COLUMN_DELIMITER = "\x1f"


class SingleColumnDialect(csv.excel):
    delimiter = SINGLE_COLUMN_DELIMITER


def parse_priority(value):
    """
    Return the value as a task priority. If it is not a whole number from 0 to
    3, raise ValueError. Accept 2.0 too: pandas writes the whole numbers this
    way when their column has empty cells.
    """
    if not re.fullmatch(r"[0-3](\.0+)?", value):
        raise ValueError(value)
    return int(value[0])


PRIORITY_FORMAT = (parse_priority, "a whole number from 0 to 3")


class BaseCsvImportResource(MethodView, ArgsMixin):
    @jwt_required()
    def post(self, *args):
        # Authorize before anything goes to the disk, and always remove the
        # file at the end. Otherwise, any account could fill TMP_DIR: it could
        # post files to an import route that it cannot use.
        self.check_permissions(*args)
        uploaded_file = request.files["file"]
        file_name = f"{uuid.uuid4()}.csv"

        file_path = os.path.join(app.config["TMP_DIR"], file_name)
        uploaded_file.save(file_path)
        self.is_update = self.get_bool_parameter("update")

        try:
            result = self.run_import(file_path, *args)
            return result, 201
        # A malformed file is client input, not a server fault. A warning keeps
        # it out of the error monitoring, and the 400 still tells the user
        # which line to fix.
        except ImportRowException as e:
            current_app.logger.warning(
                f"Import row {e.line_number} failed: {e.message}"
            )
            return self.format_row_error(e), 400
        except csv.Error as e:
            current_app.logger.warning(f"Import failed: {e}")
            return self.format_error(e), 400
        finally:
            if os.path.exists(file_path):
                os.remove(file_path)

    def format_row_error(self, exception):
        return {
            "error": True,
            "message": exception.message,
            "line_number": exception.line_number,
            "imported_rows": exception.imported_rows,
        }

    def format_error(self, exception):
        return {"error": True, "message": str(exception)}

    def run_import(self, file_path, *args):
        """
        Import the rows one by one, with one commit for each row. A failure
        stops the import but keeps the rows imported before it. The
        imported_rows field of the error payload tells the client how many. To
        complete the job, fix the file and import it again with update=true.
        This second import is idempotent.
        """
        # post() checks the permissions before it writes the upload.
        result = []
        self.prepare_import(*args)
        # utf-8-sig removes the byte order mark at the start of a "CSV UTF-8"
        # file of Excel. Otherwise, the mark would be the start of the first
        # header.
        with open(file_path, newline="", encoding="utf-8-sig") as csvfile:
            # Decode the full file first: thus the import refuses a file in
            # another encoding, such as the Windows-1252 of a spreadsheet,
            # before it imports a row.
            try:
                csvfile.read()
            except UnicodeDecodeError:
                raise csv.Error("The file is not encoded in UTF-8")
            csvfile.seek(0)
            reader = csv.DictReader(csvfile, dialect=self.get_dialect(csvfile))
            for row in reader:
                # reader.line_num is the real file line (header included),
                # so errors point at the line the user sees in the file.
                line_number = reader.line_num
                # Spreadsheets often export empty lines with only separators:
                # they hold nothing to import.
                if not any(
                    isinstance(value, str) and value.strip()
                    for value in row.values()
                ):
                    continue
                row = {
                    column: csv_utils.unescape_formula(value)
                    for column, value in row.items()
                }
                try:
                    row = self.import_row(row, *args)
                    result.append(row)
                except IntegrityError as e:
                    raise ImportRowException(
                        build_db_error_message(e), line_number, len(result)
                    )
                except RowException as e:
                    raise ImportRowException(
                        e.message, line_number, len(result)
                    )
                except KeyError as e:
                    raise ImportRowException(
                        f"A columns is missing: {str(e)}",
                        line_number,
                        len(result),
                    )
                except ValueError as e:
                    raise ImportRowException(
                        f"A value is invalid: {str(e)}",
                        line_number,
                        len(result),
                    )
                except Exception as e:
                    # The user still gets the line, but an unexpected
                    # error can be a bug or a database failure: keep its
                    # stack for Sentry.
                    current_app.logger.error(
                        f"Import of CSV line {line_number} failed",
                        exc_info=True,
                    )
                    raise ImportRowException(
                        build_db_error_message(e), line_number, len(result)
                    )
        return result

    def get_dialect(self, csvfile):
        sniffer = csv.Sniffer()
        sample = csvfile.read(8192)
        csvfile.seek(0)
        # The sniffer can take a word between apostrophes, as in rock 'n' roll,
        # for a cell. Sniff without the apostrophes if the cells are between
        # double quotes, as in the files that Kitsu sends, or if the answer is
        # a space. A file that starts with an apostrophe uses them as quotes.
        text = sample if sample.startswith("'") else sample.replace("'", "")
        if re.search('^"', sample, re.MULTILINE):
            sample = text
        try:
            dialect = sniffer.sniff(sample)
            if dialect.delimiter == " ":
                dialect = sniffer.sniff(text)
        except csv.Error:
            # The sniffer gives up on a file of a single column.
            if self.is_single_column(csvfile, SingleColumnDialect):
                return SingleColumnDialect
            raise
        dialect.doublequote = True
        # Or it uses the quote of the cells as the delimiter, which Python 3.13
        # refuses, or a letter of the names.
        if (
            dialect.delimiter == dialect.quotechar
            or dialect.delimiter.isalnum()
        ):
            if not self.is_single_column(csvfile, dialect):
                raise csv.Error("Could not determine delimiter")
            dialect.delimiter = SINGLE_COLUMN_DELIMITER
        return dialect

    def is_single_column(self, csvfile, dialect):
        """
        Tell whether the given file holds a single column. Read the file with
        the quote and the spacing of the given dialect. A file with a single
        column has:
        - a header on its first line,
        - quoted cells that are well-formed,
        - outside these cells, no comma, semicolon, tab, pipe or colon, and no
          delimiter of a single column.
        Such a delimiter leaves a doubt: a name can hold it, or a line can hold
        more cells than the header names. A quote left open would merge the
        next lines into one name.
        """
        content = csvfile.read()
        csvfile.seek(0)
        header = content.splitlines()[0] if content else ""
        try:
            return header != "" and not any(
                len(cells) > 1
                for delimiter in DELIMITERS + SINGLE_COLUMN_DELIMITER
                for cells in csv.reader(
                    io.StringIO(content, newline=""),
                    dialect,
                    delimiter=delimiter,
                    strict=True,
                )
            )
        except csv.Error:
            return False

    def prepare_import(self, *args):
        pass

    def check_permissions(self, *args):
        return permissions.check_manager_permissions()

    def import_row(self, *args):
        pass

    def add_to_cache_if_absent(self, cache, retrieve_function, name):
        if name not in cache:
            cache[name] = retrieve_function(name)
        return cache[name]

    def get_id_from_cache(self, cache, name):
        cached_object = cache[name]
        if isinstance(cached_object, dict):
            return cached_object["id"]
        else:
            return cached_object.id


class BaseCsvProjectImportResource(BaseCsvImportResource, ArgsMixin):
    def check_permissions(self, project_id, *args):
        """
        An import into a production requires the right to manage that
        production. The manager role on another production is not enough. The
        OTIO import and the CSV exports do the same check on the project.
        """
        return permissions_service.check_manager_project_access(project_id)

    def get_or_create_episode(self, project_id, name):
        """
        Return the episode with the given name. If the production does not have
        it yet, create it with a task for each Episode task type of the
        project. Kitsu and the episodes import do the same.
        """
        is_missing = (
            entities_service.find_entity_raw(
                name=name,
                project_id=project_id,
                entity_type_id=entity_types_service.get_episode_type()["id"],
            )
            is None
        )
        episode = shots_service.create_episode(
            project_id, name, created_by=self.current_user_id
        )
        if is_missing:
            # Serialized first: create_tasks commits, and the commit expires
            # the active records.
            task_types = [
                task_type.serialize()
                for task_type in projects_service.get_project_task_types_raw(
                    project_id, "Episode"
                )
            ]
            for task_type in task_types:
                tasks_service.create_tasks(task_type, [episode])
        return episode

    def get_descriptor_field_map(self, project_id, entity_type):
        """
        Return the metadata descriptors of the project for the given entity
        type, by name. Also reset the person lookup of get_person_id.
        """
        descriptor_map = {}
        self.person_lookup = None
        descriptors = metadata_descriptors_service.get_metadata_descriptors(
            project_id
        )
        for descriptor in descriptors:
            if descriptor["entity_type"] == entity_type:
                descriptor_map[descriptor["name"]] = descriptor
        return descriptor_map

    def get_descriptor_values(self, row, data=None):
        """
        Return a new data dict: the given base data, with the metadata
        descriptor cells of the row merged in. Store the typed values in their
        canonical form: booleans as true/false strings, persons as their ID.
        """
        new_data = dict(data or {})
        for name, descriptor in self.descriptor_fields.items():
            if name in row:
                value = row[name]
                # An empty cell means "not set": store it as is. Do not give it
                # to the typed conversions: strtobool raises on "".
                if value not in (None, ""):
                    if descriptor["data_type"] == "boolean":
                        value = "true" if string.strtobool(value) else "false"
                    elif descriptor["data_type"] == "person":
                        value = self.get_person_id(value)
                new_data[descriptor["field_name"]] = value
        return new_data

    def get_person_lookup(self):
        """
        Return a dict that maps the IDs, emails and full names, in lower case,
        to the person IDs. If several persons have the same name, the name is
        the one of the active person. If more than one is active, it maps to
        None.
        """
        lookup = {}
        homonyms = {}
        for person in persons_service.get_persons_raw():
            name = person.full_name.lower()
            homonyms.setdefault(name, []).append(person)
            lookup[str(person.id)] = str(person.id)
            if person.email:
                lookup[person.email.lower()] = str(person.id)
        for name, persons in homonyms.items():
            if len(persons) > 1:
                persons = [
                    person
                    for person in persons
                    if person.active and not person.is_bot
                ]
            lookup[name] = str(persons[0].id) if len(persons) == 1 else None
        return lookup

    def get_person_id(self, value):
        """
        Resolve a person cell to a person ID. Accept the full name, the email
        or the ID of the person. Thus the CSV files that Kitsu exports (full
        names) and the older files with raw IDs both import correctly.
        """
        if value in (None, ""):
            return value
        if self.person_lookup is None:
            self.person_lookup = self.get_person_lookup()
        key = value.strip().lower()
        if key not in self.person_lookup:
            raise RowException(f"Person not found for {value}")
        person_id = self.person_lookup[key]
        if person_id is None:
            raise RowException(
                f"Several persons are named {value}, use the email instead"
            )
        return person_id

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

    def get_assignation_ids(self, row, task_type_name):
        """
        Resolve the "<task type> assignations" cell to person IDs. The cell
        holds full names, emails or IDs, with commas between them. The export
        writes full names. An empty or absent cell means no change of
        assignation.
        """
        value = row.get(f"{task_type_name} assignations", None)
        if value in (None, ""):
            return []
        return [
            self.get_person_id(name)
            for name in value.split(",")
            if name.strip() != ""
        ]

    def get_priority(self, row, task_type_name):
        """
        Return the priority of the "<task type> priority" cell, or None if the
        cell is empty or absent. A metadata descriptor can have the name of
        this column: the cell is then its value, not a priority.
        """
        column = f"{task_type_name} priority"
        if column in self.descriptor_fields:
            return None
        return self.read_cell(row, column, PRIORITY_FORMAT)

    def prepare_task_statuses(self, project_id):
        """
        Load the task statuses, and the IDs of those that the production
        offers: for all its task types, and for each one that has its own.
        """
        self.task_statuses = task_types_service.get_task_statuses()
        self.production_status_ids = [
            status["id"]
            for status in projects_service.get_project_task_statuses(
                project_id
            )
        ]
        self.task_type_status_ids = (
            projects_service.get_task_statuses_by_task_type(project_id)
        )

    def get_task_status_ids(self, cell, task_type_id):
        """
        Return the IDs of the task statuses that a cell stands for: first the
        one to set, then those that a task keeps if it already has them. If no
        status matches, raise RowException.

        A cell holds the name or the short name of a status, in any case.
        Several statuses can match, for example an archived one and its
        replacement. The one to set is a status that the production offers,
        then an active one, then the one with this exact short name, then with
        this exact name. A status of the concepts is the last choice: these
        imports have no concept. A task keeps a status that is as good as this
        one, or that has this exact short name, as the exports write it.
        """
        task_statuses = [
            status
            for status in self.task_statuses
            if cell.lower()
            in (status["name"].lower(), status["short_name"].lower())
        ]
        if not task_statuses:
            raise RowException(f"Task status not found for {cell}")
        offered_ids = (
            self.task_type_status_ids.get(task_type_id)
            or self.production_status_ids
        )

        def get_rank(status):
            # The flags can be null. An empty list of offered IDs means all.
            return (
                bool(status["for_concept"]),
                status["id"] not in offered_ids,
                bool(status["archived"]),
                status["short_name"] != cell,
                status["name"] != cell,
            )

        task_statuses.sort(key=get_rank)
        best_rank = get_rank(task_statuses[0])
        return [
            status["id"]
            for status in task_statuses
            if get_rank(status) == best_rank or status["short_name"] == cell
        ]

    def get_tasks_update(self, row, task_types):
        """
        Return the task changes of the row: one entry for each task type with a
        filled status, comment, assignation or priority cell. If a status is
        unknown or a priority is not valid, raise RowException.
        """
        tasks_update = []
        for task_type in task_types:
            task_status_name = row.get(task_type["name"], None)
            task_status_ids = []
            if task_status_name not in [None, ""]:
                task_status_ids = self.get_task_status_ids(
                    task_status_name, task_type["id"]
                )

            # An empty cell holds no comment, as a missing column does.
            task_comment_text = (
                row.get(f"{task_type['name']} comment", None) or None
            )
            task_assignees = self.get_assignation_ids(row, task_type["name"])
            task_priority = self.get_priority(row, task_type["name"])

            creates_task = (
                len(task_status_ids) > 0
                or task_comment_text is not None
                or len(task_assignees) > 0
            )
            if creates_task or task_priority is not None:
                tasks_update.append(
                    {
                        "task_type_id": task_type["id"],
                        "task_status_ids": task_status_ids,
                        "comment": task_comment_text,
                        "assignees": task_assignees,
                        "priority": task_priority,
                        "creates_task": creates_task,
                    }
                )

        return tasks_update

    def apply_task_update(self, task, task_update):
        """
        Add the assignees of the task update to the task, post a comment for a
        new status or a comment, and set the priority if it changes.
        """
        # Assignations only add people: an import never removes one.
        already_assigned = set(task.get("assignees") or [])
        for person_id in task_update["assignees"]:
            if person_id not in already_assigned:
                tasks_service.assign_task(
                    task["id"], person_id, self.current_user_id
                )
        # A row without a status, or with a cell that stands for the status of
        # the task, keeps it: it posts no empty comment.
        current_status_id = task["task_status_id"]
        task_status_ids = task_update["task_status_ids"]
        task_status_id = current_status_id
        if task_status_ids and current_status_id not in task_status_ids:
            task_status_id = task_status_ids[0]
        if (
            task_update["comment"] is not None
            or task_status_id != current_status_id
        ):
            try:
                comments_service.create_comment(
                    self.current_user_id,
                    task["id"],
                    task_status_id,
                    task_update["comment"] or "",
                    [],
                    {},
                    "",
                )
            except WrongParameterException as e:
                raise RowException(str(e))
        priority = task_update["priority"]
        # A null priority counts as 0.
        if priority is not None and priority != (task["priority"] or 0):
            tasks_service.update_task(task["id"], {"priority": priority})

    def apply_tasks_update(self, tasks_map, tasks_update, entity):
        """
        Apply each task change of the row to the task of its task type, in the
        given map of task type IDs to tasks. A task type without a task gets
        one: a filled cell can name a task type out of the workflow. A priority
        alone does not create the task.
        """
        for task_update in tasks_update:
            task_type_id = task_update["task_type_id"]
            if task_type_id not in tasks_map and task_update["creates_task"]:
                tasks_map[task_type_id] = tasks_service.create_task(
                    task_types_service.get_task_type(task_type_id),
                    entity.serialize(),
                )
            task = tasks_map.get(task_type_id)
            # None: another request created the task meanwhile, or the row has
            # only a priority for a task that does not exist.
            if task is not None:
                self.apply_task_update(task, task_update)
