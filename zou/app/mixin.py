from flask import request

from zou.app.exceptions import WrongParameterException
from zou.app.utils import date_helpers, fields


class ArgsMixin(object):
    """
    Helpers to retrieve parameters from GET or POST queries.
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
        Resolve a single argument against the request sources: first source
        holding the name wins, values are cast with data_type, and
        action="append" collects every occurrence as a list.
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
        Returns page requested by the user as an integer, -1 when it is
        not given.
        """
        return self.get_integer_parameter("page", -1)

    def get_limit(self):
        """
        Returns limit requested by the user as an integer, 0 when it is
        not given.
        """
        return self.get_integer_parameter("limit", 0)

    def get_cursor_id(self):
        """
        Returns the id of the last row of the previous request, for the
        listings walked by cursor, raising a 400 error when it is not an id.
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
        Returns an integer query parameter, raising a 400 error when the
        value is not a valid integer.
        """
        try:
            return int(request.args.get(field_name, default))
        except ValueError:
            raise WrongParameterException(f"{field_name} must be an integer.")

    def get_sort_by(self):
        """
        Returns sort by option value
        """
        return self.get_text_parameter("sort_by")

    def get_force(self):
        """
        Returns force parameter.
        """
        return self.get_bool_parameter("force")

    def get_relations(self):
        """
        Returns relations parameter.
        """
        return self.get_bool_parameter("relations")

    def get_project_id(self):
        """
        Returns the project ID parameter, or None when it is missing or
        blank. Raise WrongParameterException when it is not a valid ID.
        """
        project_id = (self.get_text_parameter("project_id") or "").strip()
        if not project_id:
            return None
        self.check_id_parameter(project_id)
        return project_id

    def get_episode_id(self):
        """
        Returns episode ID parameter.
        """
        return self.get_text_parameter("episode_id")

    def get_task_type_id(self):
        """
        Returns Task type ID parameter.
        """
        return self.get_text_parameter("task_type_id")

    def get_no_job(self):
        """
        Returns no_job parameter.
        """
        return self.get_bool_parameter("no_job")

    def get_text_parameter(self, field_name, default=None):
        """
        Returns text parameter value matching `field_name`.
        """
        options = request.args
        return options.get(field_name, default)

    def get_bool_parameter(self, field_name, default="false"):
        """
        Returns True when the query parameter matching `field_name` is
        "true" (any case), False for any other value.
        """
        options = request.args
        return options.get(field_name, default).lower() == "true"

    def get_date_parameter(self, field_name):
        """
        Returns date parameter value matching `field_name`, parsed by
        parse_date_parameter.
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
        Check if the given UUID is valid. Raise WrongParameterException
        when it is not, else return True.
        """
        if not fields.is_valid_id(uuid):
            raise WrongParameterException("Wrong UUID format.")
        return True

    def get_id_parameter(self, field_name, default=None):
        """
        Returns the value of the `<field_name>_id` query parameter. Raise
        WrongParameterException when it is set and is not a valid ID.
        """
        entity_id = self.get_text_parameter(field_name + "_id", default)
        if entity_id is not None and entity_id != "":
            self.check_id_parameter(entity_id)
        return entity_id
