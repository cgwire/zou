import datetime

import sqlalchemy.orm as orm
from flask_jwt_extended import jwt_required
from sqlalchemy.inspection import inspect

from zou.app.models.person import (
    CONTRACT_TYPES,
    DISPLAY_DATE_FORMATS,
    ROLE_TYPES,
    SENSITIVE_FIELDS,
    TWO_FACTOR_AUTHENTICATION_TYPES,
    TWO_FACTOR_FIELDS,
    Person,
    normalize_country,
    normalize_locale,
)
from zou.app.utils.openapi import load_specs, swag_from

SPECS = load_specs(__file__, "openapi/person.yml")

# The columns of Person.present_minimal, plus is_guest and email.
# Person.present_minimal is the list payload for all users who are not admins
# or clients. Email is not in that payload. But all studio pipelines use the
# email search (gazu.person.get_person_by_email). A filter on an address that
# the caller already has does not let the caller read all the values, as a
# filter on another hidden column does. An equality filter tells nothing about
# a value that the caller does not guess first.
MINIMAL_PERSON_FILTER_FIELDS = [
    "id",
    "first_name",
    "last_name",
    "full_name",
    "has_avatar",
    "active",
    "departments",
    "studio_id",
    "role",
    "desktop_login",
    "email",
    "is_bot",
    "updated_at",
    "is_guest",
]
# The columns of Person.present_client, plus is_guest, which Kitsu sends for
# all roles. Another column would tell the department or the studio of each
# member of the team.
CLIENT_PERSON_FILTER_FIELDS = [
    "id",
    "first_name",
    "last_name",
    "full_name",
    "has_avatar",
    "active",
    "role",
    "is_bot",
    "is_guest",
]
from zou.app import app, config
from zou.app.blueprints.auth.schemas import CurrentCredentialsSchema
from zou.app.blueprints.crud.base import BaseModelResource, BaseModelsResource
from zou.app.exceptions import (
    MissingOTPException,
    PersonInProtectedAccounts,
    TooManyLoginFailedAttempts,
    WrongOTPException,
    WrongParameterException,
    WrongPasswordException,
    WrongUserException,
)
from zou.app.mixin import ArgsMixin
from zou.app.services import (
    auth_service,
    cascade_deletion_service,
    index_service,
    organisation_service,
    persons_service,
    user_service,
)
from zou.app.utils import auth, date_helpers, permissions, validation
from zou.app.utils.fields import serialize_value

# Only preview_accounts_service sets these fields. Through CRUD, they would
# change a regular account into an account with no seat that admins cannot
# edit.
PREVIEW_FIELDS = [
    "preview_project_id",
    "preview_opened_at",
    "preview_open_until",
]

# The fields that find the account at login or at a password reset.
IDENTITY_FIELDS = [
    "email",
    "desktop_login",
    "ldap_uid",
    "oidc_issuer",
    "oidc_subject",
    "saml_issuer",
    "saml_subject",
]


def check_country(data):
    """
    Reject an invalid country code with a clear 400. Accept an empty or
    missing value as "no country". The Person model stores the value in
    uppercase.
    """
    is_valid, _ = normalize_country(data.get("country"))
    if not is_valid:
        raise WrongParameterException(
            "Invalid country code, expected an ISO 3166-1 alpha-2 code."
        )


def check_locale(data):
    """
    Reject a locale that Python Babel cannot parse with a clear 400.
    Accept an empty or missing value as "no locale". Without this check, the
    model stores the raw value. Then each later read of the person fails,
    because the model parses the locale again through Babel on load.
    """
    is_valid, _ = normalize_locale(data.get("locale"))
    if not is_valid:
        raise WrongParameterException(
            "Invalid locale, expected a name available in Python Babel "
            "(e.g. en_US, fr_FR)."
        )


def check_display_date_format(data):
    """
    Reject a display date format that is not in the supported list with a
    clear 400. Accept a missing or null value as "use the default".
    """
    value = data.get("display_date_format")
    if value is not None and value not in DISPLAY_DATE_FORMATS:
        raise WrongParameterException(
            "Invalid display_date_format, expected one of: "
            f"{', '.join(DISPLAY_DATE_FORMATS)}."
        )


def check_first_day_of_week(data):
    """
    Reject a first day of the week that is not a weekday number, from 0
    (Sunday) to 6 (Saturday), with a clear 400. Accept a missing or null
    value: then the client picks the day.
    """
    value = data.get("first_day_of_week")
    # Python counts a JSON boolean as an int.
    if value is not None and (type(value) is not int or not 0 <= value <= 6):
        raise WrongParameterException(
            "Invalid first_day_of_week, expected a number from 0 (Sunday) "
            "to 6 (Saturday)."
        )


def check_email(email):
    """
    Return the normalized email. Reject the request with a 400 when the
    address is not valid.
    """
    try:
        return auth.validate_email(email)
    except auth.EmailNotValidException as e:
        raise WrongParameterException(str(e))


def check_current_credentials(email):
    """
    Reject the request with a 400 if its body does not prove again the
    identity of the caller. The body must give the current password, and one
    second factor if the caller has one. A failure counts for the login
    lockout.
    """
    body = validation.validate_request_body(CurrentCredentialsSchema)
    try:
        auth_service.check_auth(
            app,
            email,
            body.current_password,
            body.totp,
            body.email_otp,
            body.fido_authentication_response,
            body.recovery_code,
        )
    except (WrongUserException, WrongPasswordException):
        raise WrongParameterException("Current password is wrong.")
    except TooManyLoginFailedAttempts:
        raise WrongParameterException(
            "Too many failed login attempts.",
            {"too_many_failed_login_attemps": True},
        )
    except (MissingOTPException, WrongOTPException):
        raise WrongParameterException(
            "OTP verification failed.", {"wrong_OTP": True}
        )


class PersonsResource(BaseModelsResource):
    def __init__(self):
        BaseModelsResource.__init__(self, Person)
        self.protected_fields += PREVIEW_FIELDS

    def get_relations_eager_load(self):
        return [Person.departments]

    def add_project_permission_filter(self, query):
        # Apply this before pagination: on paginated calls, all_entries gets a
        # query that is already limited.
        query = query.filter(Person.preview_project_id.is_(None))
        if permissions.has_client_permissions():
            query = query.filter(
                Person.id.in_(user_service.get_client_team_person_ids())
            )
        return query

    @jwt_required()
    @swag_from(SPECS["PersonsResource_get"])
    def get(self):
        """
        Get persons
        """
        return super().get()

    @jwt_required()
    @swag_from(SPECS["PersonsResource_post"])
    def post(self):
        """
        Create person
        """
        return super().post()

    def all_entries(self, query=None, relations=False):
        if query is None:
            query = self.model.query

        if relations:
            for relationship in self.get_relations_eager_load():
                query = query.options(orm.selectinload(relationship))

        if permissions.has_admin_permissions():
            if self.get_bool_parameter("with_pass_hash"):
                # Add only the password hash again (necessary for a Kitsu ->
                # Kitsu migration). Do not show the 2FA secrets (totp/email
                # OTP/recovery codes/FIDO). The full serialize() would show
                # them.
                persons = []
                for person in query.all():
                    person_dict = person.serialize_safe(relations=relations)
                    person_dict["password"] = serialize_value(person.password)
                    persons.append(person_dict)
                return persons
            else:
                return [
                    person.serialize_safe(relations=relations)
                    for person in query.all()
                ]
        elif permissions.has_client_permissions():
            return [person.present_client() for person in query.all()]
        else:
            return [
                person.present_minimal(relations=relations)
                for person in query.all()
            ]

    def get_filterable_column_names(self):
        """
        Return the same columns as all_entries, plus the email search.
        Without this, filters answer questions that the response does not
        answer. ?daily_salary=320 reads the payroll one value at a time. The
        same occurs for phone, contract_type or seniority.
        """
        if permissions.has_admin_permissions():
            return [
                name
                for name in inspect(self.model).all_orm_descriptors.keys()
                if name not in SENSITIVE_FIELDS
            ]
        if permissions.has_client_permissions():
            return CLIENT_PERSON_FILTER_FIELDS
        return MINIMAL_PERSON_FILTER_FIELDS

    def check_read_permissions(self, options=None):
        return True

    def check_create_permissions(self, data):
        permissions.check_admin_permissions()
        if (
            not data.get("is_bot", False)
            and data.get("active", True)
            and persons_service.is_user_limit_reached()
        ):
            raise WrongParameterException(
                "User limit reached.",
                {
                    "limit": organisation_service.get_user_limit(),
                },
            )
        return True

    def check_creation_integrity(self, data):
        if "role" in data and data["role"] not in [
            role for role, _ in ROLE_TYPES
        ]:
            raise WrongParameterException("Invalid role")
        if "contract_type" in data and data["contract_type"] not in [
            contract_type for contract_type, _ in CONTRACT_TYPES
        ]:
            raise WrongParameterException("Invalid contract_type")
        check_country(data)
        check_locale(data)
        check_display_date_format(data)
        check_first_day_of_week(data)
        if "two_factor_authentication" in data and data[
            "two_factor_authentication"
        ] not in [
            two_factor_authentication
            for two_factor_authentication, _ in TWO_FACTOR_AUTHENTICATION_TYPES
        ]:
            raise WrongParameterException("Invalid two_factor_authentication")

        if "expiration_date" in data and data["expiration_date"] is not None:
            try:
                if (
                    date_helpers.get_date_from_string(
                        data["expiration_date"]
                    ).date()
                    < datetime.date.today()
                ):
                    raise WrongParameterException(
                        "Expiration date can't be in the past."
                    )
            except WrongParameterException:
                raise
            except Exception:
                raise WrongParameterException("Expiration date is not valid.")

        if "email" in data:
            data["email"] = check_email(data["email"])

            if not data.get("is_bot", False):
                if persons_service.is_email_used(data["email"]):
                    raise WrongParameterException("Email already in use.")

        return data

    def update_data(self, data):
        data = super().update_data(data)
        if "password" in data and data["password"] is not None:
            data["password"] = auth.encrypt_password(data["password"])
        if "email" in data:
            data["email"] = data["email"].strip()
        return data

    def post_creation(self, instance):
        instance_dict = instance.serialize_safe(relations=True)
        if instance.is_bot:
            instance_dict["access_token"] = (
                persons_service.create_access_token_for_raw_person(instance)
            )
        if instance.active:
            index_service.index_person(instance)
        persons_service.clear_person_cache()
        return instance_dict


class PersonResource(BaseModelResource, ArgsMixin):
    def __init__(self):
        BaseModelResource.__init__(self, Person)
        self.protected_fields += [
            "password",
            "jti",
            *TWO_FACTOR_FIELDS,
            *PREVIEW_FIELDS,
        ]

    def check_read_permissions(self, instance):
        if (
            permissions.has_client_permissions()
            and instance["id"] not in user_service.get_client_team_person_ids()
        ):
            raise permissions.PermissionDenied
        return True

    @jwt_required()
    @swag_from(SPECS["PersonResource_get"])
    def get(self, instance_id):
        """
        Get person
        """
        return super().get(instance_id)

    @jwt_required()
    @swag_from(SPECS["PersonResource_put"])
    def put(self, instance_id):
        """
        Update person
        """
        return super().put(instance_id)

    def serialize_update_response(self, instance):
        return instance.serialize_safe()

    def check_update_permissions(self, instance_dict, data):
        if instance_dict["id"] != persons_service.get_current_user()["id"]:
            permissions.check_admin_permissions()
        return instance_dict

    def update_data(self, data, instance_id):
        data = super().update_data(data, instance_id)
        if not permissions.has_admin_permissions():
            data.pop("expiration_date", None)
            data.pop("role", None)
            data.pop("departments", None)
            data.pop("active", None)
            data.pop("is_bot", None)
            data.pop("archived", None)
            data.pop("login_failed_attemps", None)
            data.pop("last_login_failed", None)
            data.pop("is_generated_from_ldap", None)
            # Not unique: the person who logs in with it could get the account
            # of another person.
            data.pop("desktop_login", None)
            data.pop("ldap_uid", None)
            data.pop("oidc_issuer", None)
            data.pop("oidc_subject", None)
            data.pop("saml_issuer", None)
            data.pop("saml_subject", None)
            data.pop("last_presence", None)
            data.pop("studio_id", None)
            # A guest takes no seat and is not in the list of persons.
            data.pop("is_guest", None)
            data.pop("contract_type", None)
            data.pop("daily_salary", None)
            data.pop("position", None)
            data.pop("seniority", None)

        if "role" in data and data["role"] not in [
            role for role, _ in ROLE_TYPES
        ]:
            raise WrongParameterException("Invalid role")
        if "contract_type" in data and data["contract_type"] not in [
            contract_type for contract_type, _ in CONTRACT_TYPES
        ]:
            raise WrongParameterException("Invalid contract_type")
        check_country(data)
        check_locale(data)
        check_display_date_format(data)
        check_first_day_of_week(data)
        if "two_factor_authentication" in data and data[
            "two_factor_authentication"
        ] not in [
            two_factor_authentication
            for two_factor_authentication, _ in TWO_FACTOR_AUTHENTICATION_TYPES
        ]:
            raise WrongParameterException("Invalid two_factor_authentication")

        if "expiration_date" in data and data["expiration_date"] is not None:
            try:
                new_expiration_date = datetime.datetime.strptime(
                    data["expiration_date"], "%Y-%m-%d"
                ).date()
            except Exception:
                raise WrongParameterException("Expiration date is not valid.")

            # Reject a past date only if the date changes. A request that sends
            # again the date of an expired person (for example, to disable a
            # bot) must work. If not, nobody can edit expired accounts.
            current_expiration_date = persons_service.get_person_raw(
                instance_id
            ).expiration_date
            if (
                new_expiration_date != current_expiration_date
                and new_expiration_date < datetime.date.today()
            ):
                raise WrongParameterException(
                    "Expiration date can't be in the past."
                )

        if "email" in data:
            data["email"] = check_email(data["email"])

            person = persons_service.get_person_raw(instance_id)
            is_bot = data.get("is_bot", person.is_bot)
            if not is_bot:
                if persons_service.is_email_used(
                    data["email"], exclude_id=instance_id
                ):
                    raise WrongParameterException("Email already in use.")

        return data

    def check_delete_permissions(self, instance_dict):
        if instance_dict["id"] == persons_service.get_current_user()["id"]:
            raise permissions.PermissionDenied
        permissions.check_admin_permissions()
        return instance_dict

    def serialize_instance(self, instance, relations=True):
        if permissions.has_manager_permissions():
            person = instance.serialize_safe(relations=relations)
            if not permissions.has_admin_permissions():
                person.pop("daily_salary")
            return person
        elif permissions.has_client_permissions():
            return instance.present_client()
        else:
            return instance.present_minimal(relations=relations)

    def pre_update(self, instance_dict, data):
        # Only their own routes manage preview accounts. A change of role or
        # email would make a preview account a regular account.
        if instance_dict.get("preview_project_id") is not None:
            raise permissions.PermissionDenied
        # The password reset link and the OTP by mail go to the address. A
        # change of address gives the account to another person. Thus a session
        # is not enough.
        if (
            "email" in data
            and data["email"] != instance_dict["email"]
            and instance_dict["id"] == persons_service.get_current_user()["id"]
            # Read the role from the token: a bot has no password to give. An
            # admin can change the is_bot flag of the row on their own account.
            and permissions.has_person_permissions()
        ):
            # The credentials use up an email code, a recovery code, or a
            # FIDO challenge: the format and domain of the address are
            # checked before them, a check that reads no account. Whether
            # the address is in use is checked after them only: the person
            # list does not answer it for a client, nor for the address of
            # a preview account, and a session alone must not get it here.
            check_email(data["email"])
            check_current_credentials(instance_dict["email"])
        if (
            not instance_dict.get("active", False)
            and data.get("active", False)
            and not instance_dict.get("is_bot", False)
            and not data.get("is_bot", False)
            # A guest takes no seat, unless this request turns it into a user.
            and not (
                instance_dict.get("is_guest", False)
                and data.get("is_guest", True)
            )
            and persons_service.is_user_limit_reached()
        ):
            raise WrongParameterException("User limit reached.")
        if (
            instance_dict["email"] in config.PROTECTED_ACCOUNTS
            and instance_dict["id"] != persons_service.get_current_user()["id"]
            and instance_dict.get("is_bot", False) == False
        ):
            message = None
            if "active" in data and not data["active"]:
                message = "Can't set this person as inactive it's a protected account."
            elif data.get("role") is not None:
                message = "Can't change the role of this person it's a protected account."
            elif "email" in data and data["email"] != instance_dict["email"]:
                message = "Can't change the email of this person it's a protected account."
            elif (
                "is_bot" in data and data["is_bot"] != instance_dict["is_bot"]
            ):
                message = "Can't change the bot flag of this person it's a protected account."

            if message is not None:
                raise PersonInProtectedAccounts(message)
        self.check_identity_change(instance_dict, data)
        return data

    def check_identity_change(self, instance_dict, data):
        """
        Refuse a change of the email, of a login or of a SSO identity on a
        protected account, or on the account of a different admin who has a
        password. This change gives the account to another person, as a
        change of password does (see
        persons_service.check_password_change_allowed).
        """
        if (
            instance_dict["id"] == persons_service.get_current_user()["id"]
            or instance_dict.get("is_bot", False)
            or not any(
                field in data and data[field] != instance_dict[field]
                for field in IDENTITY_FIELDS
            )
        ):
            return
        if instance_dict["email"] in config.PROTECTED_ACCOUNTS or (
            instance_dict["role"] == "admin"
            and instance_dict["password"] is not None
        ):
            raise PersonInProtectedAccounts(
                "Can't change the email or the logins of this person."
            )

    def post_update(self, instance_dict, data):
        persons_service.clear_person_cache()
        index_service.remove_person_index(instance_dict["id"])
        person = persons_service.get_person_raw(instance_dict["id"])
        if person.active:
            index_service.index_person(person)
        instance_dict["departments"] = [
            str(department.id) for department in self.instance.departments
        ]
        # For bots only. For a person, this was a token that never expires. It
        # came with no password and stayed valid after logout and password
        # changes.
        regenerate_token = self.instance.is_bot and "expiration_date" in data
        if regenerate_token and data["expiration_date"] is not None:
            # A past date gives only an expired token, and get_jti() then
            # rejects it (500/401). Do not make a new token. Thus an expired
            # bot keeps the same token and users can edit it.
            regenerate_token = (
                datetime.datetime.strptime(
                    data["expiration_date"], "%Y-%m-%d"
                ).date()
                >= datetime.date.today()
            )
        if regenerate_token:
            instance_dict["access_token"] = (
                persons_service.create_access_token_for_raw_person(
                    self.instance
                )
            )
        return instance_dict

    def post_delete(self, instance_dict):
        persons_service.clear_person_cache()
        return instance_dict

    @jwt_required()
    @swag_from(SPECS["PersonResource_delete"])
    def delete(self, instance_id):
        """
        Delete person
        """
        force = self.get_force()
        person = self.get_model_or_404(instance_id)
        person_dict = person.serialize()
        self.check_delete_permissions(person_dict)
        self.pre_delete(person_dict)
        cascade_deletion_service.remove_person(instance_id, force=force)
        index_service.remove_person_index(instance_id)
        self.emit_delete_event(person_dict)
        self.post_delete(person_dict)
        return "", 204
