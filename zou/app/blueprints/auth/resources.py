import secrets

from babel.dates import format_datetime
from flask import abort, current_app, jsonify, make_response, redirect, request
from flask.views import MethodView
from flask_jwt_extended import (
    create_access_token,
    get_jwt,
    jwt_required,
    set_access_cookies,
    set_refresh_cookies,
    unset_jwt_cookies,
    unset_refresh_cookies,
)
from saml2 import client_base, entity
from sqlalchemy.exc import IntegrityError, OperationalError, TimeoutError

from zou.app import app, config
from zou.app.blueprints.auth.schemas import (
    AppLoginCodeSchema,
    AppLoginTokenSchema,
    ChangePasswordSchema,
    EmailOtpSchema,
    FidoRegisterSchema,
    FidoUnregisterSchema,
    LoginSchema,
    ResetPasswordCheckSchema,
    ResetPasswordSchema,
    SendPasswordResetSchema,
    TotpSchema,
    TwoFactorAuthSchema,
)
from zou.app.exceptions import (
    EmailOTPAlreadyEnabledException,
    EmailOTPNotEnabledException,
    FIDODeviceNotFoundException,
    FIDONoPreregistrationException,
    FIDONotEnabledException,
    FIDOServerException,
    InactiveUserException,
    IsUserLimitReachedException,
    LdapGroupNotFoundException,
    LdapUnavailableException,
    MissingOTPException,
    NoAuthStrategyConfigured,
    NoTwoFactorAuthenticationEnabled,
    PersonInProtectedAccounts,
    PersonNotFoundException,
    SSOIdentityMismatchException,
    StudioNotFoundException,
    TooManyLoginFailedAttempts,
    TOTPAlreadyEnabledException,
    TOTPNotEnabledException,
    UserCantConnectDueToNoFallback,
    WrongExistingOTPException,
    WrongOTPException,
    WrongPasswordException,
    WrongUserException,
)
from zou.app.mixin import ArgsMixin
from zou.app.models.person import normalize_country
from zou.app.services import (
    auth_service,
    events_service,
    organisation_service,
    persons_service,
    task_types_service,
    templates_service,
)
from zou.app.stores import auth_tokens_store
from zou.app.utils import (
    auth,
    date_helpers,
    emails,
    fields,
    oidc,
    permissions,
    validation,
)
from zou.app.utils.email_i18n import get_email_translation
from zou.app.utils.flask_utils import get_forwarded_ip, is_from_browser
from zou.app.utils.openapi import load_specs, swag_from
from zou.app.utils.saml import get_subject_from_ava, saml_client_for
from zou.app.utils.string import mask_email

SPECS = load_specs(__file__, "openapi.yml")

# In seconds: the time that a person has to log in on the page of the
# provider.
SAML_REQUEST_TTL = 3600
# The provider sends this value back with its answer to a login request.
SAML_RELAY_STATE = "zou-login"

SSO_REFUSED = {
    "error": "This account cannot be signed in to with this identity. "
    "Ask an administrator."
}


def _build_2fa_registration_response(response_data, user_id):
    """
    After a successful 2FA registration, send the JWT cookies again
    without the requires_2fa_setup claim. The user then gets full access.
    """
    additional_claims = {"identity_type": "person"}
    access_token, refresh_token = auth_service.create_auth_tokens(
        user_id, additional_claims
    )
    response_data["access_token"] = access_token
    response_data["refresh_token"] = refresh_token
    response = jsonify(response_data)
    if is_from_browser(request.user_agent):
        set_access_cookies(response, access_token)
        set_refresh_cookies(response, refresh_token)

    current_app.logger.info(
        f"2FA setup completed, JWT refreshed for user {user_id}."
    )
    return response


def _limit_public_requests():
    """
    Answer 429 if the address of the client sent too many requests to the
    public routes that send an email or disclose a 2FA challenge.
    """
    if not auth_service.count_request_of_client("public"):
        abort(429, "Too many requests, retry in a few minutes.")


def _check_existing_two_factor(body):
    """
    If the account already has 2FA, check one of its enabled factors before
    the caller adds a method, as the removal of a method does. Without this
    check, an open session is enough to add a factor of one's own. The
    first method of an account needs no check: there is no factor to
    present yet. The service calls this function after it checks the new
    code, because the check of a factor uses it up.
    """
    person = persons_service.get_current_user(unsafe=True)
    if not auth_service.person_two_factor_authentication_enabled(person):
        return
    try:
        is_factor_right = auth_service.recheck_two_factor_authentication(
            person,
            totp=body.totp,
            email_otp=body.email_otp,
            fido_authentication_response=body.fido_authentication_response,
            recovery_code=body.recovery_code,
        )
    except MissingOTPException:
        is_factor_right = False
    if not is_factor_right:
        raise WrongExistingOTPException


# A different flag from wrong_OTP: the client then knows which of the two
# codes to ask for again.
WRONG_EXISTING_OTP_RESPONSE = (
    {
        "error": True,
        "message": "Verification of a factor already enabled failed.",
        "wrong_existing_OTP": True,
    },
    400,
)


class AuthenticatedResource(MethodView):

    @jwt_required()
    @swag_from(SPECS["AuthenticatedResource_get"])
    def get(self):
        """
        Check authentication status
        """
        person = persons_service.get_current_user(relations=True)
        person["fido_devices"] = (
            persons_service.get_current_user_fido_devices()
        )
        organisation = organisation_service.get_organisation(
            sensitive=permissions.has_admin_permissions()
        )
        return {
            "authenticated": True,
            "user": person,
            "organisation": organisation,
        }


class LogoutResource(MethodView):

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["LogoutResource_get"])
    def get(self):
        """
        Logout user
        """
        payload = get_jwt()
        auth_service.logout(payload["jti"], payload.get("refresh_jti"))

        logout_data = {"logout": True}

        if is_from_browser(request.user_agent):
            response = jsonify(logout_data)
            unset_jwt_cookies(response)
            return response
        else:
            return logout_data


def _build_login_response(user, email):
    """
    Create the tokens, the cookies and the login log of a successful
    authentication. If the 2FA policy applies to the user and the user did
    not configure 2FA, the user gets restricted tokens. The response says
    so.
    """
    # Check whether the 2FA enforcement requires restricted access.
    requires_2fa_setup = False
    if app.config["ENFORCE_2FA"]:
        if not auth_service.is_user_exempt_from_2fa(user, app):
            if not auth_service.person_two_factor_authentication_enabled(user):
                requires_2fa_setup = True

    additional_claims = {"identity_type": "person"}
    if requires_2fa_setup:
        additional_claims["requires_2fa_setup"] = True

    access_token, refresh_token = auth_service.create_auth_tokens(
        user["id"], additional_claims
    )

    ip_address = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)

    organisation = organisation_service.get_organisation(
        sensitive=user["role"] == "admin"
    )

    # check_auth() serializes the person without relations, so add the
    # departments to get the same data as /auth/authenticated.
    user["departments"] = persons_service.get_person(user["id"])["departments"]

    response_data = {
        "user": user,
        "organisation": organisation,
        "login": True,
        "access_token": access_token,
        "refresh_token": refresh_token,
    }
    if requires_2fa_setup:
        response_data["two_factor_authentication_required"] = True

    response = jsonify(response_data)

    if is_from_browser(request.user_agent):
        set_access_cookies(response, access_token)
        set_refresh_cookies(response, refresh_token)
        events_service.create_login_log(user["id"], ip_address, "web")
    else:
        events_service.create_login_log(user["id"], ip_address, "script")
    if requires_2fa_setup:
        current_app.logger.info(
            f"User {mask_email(email)} logged in with restricted"
            " access - 2FA setup required."
        )
    else:
        current_app.logger.info(f"User {mask_email(email)} is logged in.")
    return response


class LoginResource(MethodView):

    @swag_from(SPECS["LoginResource_post"])
    def post(self):
        """
        Login user
        """
        body = validation.validate_request_body(LoginSchema)
        email = body.email
        password = body.password
        try:
            if auth_service.has_client_too_many_failed_logins():
                raise TooManyLoginFailedAttempts
            user = auth_service.check_auth(
                app,
                email,
                password,
                body.totp,
                body.email_otp,
                body.fido_authentication_response,
                body.recovery_code,
            )

            if auth_service.is_default_password(app, password):
                token = persons_service.create_reset_token(
                    user["email"], 3600 * 2
                )
                current_app.logger.info(
                    f"User {mask_email(email)} must change his password."
                )
                return (
                    {
                        "login": False,
                        "default_password": True,
                        "token": token,
                    },
                    400,
                )

            return _build_login_response(user, email)
        except WrongUserException:
            auth_service.count_request_of_client("login")
            current_app.logger.info(
                f"User {mask_email(email)} is not registered."
            )
            return {"login": False, "message": "Wrong email or password."}, 400
        except WrongPasswordException:
            auth_service.count_request_of_client("login")
            current_app.logger.info(
                f"User {mask_email(email)} gave a wrong password."
            )
            return {"login": False, "message": "Wrong email or password."}, 400
        except NoAuthStrategyConfigured:
            current_app.logger.info(
                "Authentication strategy is not properly configured."
            )
            return {"login": False}, 409
        except UserCantConnectDueToNoFallback:
            current_app.logger.info(
                f"User {mask_email(email)} can't login due to no fallback from LDAP."
            )
            return {"login": False}, 400
        except LdapGroupNotFoundException as exception:
            current_app.logger.error(f"LDAP login impossible: {exception}")
            return {"login": False}, 409
        except LdapUnavailableException:
            return (
                {"login": False, "message": "The directory is unavailable."},
                400,
            )
        except IsUserLimitReachedException:
            current_app.logger.info(
                f"User {mask_email(email)} can't be created: user limit reached."
            )
            return {"login": False, "message": "User limit reached."}, 400
        except InactiveUserException:
            current_app.logger.info(f"User {mask_email(email)} is unactive.")
            return (
                {
                    "error": True,
                    "login": False,
                    "unactive": True,
                    "message": "User is unactive, he cannot log in.",
                },
                401,
            )
        except TooManyLoginFailedAttempts:
            # Not counted: a script that repeats one old password must not
            # close the login to the rest of its studio.
            current_app.logger.info(
                f"User {mask_email(email)} can't log in due to too many failed login attempts."
            )
            return (
                {
                    "error": True,
                    "login": False,
                    "too_many_failed_login_attemps": True,
                    "message": "Too many failed login attempts, "
                    "retry in a few minutes.",
                },
                400,
            )
        except MissingOTPException as e:
            current_app.logger.info(
                f"User {mask_email(email)} can't log in due to missing OTP."
            )
            return (
                {
                    "error": True,
                    "login": False,
                    "missing_OTP": True,
                    "message": "A two-factor authentication code is required.",
                    "preferred_two_factor_authentication": e.preferred_two_factor_authentication,
                    "two_factor_authentication_enabled": e.two_factor_authentication_enabled,
                },
                400,
            )
        except WrongOTPException:
            auth_service.count_request_of_client("login")
            current_app.logger.info(
                f"User {mask_email(email)} can't log in due to wrong OTP."
            )
            return (
                {
                    "error": True,
                    "login": False,
                    "wrong_OTP": True,
                    "message": "Wrong two-factor authentication code.",
                },
                400,
            )
        # TimeoutError: every connection of the pool stayed busy.
        except (OperationalError, TimeoutError) as exception:
            current_app.logger.error(exception, exc_info=1)
            return (
                {
                    "error": True,
                    "login": False,
                    "message": "Database doesn't seem reachable.",
                },
                500,
            )
        except Exception as exception:
            current_app.logger.error(exception, exc_info=1)
            return {
                "error": True,
                "login": False,
                "message": "A server error occurred. Please contact your administrator.",
            }, 500


class RefreshTokenResource(MethodView):
    @jwt_required(refresh=True)
    @permissions.require_person
    @swag_from(SPECS["RefreshTokenResource_get"])
    def get(self):
        """
        Refresh access token
        """
        user = persons_service.get_current_user()
        additional_claims = {"identity_type": "person"}

        # The refresh token carries the claims of the login. If an SSO
        # session can skip 2FA, it must not become restricted after a
        # refresh, and the new access token keeps the claim.
        if get_jwt().get("skip_2fa_setup"):
            additional_claims["skip_2fa_setup"] = True
        elif app.config["ENFORCE_2FA"]:
            user_unsafe = persons_service.get_current_user(unsafe=True)
            if not auth_service.is_user_exempt_from_2fa(user_unsafe, app):
                if not auth_service.person_two_factor_authentication_enabled(
                    user_unsafe
                ):
                    additional_claims["requires_2fa_setup"] = True

        # Keep the refresh token jti in the new access token so a later
        # logout still revokes the refresh token.
        additional_claims["refresh_jti"] = get_jwt()["jti"]

        access_token = create_access_token(
            identity=user["id"],
            additional_claims=additional_claims,
        )
        if is_from_browser(request.user_agent):
            response = jsonify({"refresh": True})
            set_access_cookies(response, access_token)
            unset_refresh_cookies(response)
            return response
        else:
            return {"access_token": access_token}


class AppLoginCodeResource(MethodView):

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["AppLoginCodeResource_post"])
    def post(self):
        """
        Mint a browser login code
        """
        body = validation.validate_request_body(AppLoginCodeSchema)
        code = auth_service.create_app_login_code(
            persons_service.get_current_user()["id"],
            body.code_challenge,
            bool(get_jwt().get("skip_2fa_setup")),
        )
        return {"code": code}, 201


class AppLoginTokenResource(MethodView):

    @swag_from(SPECS["AppLoginTokenResource_post"])
    def post(self):
        """
        Trade a browser login code for tokens
        """
        body = validation.validate_request_body(AppLoginTokenSchema)
        result = auth_service.exchange_app_login_code(
            body.code, body.code_verifier
        )
        if result is None:
            return {
                "login": False,
                "message": "Wrong or expired code.",
            }, 400

        user, access_token, refresh_token = result
        ip_address = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)
        events_service.create_login_log(user["id"], ip_address, "script")
        current_app.logger.info(
            f"User {mask_email(user['email'])} is logged in through the browser."
        )
        return {
            "user": user,
            "organisation": organisation_service.get_organisation(
                sensitive=user["role"] == "admin"
            ),
            "login": True,
            "access_token": access_token,
            "refresh_token": refresh_token,
        }


class ChangePasswordResource(MethodView):

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["ChangePasswordResource_post"])
    def post(self):
        """
        Change user password
        """
        body = validation.validate_request_body(ChangePasswordSchema)

        try:
            user = persons_service.get_current_user()
            auth_service.check_auth(
                app, user["email"], body.old_password, no_otp=True
            )
            auth.validate_password(body.password, body.password_2)
            password = auth.encrypt_password(body.password)
            token = get_jwt()
            persons_service.update_password(
                user["email"],
                password,
                kept_jtis=[token["jti"], token.get("refresh_jti")],
            )
            current_app.logger.info(
                f"User {mask_email(user['email'])} has changed his password"
            )
            organisation = organisation_service.get_organisation()
            locale = user.get("locale") or getattr(
                config, "DEFAULT_LOCALE", "en_US"
            )
            if hasattr(locale, "language"):
                locale = str(locale)
            time_string = format_datetime(
                date_helpers.get_utc_now_datetime(),
                tzinfo=user["timezone"],
                locale=locale,
            )
            person_IP = get_forwarded_ip() or ""
            subject = get_email_translation(
                locale,
                "auth_password_changed_subject",
                organisation_name=organisation["name"],
            )
            title = get_email_translation(
                locale, "auth_password_changed_title"
            )
            html = get_email_translation(
                locale,
                "auth_password_changed_body",
                first_name=user["first_name"],
                time_string=time_string,
                person_IP=person_IP,
            )
            email_html_body = templates_service.generate_html_body(
                title, html, locale=locale
            )
            emails.send_email(
                subject, email_html_body, user["email"], locale=locale
            )
            return {"success": True}

        except auth.PasswordsNoMatchException:
            return (
                {
                    "error": True,
                    "message": "Confirmation password doesn't match.",
                },
                400,
            )
        except auth.PasswordTooShortException:
            return {"error": True, "message": "Password is too short."}, 400
        except InactiveUserException:
            return {"error": True, "message": "User is unactive."}, 400
        except (WrongUserException, WrongPasswordException):
            return {"error": True, "message": "Old password is wrong."}, 400
        except LdapGroupNotFoundException as exception:
            current_app.logger.error(f"LDAP login impossible: {exception}")
            return (
                {"error": True, "message": "The directory is unavailable."},
                400,
            )
        except LdapUnavailableException:
            return (
                {"error": True, "message": "The directory is unavailable."},
                400,
            )
        except TooManyLoginFailedAttempts:
            # check_auth applies the login lockout here too. The caller
            # holds a token for the account, so the true answer discloses
            # nothing to him.
            return (
                {
                    "error": True,
                    "message": "Too many failed login attempts.",
                    "too_many_failed_login_attemps": True,
                },
                400,
            )


class ResetPasswordResource(MethodView):

    @swag_from(SPECS["ResetPasswordResource_put"])
    def put(self):
        """
        Reset password with token
        """
        body = validation.validate_request_body(ResetPasswordSchema)
        wrong_token = (
            {"error": True, "message": "Wrong or expired token."},
            400,
        )

        try:
            if not persons_service.is_reset_token_valid(
                body.email, body.token
            ):
                return wrong_token
            auth.validate_password(body.password, body.password2)
            if not persons_service.use_reset_token(body.email, body.token):
                return wrong_token
            password = auth.encrypt_password(body.password)
            persons_service.update_password(body.email, password)
            current_app.logger.info(
                f"User {mask_email(body.email)} has reset his password"
            )
            return {"success": True}

        except auth.PasswordsNoMatchException:
            return (
                {
                    "error": True,
                    "message": "Confirmation password doesn't match.",
                },
                400,
            )
        except auth.PasswordTooShortException:
            return {"error": True, "message": "Password is too short."}, 400
        except InactiveUserException:
            return {"error": True, "message": "User is inactive."}, 400

    @swag_from(SPECS["ResetPasswordResource_post"])
    def post(self):
        """
        Request password reset
        """
        body = validation.validate_request_body(SendPasswordResetSchema)
        _limit_public_requests()

        # Always give the same answer, whether or not the account exists or
        # is active. Then nobody can use this public endpoint to enumerate
        # the registered users.
        generic_response = {"success": "Reset token sent"}
        try:
            user = persons_service.get_person_by_email(body.email)
        except PersonNotFoundException:
            return generic_response
        if not user["active"]:
            return generic_response

        token = persons_service.create_reset_token(user["email"], 3600 * 2)
        reset_url = persons_service.build_password_reset_url(
            user["email"], token
        )
        locale = user.get("locale") or getattr(
            config, "DEFAULT_LOCALE", "en_US"
        )
        if hasattr(locale, "language"):
            locale = str(locale)
        time_string = format_datetime(
            date_helpers.get_utc_now_datetime(),
            tzinfo=user["timezone"],
            locale=locale,
        )
        person_IP = get_forwarded_ip() or ""
        organisation = organisation_service.get_organisation()
        subject = get_email_translation(
            locale,
            "auth_password_recovery_subject",
            organisation_name=organisation["name"],
        )
        title = get_email_translation(locale, "auth_password_recovery_title")
        html = get_email_translation(
            locale,
            "auth_password_recovery_body",
            first_name=user["first_name"],
            reset_url=reset_url,
            time_string=time_string,
            person_IP=person_IP,
        )
        email_html_body = templates_service.generate_html_body(
            title, html, locale=locale
        )
        emails.send_email_in_background(
            subject, email_html_body, user["email"], locale=locale
        )
        return {"success": "Reset token sent"}


class ResetPasswordCheckResource(MethodView):

    @swag_from(SPECS["ResetPasswordCheckResource_post"])
    def post(self):
        """
        Check a password reset token
        """
        body = validation.validate_request_body(ResetPasswordCheckSchema)
        return {
            "valid": persons_service.is_reset_token_valid(
                body.email, body.token
            )
        }


class OTPMethodResource(MethodView):
    """
    Base of the resources that enable and disable a 2FA method by code
    (TOTP, OTP by email). A subclass sets the name of the method in the
    messages, its flag on the person and its exceptions, and calls the auth
    service in enable_method and disable_method.
    """

    label = None
    enabled_flag = None
    already_enabled_exception = None
    not_enabled_exception = None

    def enable_method(self, person_id, otp, check_existing_factor):
        raise NotImplementedError

    def disable_method(self, person_id):
        raise NotImplementedError

    def enable(self, body, otp):
        try:
            current_user = persons_service.get_current_user()
            otp_recovery_codes = self.enable_method(
                current_user["id"],
                otp,
                lambda: _check_existing_two_factor(body),
            )
            return _build_2fa_registration_response(
                {"otp_recovery_codes": otp_recovery_codes},
                current_user["id"],
            )
        except self.already_enabled_exception:
            return (
                {"error": True, "message": f"{self.label} already enabled."},
                400,
            )
        except WrongExistingOTPException:
            return WRONG_EXISTING_OTP_RESPONSE
        except WrongOTPException:
            return (
                {
                    "error": True,
                    "message": f"{self.label} verification failed.",
                    "wrong_OTP": True,
                },
                400,
            )

    def disable(self):
        body = validation.validate_request_body(TwoFactorAuthSchema)

        try:
            person = persons_service.get_current_user(unsafe=True)
            # Check this before the 2FA code: the check of the 2FA code
            # uses up a recovery code or an email code.
            if not person[self.enabled_flag]:
                raise self.not_enabled_exception
            if not auth_service.recheck_two_factor_authentication(
                person,
                totp=body.totp,
                email_otp=body.email_otp,
                fido_authentication_response=body.fido_authentication_response,
                recovery_code=body.recovery_code,
            ):
                raise WrongOTPException
            self.disable_method(person["id"])
            return {"success": True}
        except self.not_enabled_exception:
            return (
                {"error": True, "message": f"{self.label} not enabled."},
                400,
            )
        except (WrongOTPException, MissingOTPException):
            return (
                {
                    "error": True,
                    "message": "OTP verification failed.",
                    "wrong_OTP": True,
                },
                400,
            )


class TOTPResource(OTPMethodResource):
    label = "TOTP"
    enabled_flag = "totp_enabled"
    already_enabled_exception = TOTPAlreadyEnabledException
    not_enabled_exception = TOTPNotEnabledException

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["TOTPResource_put"])
    def put(self):
        """
        Pre-enable TOTP
        """
        try:
            totp_provisionning_uri, totp_secret = auth_service.pre_enable_totp(
                persons_service.get_current_user()["id"]
            )
            return {
                "totp_provisionning_uri": totp_provisionning_uri,
                "otp_secret": totp_secret,
            }
        except TOTPAlreadyEnabledException:
            return (
                {"error": True, "message": "TOTP already enabled."},
                400,
            )

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["TOTPResource_post"])
    def post(self):
        """
        Enable TOTP
        """
        body = validation.validate_request_body(TotpSchema)
        return self.enable(body, body.totp)

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["TOTPResource_delete"])
    def delete(self):
        """
        Disable TOTP
        """
        return self.disable()

    def enable_method(self, person_id, otp, check_existing_factor):
        return auth_service.enable_totp(
            person_id, otp, check_existing_factor=check_existing_factor
        )

    def disable_method(self, person_id):
        auth_service.disable_totp(person_id)


class EmailOTPResource(OTPMethodResource, ArgsMixin):
    label = "OTP by email"
    enabled_flag = "email_otp_enabled"
    already_enabled_exception = EmailOTPAlreadyEnabledException
    not_enabled_exception = EmailOTPNotEnabledException

    @swag_from(SPECS["EmailOTPResource_get"])
    def get(self):
        """
        Send email OTP
        """
        args = self.get_args(
            [
                ("email", None, True),
            ],
            location="values",
        )
        _limit_public_requests()

        # Answer with the same status and the same body, whether or not the
        # account exists, is active and has OTP by email enabled. Then
        # nobody can use this public endpoint to enumerate the registered
        # users.
        generic_response = {"success": True}
        try:
            person = persons_service.get_person_by_email_desktop_login(
                args["email"]
            )
        except PersonNotFoundException:
            return generic_response
        if not person["active"] or not person["email_otp_enabled"]:
            return generic_response

        auth_service.send_login_email_otp(person)
        return generic_response

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["EmailOTPResource_put"])
    def put(self):
        """
        Pre-enable email OTP
        """
        try:
            auth_service.pre_enable_email_otp(
                persons_service.get_current_user()["id"]
            )
            return {"success": True}
        except EmailOTPAlreadyEnabledException:
            return (
                {"error": True, "message": "OTP by email already enabled."},
                400,
            )

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["EmailOTPResource_post"])
    def post(self):
        """
        Enable email OTP
        """
        body = validation.validate_request_body(EmailOtpSchema)
        return self.enable(body, body.email_otp)

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["EmailOTPResource_delete"])
    def delete(self):
        """
        Disable email OTP
        """
        return self.disable()

    def enable_method(self, person_id, otp, check_existing_factor):
        return auth_service.enable_email_otp(
            person_id, otp, check_existing_factor=check_existing_factor
        )

    def disable_method(self, person_id):
        auth_service.disable_email_otp(person_id)


class FIDOResource(MethodView, ArgsMixin):
    """
    Resource that lets a user register or unregister a FIDO device, or get
    a challenge for a FIDO device.
    """

    @swag_from(SPECS["FIDOResource_get"])
    def get(self):
        """
        Get FIDO challenge
        """
        args = self.get_args(
            [
                ("email", None, True),
            ],
            location="values",
        )
        _limit_public_requests()

        # An unknown address, a deactivated account and an account without
        # FIDO all get the same answer. Thus this public endpoint does not
        # show the difference between a registered address and an unknown
        # one. A challenge still discloses that the account has FIDO
        # enabled. To hide that too, the endpoint must give a decoy
        # challenge that no authenticator can honour.
        try:
            person = persons_service.get_person_by_email_desktop_login(
                args["email"]
            )
        except PersonNotFoundException:
            person = None

        if (
            person is None
            or not person["active"]
            or not person["fido_enabled"]
        ):
            return {"error": True, "message": "FIDO not enabled."}, 400

        return auth_service.get_challenge_fido(person["id"])

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["FIDOResource_put"])
    def put(self):
        """
        Pre-register FIDO device
        """
        return auth_service.pre_register_fido(
            persons_service.get_current_user()["id"]
        )

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["FIDOResource_post"])
    def post(self):
        """
        Register FIDO device
        """
        try:
            body = validation.validate_request_body(FidoRegisterSchema)

            current_user = persons_service.get_current_user()
            otp_recovery_codes = auth_service.register_fido(
                current_user["id"],
                body.registration_response,
                body.device_name,
                check_existing_factor=lambda: _check_existing_two_factor(body),
            )
            return _build_2fa_registration_response(
                {"otp_recovery_codes": otp_recovery_codes},
                current_user["id"],
            )
        except WrongExistingOTPException:
            return WRONG_EXISTING_OTP_RESPONSE
        except FIDONoPreregistrationException:
            return (
                {"error": True, "message": "No preregistration before."},
                400,
            )
        except FIDOServerException:
            return (
                {
                    "error": True,
                    "message": "FIDO server exception your registration response is probly wrong.",
                },
                400,
            )

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["FIDOResource_delete"])
    def delete(self):
        """
        Unregister FIDO device
        """
        body = validation.validate_request_body(FidoUnregisterSchema)

        try:
            person = persons_service.get_current_user(unsafe=True)
            if not person["fido_enabled"]:
                raise FIDONotEnabledException
            # Check this before the 2FA code: the check of the 2FA code
            # uses up a recovery code or an email code, for nothing if the
            # key is already removed.
            if body.device_name not in person["fido_devices"]:
                raise FIDODeviceNotFoundException
            if not auth_service.recheck_two_factor_authentication(
                person,
                totp=body.totp,
                email_otp=body.email_otp,
                fido_authentication_response=body.fido_authentication_response,
                recovery_code=body.recovery_code,
            ):
                raise WrongOTPException
            auth_service.unregister_fido(person["id"], body.device_name)
            return {"success": True}
        except (WrongOTPException, MissingOTPException):
            return (
                {
                    "error": True,
                    "message": "OTP verification failed.",
                    "wrong_OTP": True,
                },
                400,
            )
        except FIDONotEnabledException:
            return (
                {"error": True, "message": "FIDO not enabled."},
                400,
            )
        except FIDODeviceNotFoundException:
            return (
                {"error": True, "message": "FIDO device not found."},
                400,
            )


class RecoveryCodesResource(MethodView):

    @jwt_required()
    @permissions.require_person
    @swag_from(SPECS["RecoveryCodesResource_put"])
    def put(self):
        """
        Generate recovery codes
        """
        body = validation.validate_request_body(TwoFactorAuthSchema)

        try:
            person = persons_service.get_current_user(unsafe=True)
            if not auth_service.person_two_factor_authentication_enabled(
                person
            ):
                raise NoTwoFactorAuthenticationEnabled
            if not auth_service.recheck_two_factor_authentication(
                person,
                totp=body.totp,
                email_otp=body.email_otp,
                fido_authentication_response=body.fido_authentication_response,
                recovery_code=body.recovery_code,
            ):
                raise WrongOTPException
            otp_recovery_codes = auth_service.generate_new_recovery_codes(
                person["id"]
            )
            return {"otp_recovery_codes": otp_recovery_codes}
        except (WrongOTPException, MissingOTPException):
            return (
                {
                    "error": True,
                    "message": "OTP verification failed.",
                    "wrong_OTP": True,
                },
                400,
            )
        except NoTwoFactorAuthenticationEnabled:
            return (
                {
                    "error": True,
                    "message": "No two factor authentication enabled.",
                },
                400,
            )


def get_or_create_sso_person(email, create_info):
    """
    Return the person with the given email. If there is none, create it with a
    random password. If the user limit is reached, raise
    IsUserLimitReachedException, as the LDAP login does.
    """
    try:
        return persons_service.get_person_by_email(email)
    except PersonNotFoundException:
        if persons_service.is_user_limit_reached():
            raise IsUserLimitReachedException()
        random_password = auth.encrypt_password(secrets.token_urlsafe(48))
        try:
            return persons_service.create_person(
                email, random_password, **create_info
            )
        except IntegrityError:
            # Another sign-in of the same person created it meanwhile.
            return persons_service.get_person_by_email(email)


def link_sso_person(protocol, issuer, subject, email, create_info):
    """
    On the first login of an identity, bind the identity to the person with
    its email. If no person has this email, create one. This function never
    binds a protected account: an administrator binds it explicitly.
    """
    user = get_or_create_sso_person(email, create_info)
    if user["email"] in config.PROTECTED_ACCOUNTS:
        raise PersonInProtectedAccounts()
    persons_service.link_sso_identity(user["id"], protocol, issuer, subject)
    return user


def is_saml_person_info_new(person, person_info):
    """
    Tell whether the attributes of an assertion differ from the data of the
    given person. The departments are a list of IDs, in any order.
    """
    return any(
        (
            sorted(person.get(key) or []) != sorted(value or [])
            if key == "departments"
            else person.get(key) != value
        )
        for key, value in person_info.items()
    )


def get_saml_client():
    """
    Return the SAML client of the app. Build it first if the IdP did not
    answer when the app started.
    """
    if "saml_client" not in current_app.extensions:
        current_app.extensions["saml_client"] = saml_client_for(
            config.SAML_METADATA_URL
        )
    return current_app.extensions["saml_client"]


def _open_sso_session(user, skip_2fa):
    """
    Redirect the user who signed in with SAML or OIDC to Kitsu, with the
    session cookies. Apply the 2FA enforcement, except if skip_2fa is set:
    the configuration lets the SSO sessions skip it (for example, if the
    identity provider already enforces MFA).
    """
    response = make_response(
        redirect(f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}")
    )

    additional_claims = {"identity_type": "person"}
    if (
        config.ENFORCE_2FA
        and not skip_2fa
        and not auth_service.is_user_exempt_from_2fa(user, app)
        and not auth_service.person_two_factor_authentication_enabled(user)
    ):
        additional_claims["requires_2fa_setup"] = True
    if skip_2fa:
        additional_claims["skip_2fa_setup"] = True

    access_token, refresh_token = auth_service.create_auth_tokens(
        user["id"], additional_claims
    )

    ip_address = request.environ.get("HTTP_X_REAL_IP", request.remote_addr)

    set_access_cookies(response, access_token)
    set_refresh_cookies(response, refresh_token)
    events_service.create_login_log(user["id"], ip_address, "web")

    return response


def get_saml_request_ids(assertion):
    """
    Return the IDs of the login requests that the assertion answers. Read them
    from the assertion, because the provider signs it. The ID on the response
    around it can have no signature.
    """
    return {
        confirmation.subject_confirmation_data.in_response_to
        for confirmation in assertion.subject.subject_confirmation
        if confirmation.subject_confirmation_data is not None
        and confirmation.subject_confirmation_data.in_response_to
    }


def check_saml_request(request_ids):
    """
    If the request IDs are not the ID of one login request that this instance
    sent to this browser, raise ValueError. Each request accepts one answer.
    """
    if len(request_ids) != 1:
        raise ValueError("This assertion answers no known login request.")
    key = f"saml-request-{request_ids.pop()}"
    # Without this check, an attacker can start a login and make a victim
    # post the answer: the victim gets the session of the attacker.
    if config.DOMAIN_PROTOCOL == "https" and key not in request.cookies:
        raise ValueError("Another browser started this login.")
    if not auth_tokens_store.delete(key):
        raise ValueError("This assertion answers no known login request.")


class SAMLSSOResource(MethodView):
    @swag_from(SPECS["SAMLSSOResource_post"])
    def post(self):
        """
        SAML SSO login
        """
        if not config.SAML_ENABLED:
            return {"error": "SAML is not enabled."}, 400
        saml_client = get_saml_client()
        saml_response = request.form["SAMLResponse"]
        try:
            authn_response = saml_client.parse_authn_request_response(
                saml_response, entity.BINDING_HTTP_POST
            )
            authn_response.get_identity()
            email = authn_response.get_subject().text
            request_ids = get_saml_request_ids(authn_response.assertion)
            if (
                not request_ids
                and request.form.get("RelayState") != SAML_RELAY_STATE
            ):
                # The login starts from the portal of the provider (a tile of
                # Okta or Azure). An attacker can post such an assertion from
                # the browser of a victim, thus do not use it: start a login
                # from here. The provider knows the person and answers at
                # once. The relay state prevents a loop with a provider that
                # never gives the request ID.
                return redirect(
                    f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}"
                    "/api/auth/saml/login"
                )
            check_saml_request(request_ids)
            # A provider signs an assertion for one login: refuse a copy of
            # it. It expires long before one day.
            if not auth_tokens_store.add_once(
                f"saml-assertion-{authn_response.assertion.id}",
                "true",
                ttl=24 * 3600,
            ):
                raise ValueError("This assertion was already used.")
        except Exception:
            # Expired or badly signed assertion, refusal of the provider...
            # pysaml2 has no common class for them, and returns None for a
            # response that it cannot read.
            current_app.logger.warning(
                "SAML sign-in refused: the response is not valid.",
                exc_info=True,
            )
            return SSO_REFUSED, 400
        person_info = {
            k: (
                " ".join(v)
                if isinstance(v, list)
                and k
                in ["first_name", "last_name", "country", "phone", "studio_id"]
                else v
            )
            for k, v in authn_response.ava.items()
            if k
            in [
                "first_name",
                "last_name",
                "phone",
                "departments",
                "studio_id",
                "country",
            ]
        }
        # Change the country to its stored canonical form. Then an unchanged
        # value does not start an update again at each login. An empty value
        # clears the stored country, because the IdP is the reference. A
        # malformed value is dropped: then a temporary bad assertion does not
        # clear a valid stored code and does not break the SSO sign-in.
        if "country" in person_info:
            is_valid, normalized = normalize_country(person_info["country"])
            if is_valid:
                person_info["country"] = normalized
            else:
                del person_info["country"]
        # The studio follows the country. An empty value clears the studio. A
        # malformed value is dropped without a lookup, and an unknown value is
        # dropped after the lookup fails.
        if "studio_id" in person_info:
            studio_id = person_info["studio_id"]
            if not studio_id:
                person_info["studio_id"] = None
            elif not fields.is_valid_id(studio_id):
                del person_info["studio_id"]
            else:
                try:
                    person_info["studio_id"] = task_types_service.get_studio(
                        studio_id
                    )["id"]
                except StudioNotFoundException:
                    del person_info["studio_id"]
        try:
            user = self.get_person(authn_response, email, person_info)
        except (
            PersonNotFoundException,
            SSOIdentityMismatchException,
            PersonInProtectedAccounts,
        ):
            current_app.logger.warning(
                "SAML sign-in refused: the account is not bound to this "
                "identity.",
                extra={"email": mask_email(email)},
            )
            return SSO_REFUSED, 400
        except IsUserLimitReachedException:
            current_app.logger.warning(
                "SAML sign-in refused: user limit reached.",
                extra={"email": mask_email(email)},
            )
            return SSO_REFUSED, 400
        if not user["active"]:
            current_app.logger.warning(
                "SAML sign-in refused: the account is not active.",
                extra={"person_id": user["id"]},
            )
            return SSO_REFUSED, 400
        if is_saml_person_info_new(
            persons_service.get_person(user["id"]), person_info
        ):
            persons_service.update_person(
                user["id"], person_info, bypass_protected_accounts=True
            )

        return _open_sso_session(user, config.SAML_SKIP_2FA)

    def get_person(self, authn_response, email, person_info):
        """
        Return the person to sign in. If SAML_SUBJECT_ATTRIBUTE is set, it
        is the person bound to the issuer and subject of the assertion. The
        NameID email can change, so it only finds the account on the first
        login. If SAML_SUBJECT_ATTRIBUTE is not set, SAML carries no stable
        ID and the email is the only data available. If the person is
        unknown, create it from the attributes of the assertion, with a
        random password.
        """
        # create_person requires the names, but the assertion can omit them.
        create_info = {"first_name": "", "last_name": "", **person_info}
        if not config.SAML_SUBJECT_ATTRIBUTE:
            return get_or_create_sso_person(email, create_info)
        issuer = authn_response.issuer()
        subject = get_subject_from_ava(authn_response.ava)
        if not issuer or not subject:
            # Refuse an assertion without the attribute, do not match it by
            # email. Otherwise, the removal of the attribute is a way around
            # the binding.
            raise PersonNotFoundException()
        try:
            return persons_service.get_person_by_sso_identity(
                "saml", issuer, subject
            )
        except PersonNotFoundException:
            return link_sso_person("saml", issuer, subject, email, create_info)


class SAMLLoginResource(MethodView):

    @swag_from(SPECS["SAMLLoginResource_get"])
    def get(self):
        """
        SAML SSO login redirect
        """
        if not config.SAML_ENABLED:
            return {"error": "SAML is not enabled."}, 400

        try:
            request_id, info = get_saml_client().prepare_for_authenticate(
                relay_state=SAML_RELAY_STATE
            )
        except client_base.SAMLError:
            # Try again with a new client.
            current_app.extensions["saml_client"] = saml_client_for(
                config.SAML_METADATA_URL
            )
            request_id, info = current_app.extensions[
                "saml_client"
            ].prepare_for_authenticate(relay_state=SAML_RELAY_STATE)

        key = f"saml-request-{request_id}"
        auth_tokens_store.add(key, "true", ttl=SAML_REQUEST_TTL)

        redirect_url = None

        # Select the IdP URL to send the AuthN request to
        for key, value in info["headers"]:
            if key == "Location":
                redirect_url = value

        response = make_response(redirect(redirect_url, code=302))
        if config.DOMAIN_PROTOCOL == "https":
            # The page of the provider posts the answer: the browser sends
            # only a SameSite=None cookie with it, and such a cookie needs
            # HTTPS. One cookie for each request: two tabs can log in.
            response.set_cookie(
                key,
                "true",
                max_age=SAML_REQUEST_TTL,
                secure=True,
                httponly=True,
                samesite="None",
            )
        return response


class OIDCLoginResource(MethodView):
    @swag_from(SPECS["OIDCLoginResource_get"])
    def get(self):
        """
        OIDC SSO login redirect
        """
        if not config.OIDC_ENABLED:
            return {"error": "OIDC is not enabled."}, 400

        redirect_uri = (
            f"{config.DOMAIN_PROTOCOL}://{config.DOMAIN_NAME}"
            "/api/auth/oidc/callback"
        )
        return oidc.get_oidc_client().authorize_redirect(redirect_uri)


class OIDCCallbackResource(MethodView):
    @swag_from(SPECS["OIDCCallbackResource_get"])
    def get(self):
        """
        OIDC SSO callback
        """
        if not config.OIDC_ENABLED:
            return {"error": "OIDC is not enabled."}, 400

        client = oidc.get_oidc_client()
        try:
            token = client.authorize_access_token(
                claims_options=oidc.get_id_token_claims_options(client)
            )
        except Exception:
            current_app.logger.exception("OIDC token exchange failed.")
            return {"error": "OIDC authentication failed."}, 400
        claims = token.get("userinfo") or {}

        issuer = claims.get("iss")
        subject = claims.get("sub")
        if not issuer or not subject:
            return {"error": "OIDC authentication failed."}, 400

        # The administrators of the provider set the email claim and can
        # change it. Thus the email only finds the account on the first
        # login. After that, the issuer and the subject identify the
        # account, because they never change.
        try:
            user = persons_service.get_person_by_sso_identity(
                "oidc", issuer, subject
            )
        except PersonNotFoundException:
            user = None
            email = oidc.get_email_from_claims(claims)
            if not email:
                return {
                    "error": "No email claim returned by the provider."
                }, 400
            if not oidc.is_email_verified(claims):
                return {"error": "Email address is not verified."}, 400

        # Some providers (for example Azure AD/Entra ID) do not put the name
        # claims in the ID token. They only give them on the userinfo
        # endpoint. If the token has no usable name claims, try to get them
        # from this endpoint. A failure here must not block a login that is
        # otherwise valid.
        if not oidc.map_claims(claims):
            try:
                userinfo = client.userinfo(token=token)
                # OIDC Core 5.3.2: do not use a response for another
                # subject.
                if userinfo.get("sub") == subject:
                    claims = {**userinfo, **claims}
            except Exception:
                current_app.logger.exception(
                    "OIDC userinfo fetch failed; proceeding without it."
                )

        person_info = oidc.map_claims(claims)

        if user is None:
            # create_person requires first_name and last_name. Give them a
            # default value in case the provider did not return the related
            # claims.
            create_info = {"first_name": "", "last_name": "", **person_info}
            try:
                user = link_sso_person(
                    "oidc", issuer, subject, email, create_info
                )
            except (SSOIdentityMismatchException, PersonInProtectedAccounts):
                current_app.logger.warning(
                    "OIDC sign-in refused: the account is not bound to "
                    "this identity.",
                    extra={"email": mask_email(email), "issuer": issuer},
                )
                return SSO_REFUSED, 400
            except IsUserLimitReachedException:
                current_app.logger.warning(
                    "OIDC sign-in refused: user limit reached.",
                    extra={"email": mask_email(email), "issuer": issuer},
                )
                return SSO_REFUSED, 400
        if not user["active"]:
            current_app.logger.warning(
                "OIDC sign-in refused: the account is not active.",
                extra={"person_id": user["id"]},
            )
            return SSO_REFUSED, 400
        for k, v in person_info.items():
            if user.get(k) != v:
                persons_service.update_person(
                    user["id"], person_info, bypass_protected_accounts=True
                )
                break

        return _open_sso_session(user, config.OIDC_SKIP_2FA)
