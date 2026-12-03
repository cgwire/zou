from flask import request

from zou.app.exceptions import WrongParameterException
from zou.app.utils import date_helpers, fields


class ArgsMixin(object):
    """
    Helpers that get the parameters of GET or POST requests.
    """

    def get_args(self, descriptors, location=None):
        """
        Return a dict of the arguments that the descriptors name. A
        descriptor is a name, a (name, default, required, type, action)
        tuple cut after any field, or a dict with the same keys. Read the
        query string and form values, then the JSON body, unless location
        names other request attributes. Raise WrongParameterException for
        a missing required argument or a value the type refuses.
        """
        if location is None:
            location = ["values", "json"] if request.is_json else ["values"]
        elif isinstance(location, str):
            location = [location]

        sources = []
        for source_name in location:
            if source_name == "json":
                json_body = request.get_json(silent=True)
                if isinstance(json_body, dict):
                    sources.append(json_body)
            else:
                sources.append(getattr(request, source_name))

        args = {}
        for descriptor in descriptors:
            action = None
            data_type = str
            required = False
            default = None

            if isinstance(descriptor, (list, tuple)):
                if len(descriptor) == 5:
                    name, default, required, data_type, action = descriptor
                elif len(descriptor) == 4:
                    name, default, required, data_type = descriptor
                elif len(descriptor) == 3:
                    name, default, required = descriptor
                elif len(descriptor) == 2:
                    name, default = descriptor
                elif len(descriptor) == 1:
                    name = descriptor[0]
                else:
                    raise ValueError
            elif isinstance(descriptor, str):
                name = descriptor
            elif isinstance(descriptor, dict):
                name = descriptor.get("name")
                required = descriptor.get("required", required)
                default = descriptor.get("default", default)
                action = descriptor.get("action", action)
                data_type = descriptor.get("type", data_type)

            args[name] = self._parse_arg(
                sources, name, default, required, data_type, action
            )
        return args

    @staticmethod
    def _parse_arg(sources, name, default, required, data_type, action):
        """
        Get the value of one argument from the request sources. The first
        source that contains the name gives the value, and data_type
        converts it. With action="append", return all the values as a list.
        """
        source = next((s for s in sources if name in s), None)
        if source is None:
            if required:
                raise WrongParameterException(
                    f"Missing required parameter: {name}"
                )
            return default

        def convert(value):
            if value is None or data_type is None:
                return value
            try:
                return data_type(value)
            except (TypeError, ValueError):
                raise WrongParameterException(
                    f"Wrong value for parameter {name}."
                )

        if action == "append":
            if hasattr(source, "getlist"):
                values = source.getlist(name)
            else:
                values = source[name]
                if not isinstance(values, list):
                    values = [values]
            return [convert(value) for value in values]

        return convert(source.get(name))

    def clear_empty_fields(self, data, ignored_fields=None):
        """
        Remove the fields set to None from the data dict, except the
        ignored fields. Change data in place and return it.
        """
        if ignored_fields is None:
            ignored_fields = []
        for key in list(data.keys()):
            if key not in ignored_fields and data[key] is None:
                del data[key]
        return data

    def get_page(self):
        """
        Returns the page that the user requested, as an integer. If the
        request does not give it, returns -1.
        """
        return self.get_integer_parameter("page", -1)

    def get_limit(self):
        """
        Returns the limit that the user requested, as an integer. If the
        request does not give it, returns 0.
        """
        return self.get_integer_parameter("limit", 0)

    def get_cursor_id(self):
        """
        Returns the id of the last row of the previous request, for the
        listings that use a cursor. If the value is not an id, raises a 400
        error.
        """
        cursor_id = request.args.get("cursor_id")
        if cursor_id is not None and not fields.is_valid_id(cursor_id):
            raise WrongParameterException("cursor_id must be a valid id.")
        return cursor_id

    def get_paging(self):
        """
        Returns the paging options of a listing, as the keyword arguments
        its service takes: the page, the limit and the cursor id.
        """
        return {
            "page": self.get_page(),
            "limit": self.get_limit(),
            "cursor_id": self.get_cursor_id(),
        }

    def get_integer_parameter(self, field_name, default=0):
        """
        Returns an integer query parameter. If the value is not a valid
        integer, raises a 400 error.
        """
        try:
            return int(request.args.get(field_name, default))
        except ValueError:
            raise WrongParameterException(f"{field_name} must be an integer.")

    def get_sort_by(self):
        """
        Returns the value of the sort_by parameter.
        """
        return self.get_text_parameter("sort_by")

    def get_force(self):
        """
        Returns the force parameter.
        """
        return self.get_bool_parameter("force")

    def get_relations(self):
        """
        Returns the relations parameter.
        """
        return self.get_bool_parameter("relations")

    def get_project_id(self):
        """
        Returns the project ID parameter, or None when it is missing or
        blank. If it is not a valid ID, raises WrongParameterException.
        """
        project_id = (self.get_text_parameter("project_id") or "").strip()
        if not project_id:
            return None
        self.check_id_parameter(project_id)
        return project_id

    def get_episode_id(self):
        """
        Returns the episode ID parameter.
        """
        return self.get_text_parameter("episode_id")

    def get_task_type_id(self):
        """
        Returns the task type ID parameter.
        """
        return self.get_text_parameter("task_type_id")

    def get_no_job(self):
        """
        Returns the no_job parameter.
        """
        return self.get_bool_parameter("no_job")

    def get_text_parameter(self, field_name, default=None):
        """
        Returns the value of the text parameter that `field_name` names.
        """
        options = request.args
        return options.get(field_name, default)

    def get_bool_parameter(self, field_name, default="false"):
        """
        Returns True if the query parameter that `field_name` names is
        "true" (any case), else False.
        """
        options = request.args
        return options.get(field_name, default).lower() == "true"

    def get_date_parameter(self, field_name):
        """
        Returns the value of the date parameter that `field_name` names,
        as parse_date_parameter parses it.
        """
        return self.parse_date_parameter(
            self.get_text_parameter(field_name), field_name
        )

    def parse_date_parameter(self, param, field_name="date"):
        """
        Return the datetime or the date that param holds, or None when
        param is None. Raise WrongParameterException, which names
        field_name, when param is neither a datetime nor a date string.
        """
        date = None
        if param is None:
            return date
        try:
            date = date_helpers.get_datetime_from_string(param)
        except Exception:
            try:
                date = date_helpers.get_date_from_string(param)
            except Exception:
                raise WrongParameterException(
                    f"Wrong date format for {field_name} argument. "
                    "Expected format: 2020-01-05T13:23:10 or 2020-01-05"
                )
        return date

    def check_id_parameter(self, uuid):
        """
        Check if the given UUID is valid. If it is not valid, raise
        WrongParameterException, else return True.
        """
        if not fields.is_valid_id(uuid):
            raise WrongParameterException("Wrong UUID format.")
        return True

    def get_id_parameter(self, field_name, default=None):
        """
        Returns the value of the `<field_name>_id` query parameter. If it
        is set and is not a valid ID, raises WrongParameterException.
        """
        entity_id = self.get_text_parameter(field_name + "_id", default)
        if entity_id is not None and entity_id != "":
            self.check_id_parameter(entity_id)
        return entity_id
