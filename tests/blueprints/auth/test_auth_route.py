import re
import time
from datetime import timedelta
from unittest import mock

import meteorjson as json
import pyotp
import pytest
from ldap3.core.exceptions import (
    LDAPBindError,
    LDAPPasswordIsMandatoryError,
    LDAPSocketReceiveError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.exceptions import (
    IsUserLimitReachedException,
    LdapGroupNotFoundException,
    TooManyLoginFailedAttempts,
)
from zou.app.models.person import Person
from zou.app.services import auth_service, ldap_service, persons_service
from zou.app.stores import auth_tokens_store
from zou.app.utils import auth, date_helpers, fields

pytestmark = pytest.mark.real_bcrypt


class AuthTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()

        self.generate_fixture_person()
        self.person.update(
            {
                "password": auth.encrypt_password("secretpassword"),
                "role": "admin",
            }
        )

        self.person_dict = self.person.serialize()
        self.credentials = {
            "email": self.person_dict["email"],
            "password": "secretpassword",
        }

    def tearDown(self):
        self.log_out()
        super().tearDown()

    def get_auth_headers(self, tokens):
        return {"Authorization": f"Bearer {tokens.get('access_token', None)}"}

    def logout(self, tokens):
        headers = self.get_auth_headers(tokens)
        self.app.get("auth/logout", headers=headers)

    def assertIsAuthenticated(self, tokens):
        headers = self.get_auth_headers(tokens)
        response = self.app.get("auth/authenticated", headers=headers)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode("utf-8"))
        self.assertEqual(data["authenticated"], True)

    def assertIsNotAuthenticated(self, tokens, code=401):
        headers = self.get_auth_headers(tokens)
        response = self.app.get("auth/authenticated", headers=headers)
        self.assertEqual(response.status_code, code)

    def forge_nested_token(self, nested_part):
        import base64

        def encode(data):
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

        depth = 100000
        nested = b"[" * depth + b"]" * depth
        header = b'{"alg":"HS256","typ":"JWT"}'
        payload = b'{"sub":"x"}'
        if nested_part == "header":
            header = nested
        else:
            payload = nested
        return f"{encode(header)}.{encode(payload)}.{encode(b'signature')}"

    def test_deeply_nested_token_is_rejected(self):
        # A RecursionError escaping PyJWT turned into a 500, without any
        # authentication: CVE-2026-102265 on the header,
        # CVE-2026-101918 on the payload, which flask-jwt-extended
        # decodes before checking the signature.
        for nested_part in ("header", "payload"):
            token = self.forge_nested_token(nested_part)
            response = self.app.get(
                "auth/authenticated",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertIn(response.status_code, (401, 422), nested_part)

    def test_login_returns_departments(self):
        self.generate_fixture_department()
        persons_service.add_to_department(
            str(self.department.id), str(self.person.id)
        )

        result = self.post("auth/login", self.credentials, 200)
        user = result["user"]
        self.assertIn("departments", user)
        self.assertIn(str(self.department.id), user["departments"])

        # The login payload must carry the same departments as /auth/authenticated
        headers = self.get_auth_headers(result)
        response = self.app.get("auth/authenticated", headers=headers)
        authenticated_user = json.loads(response.data.decode("utf-8"))["user"]
        self.assertEqual(
            sorted(user["departments"]),
            sorted(authenticated_user["departments"]),
        )
        self.logout(result)

    def test_login_args_not_json(self):
        response = self.app.post(
            f"auth/login?email={self.credentials['email']}&password={self.credentials['password']}"
        )
        self.assertEqual(response.status_code, 200)
        tokens = json.loads(response.data.decode("utf-8"))
        self.assertIsAuthenticated(tokens)
        self.logout(tokens)

    def test_unactive_login(self):
        self.person.update({"active": False})
        self.person.save()
        tokens = self.post("auth/login", self.credentials, 401)
        # Flagged rather than spelled out only in the message, so a client
        # does not have to parse English to tell this case apart.
        self.assertTrue(tokens["unactive"])
        self.assertIsNotAuthenticated(tokens, 422)
        self.logout(tokens)

    def test_unactive_login_is_hidden_from_a_wrong_password(self):
        # Reading the account state before the password answered "user is
        # unactive" to anybody holding an address and no credential at all,
        # which tells a registered address from an unknown one.
        self.person.update({"active": False})
        persons_service.clear_person_cache()

        credentials = {
            "email": self.person_dict["email"],
            "password": "wrongpassword",
        }
        result = self.post("auth/login", credentials, 400)
        unknown = self.post(
            "auth/login",
            {"email": "nobody@example.com", "password": "wrongpassword"},
            400,
        )
        self.assertFalse(result["login"])
        self.assertEqual(result, unknown)

    def test_login_with_desktop_login(self):
        self.credentials = {
            "email": self.person_dict["desktop_login"],
            "password": "secretpassword",
        }
        tokens = self.post("auth/login", self.credentials, 200)

        self.assertIsAuthenticated(tokens)
        self.logout(tokens)

    def test_login_wrong_credentials(self):
        result = self.post("auth/login", {}, 400)
        self.assertIsNotAuthenticated(result, 422)

        credentials = {
            "email": self.person_dict["email"],
            "password": "wrongpassword",
        }
        result = self.post("auth/login", credentials, 400)
        self.assertFalse(result["login"])
        self.assertEqual(result["message"], "Wrong email or password.")
        self.assertIsNotAuthenticated(result, 422)

    def test_login_database_pool_timeout_answers_500(self):
        with mock.patch.object(
            auth_service,
            "check_auth",
            side_effect=PoolTimeoutError("QueuePool limit reached"),
        ):
            result = self.post("auth/login", self.credentials, 500)
        self.assertFalse(result["login"])
        self.assertEqual(result["message"], "Database doesn't seem reachable.")

    def test_login_ldap_group_missing_answers_409(self):
        with mock.patch.object(
            auth_service,
            "check_auth",
            side_effect=LdapGroupNotFoundException("missing"),
        ):
            result = self.post("auth/login", self.credentials, 409)
        self.assertFalse(result["login"])

    def test_login_ldap_service_account_bind_failure_answers_409(self):
        self.addCleanup(
            self.flask_app.config.__setitem__,
            "AUTH_STRATEGY",
            self.flask_app.config["AUTH_STRATEGY"],
        )
        self.addCleanup(
            self.flask_app.config.__setitem__,
            "LDAP_SEARCH_BIND",
            self.flask_app.config["LDAP_SEARCH_BIND"],
        )
        self.flask_app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        self.flask_app.config["LDAP_SEARCH_BIND"] = True
        self.person.update({"is_generated_from_ldap": True})
        with mock.patch.object(
            ldap_service,
            "open_service_connection",
            side_effect=LDAPBindError("bad service account"),
        ):
            result = self.post("auth/login", self.credentials, 409)
        self.assertFalse(result["login"])
        self.assertTrue(Person.get(self.person_dict["id"]).active)

    def test_ldap_timeout_answers_400(self):
        """
        On each route that checks a password: the login, the password
        change and the change of one's own email.
        """
        user = self.get("auth/authenticated")["user"]
        self.addCleanup(
            self.flask_app.config.__setitem__,
            "AUTH_STRATEGY",
            self.flask_app.config["AUTH_STRATEGY"],
        )
        self.flask_app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        for person_id in [user["id"], self.person_dict["id"]]:
            Person.get(person_id).update({"is_generated_from_ldap": True})
        persons_service.clear_person_cache()
        password = self.credentials["password"]
        with mock.patch.object(
            ldap_service,
            "connect",
            side_effect=LDAPSocketReceiveError("timed out"),
        ):
            change = self.post(
                "auth/change-password",
                {
                    "old_password": password,
                    "password": "newpassword",
                    "password_2": "newpassword",
                },
                400,
            )
            email = self.put(
                f"data/persons/{user['id']}",
                {"email": "new@gmail.com", "current_password": password},
                400,
            )
            login = self.post("auth/login", self.credentials, 400)
        self.assertFalse(login["login"])
        for result in [change, email, login]:
            self.assertIn("directory is unavailable", result["message"])

    def test_ldap_group_missing_answers_400_once_logged_in(self):
        """
        On the password change and the change of one's own email.
        """
        user = self.get("auth/authenticated")["user"]
        password = self.credentials["password"]
        with mock.patch.object(
            auth_service,
            "check_auth",
            side_effect=LdapGroupNotFoundException("cn=Secret"),
        ):
            change = self.post(
                "auth/change-password",
                {
                    "old_password": password,
                    "password": "newpassword",
                    "password_2": "newpassword",
                },
                400,
            )
            email = self.put(
                f"data/persons/{user['id']}",
                {"email": "new@gmail.com", "current_password": password},
                400,
            )
        for result in [change, email]:
            self.assertIn("directory is unavailable", result["message"])
            self.assertNotIn("cn=Secret", result["message"])

    def test_login_user_limit_answers_400(self):
        with mock.patch.object(
            auth_service,
            "check_auth",
            side_effect=IsUserLimitReachedException(),
        ):
            result = self.post("auth/login", self.credentials, 400)
        self.assertFalse(result["login"])
        self.assertEqual(result["message"], "User limit reached.")

    def test_ldap_login_with_an_empty_password(self):
        """
        ldap3 refuses an empty password with an error of its own, which
        the route answered with a 500.
        """
        self.addCleanup(
            self.flask_app.config.__setitem__,
            "AUTH_STRATEGY",
            self.flask_app.config["AUTH_STRATEGY"],
        )
        self.flask_app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        self.person.update({"is_generated_from_ldap": True})
        credentials = {"email": self.person_dict["email"], "password": ""}
        with mock.patch("ldap3.Connection") as connection:
            connection.return_value.bind.side_effect = (
                LDAPPasswordIsMandatoryError(
                    "password is mandatory in simple bind"
                )
            )
            result = self.post("auth/login", credentials, 400)
        self.assertFalse(result["login"])
        self.assertEqual(result["message"], "Wrong email or password.")

    def _fail_login(self, times):
        credentials = {
            "email": self.person_dict["email"],
            "password": "wrongpassword",
        }
        for _ in range(times):
            self.post("auth/login", credentials, 400)

    def _expire_the_lockout_window(self):
        person = Person.get(self.person_dict["id"])
        person.update(
            {
                "last_login_failed": date_helpers.get_utc_now_datetime()
                - timedelta(minutes=2)
            }
        )
        persons_service.clear_person_cache()

    def test_login_lockout_expires_instead_of_rearming(self):
        # Leaving the counter at its ceiling let one wrong password a
        # minute hold the account shut for good, its owner included.
        self._fail_login(5)
        result = self.post("auth/login", self.credentials, 400)
        self.assertTrue(result["too_many_failed_login_attemps"])
        self.assertEqual(
            result["message"],
            "Too many failed login attempts, retry in a few minutes.",
        )

        self._expire_the_lockout_window()
        self._fail_login(1)

        # A single wrong password used to lock it straight back.
        self.assertIsAuthenticated(
            self.post("auth/login", self.credentials, 200)
        )

    def test_login_still_locks_after_a_burst(self):
        self._fail_login(5)
        result = self.post("auth/login", self.credentials, 400)
        self.assertTrue(result["too_many_failed_login_attemps"])

        # And a fresh burst locks it again once the window has passed.
        self._expire_the_lockout_window()
        self._fail_login(5)
        result = self.post("auth/login", self.credentials, 400)
        self.assertTrue(result["too_many_failed_login_attemps"])

    def test_one_address_cannot_try_all_the_accounts(self):
        headers = {"X-Forwarded-For": "8.8.8.8"}
        self.log_out()

        def login(email, password="wrongpassword", headers=headers):
            return self.app.post(
                "auth/login",
                json={"email": email, "password": password},
                headers=headers,
            )

        auth_tokens_store.delete("rate-login-8.8.8.8")
        with mock.patch.object(config, "AUTH_RATE_LIMIT", 3):
            for index in range(3):
                response = login(f"unknown-{index}@example.com")
                self.assertNotIn("too_many", response.text)
            response = login(**self.credentials)
            self.assertTrue(response.json["too_many_failed_login_attemps"])
            # The other addresses, and the address of the proxy, still log in.
            for other in ({"X-Forwarded-For": "9.9.9.9"}, {}):
                response = login(**self.credentials, headers=other)
                self.assertEqual(response.status_code, 200)

    def test_a_locked_account_does_not_lock_its_address(self):
        headers = {"X-Forwarded-For": "8.8.8.8"}
        self.log_out()
        with mock.patch.object(
            auth_service, "check_auth", side_effect=TooManyLoginFailedAttempts
        ), mock.patch.object(
            auth_service, "count_request_of_client"
        ) as count_request:
            response = self.app.post(
                "auth/login", json=self.credentials, headers=headers
            )
        self.assertTrue(response.json["too_many_failed_login_attemps"])
        count_request.assert_not_called()

    def test_one_address_cannot_send_mails_without_end(self):
        auth_tokens_store.delete("rate-public-8.8.8.8")
        headers = {"X-Forwarded-For": "8.8.8.8"}
        body = {"email": "unknown@example.com"}
        with mock.patch.object(config, "AUTH_RATE_LIMIT", 2):
            statuses = [
                self.app.post(
                    "auth/reset-password", json=body, headers=headers
                ).status_code,
                self.app.get(
                    "auth/fido", query_string=body, headers=headers
                ).status_code,
                self.app.get(
                    "auth/email-otp", query_string=body, headers=headers
                ).status_code,
            ]
        self.assertEqual(statuses, [200, 400, 429])

    def test_unknown_address_costs_a_password_check(self):
        # Answering an unknown address without hashing returned in
        # milliseconds where a real one paid the ~100 ms bcrypt costs, which
        # tells the two apart through responses that are identical. Counted
        # rather than timed, so the check does not depend on the machine.
        calls = []
        original = auth.check_password

        def counting_check_password(password_hash, password):
            calls.append(password_hash)
            return original(password_hash, password)

        auth.check_password = counting_check_password
        try:
            self.post(
                "auth/login",
                {"email": "nobody@example.com", "password": "wrongpassword"},
                400,
            )
        finally:
            auth.check_password = original

        self.assertEqual(len(calls), 1)

    def test_password_less_account_costs_a_password_check(self):
        # A person imported from a CSV has no password at all, and the
        # LDAP sync stores the literal b"default", which is not a hash.
        # Both were refused without hashing, in a millisecond, where an
        # unknown address pays a full bcrypt — one request told them
        # apart. Counted rather than timed, as above.
        for stored_password in [None, b"default"]:
            self.person.update({"password": stored_password})
            persons_service.clear_person_cache()

            calls = []
            original = auth.check_password

            def counting_check_password(password_hash, password):
                calls.append(password_hash)
                return original(password_hash, password)

            auth.check_password = counting_check_password
            try:
                self.post("auth/login", self.credentials, 400)
            finally:
                auth.check_password = original

            # The dummy hash is the one comparison that really runs the
            # KDF: b"default" fails on the salt before doing any work.
            self.assertIn(auth_service._dummy_password_hash, calls)

    def test_wrong_password_does_not_flush_the_person_cache(self):
        # clear_person_cache drops every memoized person lookup for the
        # whole instance, and the JWT loader reads that cache on every
        # authenticated request. Calling it from the failure path let an
        # anonymous caller keep it cold for a few requests a minute.
        calls = []
        original = persons_service.clear_person_cache
        persons_service.clear_person_cache = lambda: calls.append(1)
        try:
            self._fail_login(1)
        finally:
            persons_service.clear_person_cache = original

        self.assertEqual(calls, [])

    def test_logout(self):
        tokens = self.post("auth/login", self.credentials, 200)
        self.assertIsAuthenticated(tokens)
        self.logout(tokens)
        self.assertIsNotAuthenticated(tokens)

    def test_register_route_is_gone(self):
        subscription_data = {
            "email": "alice@example.com",
            "password": "12345678",
            "password_2": "12345678",
            "first_name": "Alice",
            "last_name": "Doe",
        }
        response = self.app.post(
            "auth/register",
            data=json.dumps(subscription_data),
            headers={"Content-type": "application/json"},
        )
        # With the route removed, nothing matches the path: a plain 404 in
        # production. Under DEBUG the frontend file-serving catch-all
        # (/<fs>/<filename>, GET-only) is registered and captures the path, so
        # the POST is refused with a 405. Either way registration is refused.
        self.assertIn(response.status_code, (404, 405))

    def test_change_password(self):
        credentials = dict(self.credentials)
        tokens = self.post("auth/login", credentials, 200)
        self.assertIsAuthenticated(tokens)

        new_password = {
            "old_password": credentials["password"],
            "password": "87654321",
            "password_2": "87654321",
        }
        credentials = {"email": credentials["email"], "password": "87654321"}

        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        response = self.app.post(
            "auth/change-password",
            data=json.dumps(new_password),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        self.logout(tokens)

        tokens = self.post("auth/login", credentials, 200)
        self.assertIsAuthenticated(tokens)
        self.logout(tokens)

    def test_logout_revokes_refresh_token(self):
        tokens = self.post("auth/login", self.credentials, 200)
        self.logout(tokens)
        headers = {
            "Authorization": f"Bearer {tokens.get('refresh_token', None)}"
        }
        response = self.app.get("auth/refresh-token", headers=headers)
        self.assertEqual(response.status_code, 401)

    def test_logout_after_refresh_revokes_refresh_token(self):
        tokens = self.post("auth/login", self.credentials, 200)
        refresh_headers = {
            "Authorization": f"Bearer {tokens.get('refresh_token', None)}"
        }
        result = self.app.get("auth/refresh-token", headers=refresh_headers)
        new_tokens = json.loads(result.data.decode("utf-8"))
        self.logout(new_tokens)
        response = self.app.get("auth/refresh-token", headers=refresh_headers)
        self.assertEqual(response.status_code, 401)

    def test_refresh_token(self):
        tokens = self.post("auth/login", self.credentials, 200)
        self.assertIsAuthenticated(tokens)

        headers = {
            "Authorization": f"Bearer {tokens.get('refresh_token', None)}"
        }
        result = self.app.get("auth/refresh-token", headers=headers)
        tokens_string = result.data.decode("utf-8")
        tokens = json.loads(f"{tokens_string}")
        self.assertIsAuthenticated(tokens)

        self.logout(tokens)
        self.assertIsNotAuthenticated(tokens)

    def test_cookies_auth(self):
        user_agent = (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_10_1)"
            " AppleWebKit/537.36 (KHTML, like Gecko)"
            " Chrome/39.0.2171.95 Safari/537.36'}"
        )
        headers = {"User-Agent": user_agent}
        headers["Content-type"] = "application/json"

        response = self.app.get("data/persons")
        self.assertEqual(response.status_code, 401)
        response = self.app.post(
            "auth/login",
            data=json.dumps(fields.serialize_value(self.credentials)),
            headers=headers,
        )
        self.assertIn("access_token", response.headers["Set-Cookie"])
        response = self.app.get("data/persons")
        self.assertEqual(response.status_code, 200)
        response = self.app.get("auth/logout", headers=headers)

    def test_reset_password(self):
        email = self.user["email"]
        self.assertIsNotAuthenticated({}, code=422)
        # Unknown and known emails must return the same response so the
        # endpoint cannot be used to enumerate accounts.
        data = {"email": "fake_email@example.com"}
        response = self.post("auth/reset-password", data, 200)
        self.assertTrue(response["success"])
        data = {"email": email}
        response = self.post("auth/reset-password", data, 200)
        self.assertTrue(response["success"])

        token = "token-test"
        new_password = "newpassword"
        auth_tokens_store.add(f"reset-token-{email}", token)
        data = {
            "email": email,
            "token": token,
            "password": new_password,
            "password2": new_password,
        }
        response = self.put("auth/reset-password", data, 200)
        self.assertTrue(response["success"])
        self.post(
            "auth/login", {"email": email, "password": new_password}, 200
        )

    def test_reset_password_sends_nothing_to_an_inactive_account(self):
        self.person.update({"active": False})
        persons_service.clear_person_cache()
        with mock.patch(
            "zou.app.utils.emails.send_email_in_background"
        ) as send_email:
            response = self.post(
                "auth/reset-password", {"email": self.person.email}, 200
            )
        self.assertEqual(response, {"success": "Reset token sent"})
        send_email.assert_not_called()

    def test_reset_password_keeps_the_earlier_links(self):
        """
        A second recovery email leaves the link of the first one valid. A
        link works once, and setting the password cancels the other one.
        """
        email = self.user["email"]
        with mock.patch(
            "zou.app.utils.emails.send_email_in_background"
        ) as send_email:
            self.post("auth/reset-password", {"email": email}, 200)
            self.post("auth/reset-password", {"email": email.upper()}, 200)
        first, second = [
            re.search(r"token=(\w+)", call.args[1]).group(1)
            for call in send_email.call_args_list
        ]
        self.assertNotEqual(first, second)
        self.assertEqual(
            [call.args[2] for call in send_email.call_args_list],
            [email, email],
        )
        for token in [first, second]:
            self.assertTrue(persons_service.is_reset_token_valid(email, token))

        data = {
            "email": email.upper(),
            "token": first,
            "password": "newpassword",
            "password2": "newpassword",
        }
        self.put("auth/reset-password", data, 200)
        for token in [first, second]:
            response = self.put(
                "auth/reset-password", dict(data, token=token), 400
            )
            self.assertEqual(response["message"], "Wrong or expired token.")
        self.post(
            "auth/login", {"email": email, "password": "newpassword"}, 200
        )

    def test_reset_password_keeps_the_link_after_a_refused_password(self):
        email = self.user["email"]
        token = persons_service.create_reset_token(email, 3600)
        data = {
            "email": email,
            "token": token,
            "password": "newpassword",
            "password2": "otherpassword",
        }
        self.put("auth/reset-password", data, 400)
        self.put("auth/reset-password", dict(data, password2="newpassword"))

    def test_reset_password_with_a_nul_in_the_address(self):
        email = "jane\x00@example.com"
        self.post("auth/reset-password", {"email": email}, 200)
        data = {
            "email": email,
            "token": "token",
            "password": "newpassword",
            "password2": "newpassword",
        }
        response = self.put("auth/reset-password", data, 400)
        self.assertEqual(response["message"], "Wrong or expired token.")

    def test_check_reset_password_link(self):
        """
        The reset page asks if its link is valid before showing the form,
        without logging in. The answer is the same for an unknown address
        and for a wrong token, and asking never uses the token.
        """
        email = self.user["email"]
        token = persons_service.create_reset_token(email, 3600)
        stored = auth_tokens_store.get(f"reset-tokens-{email}")
        response = self.app.post(
            "auth/reset-password/check",
            data=json.dumps({"email": email.upper(), "token": token}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"valid": True})

        def is_valid(email, token):
            data = {"email": email, "token": token}
            return self.post("auth/reset-password/check", data, 200)["valid"]

        self.assertTrue(is_valid(email, token))
        self.assertFalse(is_valid(email, "wrong-token"))
        self.assertFalse(is_valid("nobody@example.com", token))
        self.assertFalse(is_valid("jane\x00@example.com", token))
        self.post("auth/reset-password/check", {"email": email}, 400)
        self.assertEqual(
            auth_tokens_store.get(f"reset-tokens-{email}"), stored
        )

        data = {
            "email": email,
            "token": token,
            "password": "newpassword",
            "password2": "newpassword",
        }
        self.put("auth/reset-password", data, 200)
        self.assertFalse(is_valid(email, token))

    def test_unactive(self):
        self.person.update({"active": False})
        self.post("auth/login", self.credentials, 401)

        self.person.update({"active": True})
        self.person.save()
        persons_service.clear_person_cache()
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        self.assertIsAuthenticated(tokens)
        self.app.get("data/persons/", headers=headers)
        self.app.put(
            f"data/persons/{self.person_dict['id']}",
            data=json.dumps({"active": False}),
            headers=headers,
        )
        self.assertIsNotAuthenticated(tokens)

    def test_default_password(self):
        self.person.update(
            {
                "password": auth.encrypt_password("default"),
            }
        )
        self.credentials["password"] = "default"
        response = self.post("auth/login", self.credentials, 400)
        self.assertTrue(response["default_password"])
        data = {
            "email": self.person.email,
            "token": response["token"],
            "password": "complex22pass",
            "password2": "complex22pass",
        }
        response = self.put("auth/reset-password", data, 200)

    def test_a_login_without_password_does_not_try_the_default_one(self):
        self.person.update({"password": auth.encrypt_password("default")})
        response = self.post("auth/login", {"email": self.person.email}, 400)
        self.assertNotIn("token", response)

    def test_default_password_with_the_address_in_capitals(self):
        """
        Kitsu opens the reset page with the address as typed at login.
        """
        self.person.update({"password": auth.encrypt_password("default")})
        email = self.person.email.upper()
        response = self.post(
            "auth/login", {"email": email, "password": "default"}, 400
        )
        data = {
            "email": email,
            "token": response["token"],
            "password": "complex22pass",
            "password2": "complex22pass",
        }
        self.put("auth/reset-password", data, 200)

    def test_get_last_login_logs(self):
        user_artist = self.generate_fixture_user_cg_artist()
        user_manager = self.generate_fixture_user_manager()

        self.log_in(user_artist["email"])
        self.log_in(user_manager["email"])
        self.log_in("john.did@example.com")
        login_logs = self.get("/data/events/login-logs/last")
        self.assertEqual(len(login_logs), 4)


class Enforce2FATestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update(
            {
                "password": auth.encrypt_password("secretpassword"),
                "role": "admin",
            }
        )
        self.person_dict = self.person.serialize()
        self.credentials = {
            "email": self.person_dict["email"],
            "password": "secretpassword",
        }
        from zou.app import app

        self.app_instance = app
        self._original_enforce_2fa = app.config["ENFORCE_2FA"]
        self._original_exempt_users = app.config.get("TWO_FA_EXEMPT_USERS", [])
        app.config["ENFORCE_2FA"] = True

    def tearDown(self):
        self.log_out()
        self.app_instance.config["ENFORCE_2FA"] = self._original_enforce_2fa
        self.app_instance.config["TWO_FA_EXEMPT_USERS"] = (
            self._original_exempt_users
        )
        super().tearDown()

    def get_auth_headers(self, tokens):
        return {"Authorization": f"Bearer {tokens.get('access_token', None)}"}

    def test_login_returns_restricted_tokens(self):
        """
        Login with ENFORCE_2FA=True, no 2FA configured returns
        200 with tokens and two_factor_authentication_required.
        """
        response = self.post("auth/login", self.credentials, 200)
        self.assertTrue(response["login"])
        self.assertTrue(response["two_factor_authentication_required"])
        self.assertIn("access_token", response)
        self.assertIn("refresh_token", response)

    def test_restricted_token_blocked_on_non_auth_route(self):
        """
        Restricted token is blocked on non-auth routes with
        403.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        response = self.app.get("data/persons", headers=headers)
        self.assertEqual(response.status_code, 403)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["two_factor_authentication_required"])

    def test_a_session_older_than_the_policy_is_restricted(self):
        self.app_instance.config["ENFORCE_2FA"] = False
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        self.assertEqual(
            self.app.get("data/persons", headers=headers).status_code, 200
        )
        self.app_instance.config["ENFORCE_2FA"] = True
        response = self.app.get("data/persons", headers=headers)
        self.assertEqual(response.status_code, 403)

    def test_restricted_token_allowed_on_totp(self):
        """
        Restricted token can access /auth/totp for TOTP
        enrollment.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        response = self.app.put("auth/totp", headers=headers)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode("utf-8"))
        self.assertIn("otp_secret", data)

    def test_restricted_token_allowed_on_authenticated(self):
        """
        Restricted token can access /auth/authenticated.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        response = self.app.get("auth/authenticated", headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_restricted_token_allowed_on_logout(self):
        """
        Restricted token can access /auth/logout.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        response = self.app.get("auth/logout", headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_restricted_token_blocked_on_change_password(self):
        """
        Restricted token is blocked on /auth/change-password.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        response = self.app.post(
            "auth/change-password",
            data=json.dumps(
                {
                    "old_password": "secretpassword",
                    "password": "newpassword",
                    "password_2": "newpassword",
                }
            ),
            headers=headers,
        )
        self.assertEqual(response.status_code, 403)

    def test_refreshed_token_stays_restricted_without_2fa(self):
        tokens = self.post("auth/login", self.credentials, 200)
        refresh_headers = {
            "Authorization": f"Bearer {tokens.get('refresh_token', None)}"
        }
        response = self.app.get("auth/refresh-token", headers=refresh_headers)
        self.assertEqual(response.status_code, 200)
        new_tokens = json.loads(response.data.decode("utf-8"))
        response = self.app.get(
            "data/persons", headers=self.get_auth_headers(new_tokens)
        )
        self.assertEqual(response.status_code, 403)

    def test_token_unrestricted_after_2fa_setup(self):
        """
        After configuring TOTP, refreshed token is
        unrestricted.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"

        # Pre-enable TOTP
        response = self.app.put("auth/totp", headers=headers)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode("utf-8"))
        otp_secret = data["otp_secret"]

        # Enable TOTP with a valid code
        totp = pyotp.TOTP(otp_secret)
        response = self.app.post(
            "auth/totp",
            data=json.dumps({"totp": totp.now()}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)

        # Clear cached person data
        persons_service.clear_person_cache()

        # Refresh token - should no longer be restricted
        refresh_headers = {
            "Authorization": f"Bearer {tokens.get('refresh_token', None)}"
        }
        response = self.app.get("auth/refresh-token", headers=refresh_headers)
        self.assertEqual(response.status_code, 200)
        new_tokens = json.loads(response.data.decode("utf-8"))

        # New token should access non-auth routes
        new_headers = self.get_auth_headers(new_tokens)
        response = self.app.get("data/persons", headers=new_headers)
        self.assertEqual(response.status_code, 200)

    def test_disable_totp_with_recovery_code(self):
        """
        Disabling TOTP with a recovery code succeeds. Regression: the
        unsafe current-user path exposes recovery codes as raw bytes, which
        used to crash when removing the consumed code.
        """
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"

        response = self.app.put("auth/totp", headers=headers)
        otp_secret = json.loads(response.data.decode("utf-8"))["otp_secret"]
        totp = pyotp.TOTP(otp_secret)
        response = self.app.post(
            "auth/totp",
            data=json.dumps({"totp": totp.now()}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        recovery_codes = json.loads(response.data.decode("utf-8"))[
            "otp_recovery_codes"
        ]
        persons_service.clear_person_cache()

        response = self.app.delete(
            "auth/totp",
            data=json.dumps({"recovery_code": recovery_codes[0]}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)

    def test_exempt_user_gets_unrestricted_tokens(self):
        """
        Users in TWO_FA_EXEMPT_USERS get unrestricted tokens.
        """
        self.app_instance.config["TWO_FA_EXEMPT_USERS"] = [
            self.person_dict["email"]
        ]
        tokens = self.post("auth/login", self.credentials, 200)
        self.assertTrue(tokens["login"])
        self.assertNotIn("two_factor_authentication_required", tokens)
        headers = self.get_auth_headers(tokens)
        response = self.app.get("data/persons", headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_user_with_2fa_configured_can_login(self):
        """
        User with 2FA already configured gets unrestricted
        tokens.
        """
        # Configure TOTP with enforcement disabled
        self.app_instance.config["ENFORCE_2FA"] = False
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"

        response = self.app.put("auth/totp", headers=headers)
        data = json.loads(response.data.decode("utf-8"))
        otp_secret = data["otp_secret"]

        totp = pyotp.TOTP(otp_secret)
        response = self.app.post(
            "auth/totp",
            data=json.dumps({"totp": totp.now()}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        self.app.get("auth/logout", headers=headers)

        # Re-enable enforcement and login with TOTP
        self.app_instance.config["ENFORCE_2FA"] = True
        persons_service.clear_person_cache()
        login_response = self.post(
            "auth/login",
            {
                "email": self.credentials["email"],
                "password": self.credentials["password"],
                "totp": totp.now(),
            },
            200,
        )
        self.assertTrue(login_response["login"])
        self.assertNotIn(
            "two_factor_authentication_required",
            login_response,
        )

    def test_wrong_password_still_returns_400(self):
        """
        Wrong password returns 400, not 403, even with
        ENFORCE_2FA.
        """
        credentials = {
            "email": self.person_dict["email"],
            "password": "wrongpassword",
        }
        response = self.post("auth/login", credentials, 400)
        self.assertFalse(response["login"])


class EmailOTPTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update(
            {
                "password": auth.encrypt_password("secretpassword"),
                "role": "admin",
            }
        )
        self.person_dict = self.person.serialize()
        self.credentials = {
            "email": self.person_dict["email"],
            "password": "secretpassword",
        }

    def get_auth_headers(self, tokens):
        return {"Authorization": f"Bearer {tokens.get('access_token', None)}"}

    def login(self):
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        return tokens, headers

    def get_person(self):
        """
        Reload person from DB to get fresh state.
        """
        return Person.get(self.person_dict["id"])

    def enable_email_otp(self, headers):
        """
        Pre-enable then enable email OTP, return the secret.
        """
        # Pre-enable: generates secret and sends OTP email
        response = self.app.put("auth/email-otp", headers=headers)
        self.assertEqual(response.status_code, 200)

        # Retrieve the secret and OTP counter from store
        person = self.get_person().serialize()
        secret = person["email_otp_secret"]
        count = auth_tokens_store.get(f"email-otp-count-{person['email']}")
        otp = pyotp.HOTP(secret).at(int(count))

        # Enable with the OTP code
        response = self.app.post(
            "auth/email-otp",
            data=json.dumps({"email_otp": otp}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        return secret

    def test_pre_enable_email_otp(self):
        """
        PUT /auth/email-otp pre-enables email OTP.
        """
        _, headers = self.login()
        response = self.app.put("auth/email-otp", headers=headers)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["success"])

        # Secret should now be set on the person
        person = self.get_person()
        self.assertIsNotNone(person.email_otp_secret)
        self.assertFalse(person.email_otp_enabled)

    def test_pre_enable_email_otp_already_enabled(self):
        """
        PUT /auth/email-otp returns 400 if already enabled.
        """
        _, headers = self.login()
        self.enable_email_otp(headers)

        response = self.app.put("auth/email-otp", headers=headers)
        self.assertEqual(response.status_code, 400)

    def test_enable_email_otp(self):
        """
        POST /auth/email-otp enables email OTP with valid code.
        """
        _, headers = self.login()
        self.enable_email_otp(headers)

        person = self.get_person()
        self.assertTrue(person.email_otp_enabled)
        self.assertIsNotNone(person.preferred_two_factor_authentication)

    def test_enable_email_otp_wrong_code(self):
        """
        POST /auth/email-otp returns 400 with wrong code.
        """
        _, headers = self.login()

        # Pre-enable
        self.app.put("auth/email-otp", headers=headers)

        # Try to enable with wrong code
        response = self.app.post(
            "auth/email-otp",
            data=json.dumps({"email_otp": "000000"}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["wrong_OTP"])
        self.assertEqual(data["message"], "OTP by email verification failed.")

    def test_enable_email_otp_needs_an_existing_factor(self):
        """
        POST /auth/email-otp on an account that already has 2FA asks for a
        factor already enabled.
        """
        _, headers = self.login()
        totp_secret = pyotp.random_base32()
        self.get_person().update(
            {
                "totp_enabled": True,
                "totp_secret": totp_secret,
                "preferred_two_factor_authentication": "totp",
            }
        )
        persons_service.clear_person_cache()

        self.app.put("auth/email-otp", headers=headers)
        person = self.get_person().serialize()
        count = auth_tokens_store.get(f"email-otp-count-{person['email']}")
        otp = pyotp.HOTP(person["email_otp_secret"]).at(int(count))
        body = {"email_otp": otp}
        response = self.app.post(
            "auth/email-otp", data=json.dumps(body), headers=headers
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(json.loads(response.data)["wrong_existing_OTP"])
        self.assertFalse(self.get_person().email_otp_enabled)

        body["totp"] = pyotp.TOTP(totp_secret).now()
        response = self.app.post(
            "auth/email-otp", data=json.dumps(body), headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.get_person().email_otp_enabled)

    def test_enable_email_otp_checks_the_new_code_first(self):
        """
        POST /auth/email-otp with a wrong new code burns no recovery code,
        and a wrong factor leaves the new code usable.
        """
        _, headers = self.login()
        totp_secret = pyotp.random_base32()
        self.get_person().update(
            {
                "totp_enabled": True,
                "totp_secret": totp_secret,
                "preferred_two_factor_authentication": "totp",
                "otp_recovery_codes": auth_service.hash_recovery_codes(
                    ["K7PZ2QW9AB"]
                ),
            }
        )
        persons_service.clear_person_cache()
        self.app.put("auth/email-otp", headers=headers)

        def enable(**body):
            response = self.app.post(
                "auth/email-otp", data=json.dumps(body), headers=headers
            )
            return response.status_code, json.loads(response.data)

        status, refused = enable(email_otp="wrong", recovery_code="K7PZ2QW9AB")
        self.assertEqual(status, 400)
        self.assertTrue(refused["wrong_OTP"])
        self.assertNotIn("wrong_existing_OTP", refused)
        self.assertEqual(len(self.get_person().otp_recovery_codes), 1)

        person = self.get_person().serialize()
        count = auth_tokens_store.get(f"email-otp-count-{person['email']}")
        email_otp = pyotp.HOTP(person["email_otp_secret"]).at(int(count))
        status, refused = enable(email_otp=email_otp, totp="wrong")
        self.assertEqual(status, 400)
        self.assertTrue(refused["wrong_existing_OTP"])
        self.assertNotIn("wrong_OTP", refused)

        status, _ = enable(
            email_otp=email_otp, totp=pyotp.TOTP(totp_secret).now()
        )
        self.assertEqual(status, 200)
        self.assertTrue(self.get_person().email_otp_enabled)

    def test_disable_email_otp(self):
        """
        DELETE /auth/email-otp disables email OTP with valid
        code.
        """
        _, headers = self.login()
        secret = self.enable_email_otp(headers)

        # Manually store a counter and generate OTP for verification
        email = self.person_dict["email"]
        count = 42
        auth_tokens_store.add(f"email-otp-count-{email}", count, ttl=300)
        otp = pyotp.HOTP(secret).at(count)

        response = self.app.delete(
            "auth/email-otp",
            data=json.dumps({"email_otp": otp}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["success"])

        # Verify it's disabled
        person = self.get_person()
        self.assertFalse(person.email_otp_enabled)
        self.assertIsNone(person.email_otp_secret)

    def test_disable_email_otp_not_enabled(self):
        """
        DELETE /auth/email-otp returns 400 if not enabled.
        """
        _, headers = self.login()
        response = self.app.delete(
            "auth/email-otp",
            data=json.dumps({"email_otp": "123456"}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 400)

    def test_disable_email_otp_turned_off_elsewhere_keeps_the_recovery_code(
        self,
    ):
        """
        DELETE /auth/email-otp refuses an email OTP that another tab turned
        off before it checks the 2FA code: a recovery code sent with it
        stays valid.
        """
        _, headers = self.login()
        response = self.app.put("auth/totp", headers=headers)
        otp_secret = json.loads(response.data)["otp_secret"]
        response = self.app.post(
            "auth/totp",
            data=json.dumps({"totp": pyotp.TOTP(otp_secret).now()}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        codes = json.loads(response.data)["otp_recovery_codes"]
        self.app.put("auth/email-otp", headers=headers)
        person = self.get_person().serialize()
        count = auth_tokens_store.get(f"email-otp-count-{person['email']}")
        email_otp = pyotp.HOTP(person["email_otp_secret"]).at(int(count))
        response = self.app.post(
            "auth/email-otp",
            data=json.dumps(
                {"email_otp": email_otp, "recovery_code": codes[0]}
            ),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)

        def disable(path, recovery_code):
            return self.app.delete(
                path,
                data=json.dumps({"recovery_code": recovery_code}),
                headers=headers,
            )

        self.assertEqual(disable("auth/email-otp", codes[1]).status_code, 200)
        refused = disable("auth/email-otp", codes[2])
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            json.loads(refused.data)["message"], "OTP by email not enabled."
        )
        self.assertEqual(disable("auth/totp", codes[2]).status_code, 200)

    def test_disable_email_otp_wrong_code(self):
        """
        DELETE /auth/email-otp returns 400 with wrong code.
        """
        _, headers = self.login()
        self.enable_email_otp(headers)

        response = self.app.delete(
            "auth/email-otp",
            data=json.dumps({"email_otp": "000000"}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["wrong_OTP"])

    def test_login_with_email_otp(self):
        """
        Login with email OTP after it's enabled.
        """
        tokens, headers = self.login()
        secret = self.enable_email_otp(headers)
        self.app.get("auth/logout", headers=headers)

        # Login without OTP should fail (returns wrong OTP)
        self.post("auth/login", self.credentials, 400)

        # Request OTP via GET
        email = self.credentials["email"]
        response = self.app.get(f"auth/email-otp?email={email}")
        self.assertEqual(response.status_code, 200)

        # Retrieve the counter from store and generate OTP
        count = auth_tokens_store.get(f"email-otp-count-{email}")
        otp = pyotp.HOTP(secret).at(int(count))

        # Login with OTP
        response = self.post(
            "auth/login",
            {
                "email": email,
                "password": self.credentials["password"],
                "email_otp": otp,
            },
            200,
        )
        self.assertTrue(response["login"])

        # The code works one time only.
        self.post(
            "auth/login",
            {
                "email": email,
                "password": self.credentials["password"],
                "email_otp": otp,
            },
            400,
        )

    def test_an_email_otp_is_not_replaced_while_it_is_valid(self):
        """
        Anyone can call the route: it must not refuse the code that the
        person received, nor fill their mailbox.
        """
        _, headers = self.login()
        self.enable_email_otp(headers)
        email = self.credentials["email"]
        key = f"email-otp-count-{email}"
        auth_tokens_store.delete(key)
        with mock.patch.object(
            auth_service.emails, "send_email_in_background"
        ) as send:
            self.app.get(f"auth/email-otp?email={email}")
            count = auth_tokens_store.get(key)
            self.app.get(f"auth/email-otp?email={email}")
            self.assertEqual(send.call_count, 1)
            auth_tokens_store.delete(f"email-otp-sent-{email}")
            self.app.get(f"auth/email-otp?email={email}")
            self.assertEqual(send.call_count, 2)
        self.assertIsNotNone(count)
        self.assertEqual(auth_tokens_store.get(key), count)

    def test_send_email_otp_not_enabled(self):
        """
        GET /auth/email-otp answers like a sent OTP when the account has
        none enabled, and sends nothing.
        """
        email = self.credentials["email"]
        response = self.app.get(f"auth/email-otp?email={email}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(auth_tokens_store.get(f"email-otp-count-{email}"))

    def test_send_email_otp_unknown_user(self):
        """
        GET /auth/email-otp answers an unknown address exactly like a known
        one. Answering 404 "User not found." told the two apart in a single
        unauthenticated request.
        """
        known = self.app.get(
            f"auth/email-otp?email={self.credentials['email']}"
        )
        unknown = self.app.get("auth/email-otp?email=unknown@example.com")
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(unknown.data, known.data)

    def test_send_email_otp_empty_email(self):
        """
        An empty ?email= used to fall through to the desktop login lookup
        and match the first account created without one.
        """
        email = self.credentials["email"]
        self.person.update(
            {
                "desktop_login": "",
                "email_otp_enabled": True,
                "email_otp_secret": pyotp.random_base32(),
            }
        )
        persons_service.clear_person_cache()

        response = self.app.get("auth/email-otp?email=")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(auth_tokens_store.get(f"email-otp-count-{email}"))

    def test_send_email_otp_unactive_user(self):
        """
        A deactivated account gets no OTP email, and is not told apart
        from any other address.
        """
        email = self.credentials["email"]
        self.person.update(
            {
                "active": False,
                "email_otp_enabled": True,
                "email_otp_secret": pyotp.random_base32(),
            }
        )
        persons_service.clear_person_cache()

        response = self.app.get(f"auth/email-otp?email={email}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(auth_tokens_store.get(f"email-otp-count-{email}"))


class TOTPTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update(
            {
                "password": auth.encrypt_password("secretpassword"),
                "role": "admin",
            }
        )
        self.person_dict = self.person.serialize()
        self.credentials = {
            "email": self.person_dict["email"],
            "password": "secretpassword",
        }

    def get_auth_headers(self, tokens):
        return {"Authorization": f"Bearer {tokens.get('access_token', None)}"}

    def login(self):
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        return tokens, headers

    def get_person(self):
        return Person.get(self.person_dict["id"])

    def call_2fa(self, method, path, headers, totp=None, status=200):
        """
        Drive one of the 2FA routes and return its payload. A route that
        takes no code is called with an empty body.
        """
        response = getattr(self.app, method)(
            path,
            data=json.dumps({} if totp is None else {"totp": totp}),
            headers=headers,
        )
        self.assertEqual(response.status_code, status)
        return json.loads(response.data.decode("utf-8"))

    def enable_totp(self, headers):
        """
        Pre-enable then enable TOTP, return the secret.
        """
        otp_secret = self.call_2fa("put", "auth/totp", headers)["otp_secret"]
        self.call_2fa(
            "post", "auth/totp", headers, pyotp.TOTP(otp_secret).now()
        )
        return otp_secret

    def test_pre_enable_totp_already_enabled(self):
        """
        PUT /auth/totp returns 400 if TOTP already enabled.
        """
        _, headers = self.login()
        self.enable_totp(headers)

        data = self.call_2fa("put", "auth/totp", headers, status=400)
        self.assertTrue(data["error"])

    def test_enable_totp_wrong_code(self):
        """
        POST /auth/totp returns 400 with wrong code.
        """
        _, headers = self.login()

        self.call_2fa("put", "auth/totp", headers)
        data = self.call_2fa(
            "post", "auth/totp", headers, "000000", status=400
        )
        self.assertTrue(data["wrong_OTP"])
        self.assertEqual(data["message"], "TOTP verification failed.")

    def test_enable_totp_already_enabled(self):
        """
        POST /auth/totp returns 400 if TOTP already enabled.
        """
        _, headers = self.login()
        otp_secret = self.enable_totp(headers)

        data = self.call_2fa(
            "post",
            "auth/totp",
            headers,
            pyotp.TOTP(otp_secret).now(),
            status=400,
        )
        self.assertTrue(data["error"])
        self.assertEqual(data["message"], "TOTP already enabled.")

    def test_enable_totp_needs_an_existing_factor(self):
        """
        POST /auth/totp on an account that already has 2FA asks for a
        factor already enabled.
        """
        _, headers = self.login()
        email_otp_secret = pyotp.random_base32()
        self.get_person().update(
            {
                "email_otp_enabled": True,
                "email_otp_secret": email_otp_secret,
                "preferred_two_factor_authentication": "email_otp",
            }
        )
        persons_service.clear_person_cache()

        otp_secret = self.call_2fa("put", "auth/totp", headers)["otp_secret"]
        totp = pyotp.TOTP(otp_secret).now()
        refused = self.call_2fa("post", "auth/totp", headers, totp, 400)
        self.assertTrue(refused["wrong_existing_OTP"])
        self.assertNotIn("wrong_OTP", refused)
        self.assertFalse(self.get_person().totp_enabled)

        auth_tokens_store.add(
            f"email-otp-count-{self.person_dict['email']}", 1
        )
        body = {"totp": totp, "email_otp": pyotp.HOTP(email_otp_secret).at(1)}
        response = self.app.post(
            "auth/totp", data=json.dumps(body), headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.get_person().totp_enabled)

    def test_enable_totp_checks_the_new_code_first(self):
        """
        POST /auth/totp with a wrong new code leaves the factor given as
        proof usable: an email OTP works once.
        """
        _, headers = self.login()
        email_otp_secret = pyotp.random_base32()
        self.get_person().update(
            {
                "email_otp_enabled": True,
                "email_otp_secret": email_otp_secret,
                "preferred_two_factor_authentication": "email_otp",
            }
        )
        persons_service.clear_person_cache()
        otp_secret = self.call_2fa("put", "auth/totp", headers)["otp_secret"]
        auth_tokens_store.add(
            f"email-otp-count-{self.person_dict['email']}", 1
        )
        body = {
            "totp": "wrong",
            "email_otp": pyotp.HOTP(email_otp_secret).at(1),
        }
        response = self.app.post(
            "auth/totp", data=json.dumps(body), headers=headers
        )
        self.assertEqual(response.status_code, 400)
        refused = json.loads(response.data)
        self.assertTrue(refused["wrong_OTP"])
        self.assertNotIn("wrong_existing_OTP", refused)

        body["totp"] = pyotp.TOTP(otp_secret).now()
        response = self.app.post(
            "auth/totp", data=json.dumps(body), headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.get_person().totp_enabled)

    def test_disable_totp(self):
        """
        DELETE /auth/totp disables TOTP with valid code.
        """
        _, headers = self.login()
        otp_secret = self.enable_totp(headers)

        data = self.call_2fa(
            "delete", "auth/totp", headers, pyotp.TOTP(otp_secret).now()
        )
        self.assertTrue(data["success"])

        person = self.get_person()
        self.assertFalse(person.totp_enabled)
        self.assertIsNone(person.totp_secret)

    def test_disable_totp_not_enabled(self):
        """
        DELETE /auth/totp returns 400 if TOTP not enabled.
        """
        _, headers = self.login()
        self.call_2fa("delete", "auth/totp", headers, "123456", status=400)

    def test_disable_totp_turned_off_elsewhere_keeps_the_recovery_code(self):
        """
        DELETE /auth/totp refuses a TOTP that another tab turned off before
        it checks the 2FA code: a recovery code sent with it stays valid.
        """
        _, headers = self.login()
        self.call_2fa("put", "auth/email-otp", headers)
        person = self.get_person().serialize()
        count = auth_tokens_store.get(f"email-otp-count-{person['email']}")
        email_otp = pyotp.HOTP(person["email_otp_secret"]).at(int(count))
        response = self.app.post(
            "auth/email-otp",
            data=json.dumps({"email_otp": email_otp}),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        codes = json.loads(response.data)["otp_recovery_codes"]
        otp_secret = self.call_2fa("put", "auth/totp", headers)["otp_secret"]
        response = self.app.post(
            "auth/totp",
            data=json.dumps(
                {
                    "totp": pyotp.TOTP(otp_secret).now(),
                    "recovery_code": codes[0],
                }
            ),
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)

        def disable(path, recovery_code):
            return self.app.delete(
                path,
                data=json.dumps({"recovery_code": recovery_code}),
                headers=headers,
            )

        self.assertEqual(disable("auth/totp", codes[1]).status_code, 200)
        refused = disable("auth/totp", codes[2])
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            json.loads(refused.data)["message"], "TOTP not enabled."
        )
        self.assertEqual(disable("auth/email-otp", codes[2]).status_code, 200)

    def test_disable_totp_wrong_code(self):
        """
        DELETE /auth/totp returns 400 with wrong code.
        """
        _, headers = self.login()
        self.enable_totp(headers)

        data = self.call_2fa(
            "delete", "auth/totp", headers, "000000", status=400
        )
        self.assertTrue(data["wrong_OTP"])

    def test_the_wrong_codes_of_an_open_session_lock_the_account(self):
        _, headers = self.login()
        secret = self.enable_totp(headers)
        for _ in range(auth_service.MAX_LOGIN_FAILED_ATTEMPS):
            self.call_2fa("delete", "auth/totp", headers, "000000", 400)

        code = pyotp.TOTP(secret).now()
        for method, path in [
            ("delete", "auth/totp"),
            ("put", "auth/recovery-codes"),
        ]:
            with self.subTest(path=path):
                data = self.call_2fa(method, path, headers, code, 400)
                self.assertTrue(data["too_many_failed_login_attemps"])
        self.assertTrue(self.get_person().totp_enabled)

    def test_login_with_totp(self):
        """
        Login with TOTP code after enabling.
        """
        _, headers = self.login()
        otp_secret = self.enable_totp(headers)
        self.app.get("auth/logout", headers=headers)

        # Login without TOTP should fail
        result = self.post("auth/login", self.credentials, 400)
        self.assertEqual(
            result["message"],
            "A two-factor authentication code is required.",
        )

        # Login with a wrong TOTP should fail
        totp = pyotp.TOTP(otp_secret)
        result = self.post(
            "auth/login",
            {
                "email": self.credentials["email"],
                "password": self.credentials["password"],
                "totp": str((int(totp.now()) + 1) % 1000000).zfill(6),
            },
            400,
        )
        self.assertEqual(
            result["message"], "Wrong two-factor authentication code."
        )

        # Login with TOTP
        response = self.post(
            "auth/login",
            {
                "email": self.credentials["email"],
                "password": self.credentials["password"],
                "totp": totp.now(),
            },
            200,
        )
        self.assertTrue(response["login"])

    def test_login_with_recovery_code(self):
        """
        Login with recovery code after enabling TOTP.
        """
        _, headers = self.login()
        self.enable_totp(headers)

        # Generate a known recovery code
        import flask_bcrypt

        person = self.get_person()
        recovery_code = "K7PZ2QW9AB"
        hashed = flask_bcrypt.generate_password_hash(recovery_code)
        person.update({"otp_recovery_codes": [hashed]})
        person.save()

        self.app.get("auth/logout", headers=headers)

        # Login with recovery code
        response = self.post(
            "auth/login",
            {
                "email": self.credentials["email"],
                "password": self.credentials["password"],
                "recovery_code": recovery_code,
            },
            200,
        )
        self.assertTrue(response["login"])

    def test_recovery_codes_regeneration(self):
        """
        PUT /auth/recovery-codes regenerates codes with valid
        TOTP.
        """
        _, headers = self.login()
        otp_secret = self.enable_totp(headers)

        data = self.call_2fa(
            "put",
            "auth/recovery-codes",
            headers,
            pyotp.TOTP(otp_secret).now(),
        )
        self.assertIsNotNone(data["otp_recovery_codes"])

    def test_recovery_codes_no_2fa(self):
        """
        PUT /auth/recovery-codes returns 400 without 2FA.
        """
        _, headers = self.login()
        self.call_2fa(
            "put", "auth/recovery-codes", headers, "123456", status=400
        )

    def test_recovery_codes_wrong_otp(self):
        """
        PUT /auth/recovery-codes returns 400 with wrong code.
        """
        _, headers = self.login()
        self.enable_totp(headers)

        data = self.call_2fa(
            "put", "auth/recovery-codes", headers, "000000", status=400
        )
        self.assertTrue(data["wrong_OTP"])

    def test_recovery_codes_without_code(self):
        """
        PUT /auth/recovery-codes without any code answers like a wrong
        code, not with a server error.
        """
        _, headers = self.login()
        self.enable_totp(headers)

        data = self.call_2fa("put", "auth/recovery-codes", headers, status=400)
        self.assertTrue(data["wrong_OTP"])


class ChangePasswordErrorsTestCase(ApiDBTestCase):
    def setUp(self):
        super().setUp()
        self.generate_fixture_person()
        self.person.update(
            {
                "password": auth.encrypt_password("secretpassword"),
                "role": "admin",
            }
        )
        self.person_dict = self.person.serialize()
        self.credentials = {
            "email": self.person_dict["email"],
            "password": "secretpassword",
        }

    def get_auth_headers(self, tokens):
        return {"Authorization": f"Bearer {tokens.get('access_token', None)}"}

    def login(self):
        tokens = self.post("auth/login", self.credentials, 200)
        headers = self.get_auth_headers(tokens)
        headers["Content-type"] = "application/json"
        return tokens, headers

    def test_a_change_ends_the_other_sessions(self):
        stolen, stolen_headers = self.login()
        current, current_headers = self.login()
        a_minute_later = time.time() + 60
        with mock.patch.object(
            auth_tokens_store.time, "time", return_value=a_minute_later
        ):
            response = self.app.post(
                "auth/change-password",
                data=json.dumps(
                    {
                        "old_password": "secretpassword",
                        "password": "87654321",
                        "password_2": "87654321",
                    }
                ),
                headers=current_headers,
            )
        self.assertEqual(response.status_code, 200)
        for tokens, code in [(current, 200), (stolen, 401)]:
            for path, name in [
                ("auth/authenticated", "access_token"),
                ("auth/refresh-token", "refresh_token"),
            ]:
                with self.subTest(path=path, code=code):
                    response = self.app.get(
                        path,
                        headers={"Authorization": f"Bearer {tokens[name]}"},
                    )
                    self.assertEqual(response.status_code, code)

    def test_a_refused_change_leaves_the_password_alone(self):
        """
        Every way the form can be wrong ends in a 400: the old password has
        to match, the two new ones have to agree, and the new one has to be
        long enough. The status code is half the contract, the other half is
        that the old password still works afterwards.
        """
        _, headers = self.login()
        cases = {
            "the old password is wrong": {
                "old_password": "wrongpassword",
                "password": "newpassword1",
                "password_2": "newpassword1",
            },
            "the two new ones disagree": {
                "old_password": "secretpassword",
                "password": "newpassword1",
                "password_2": "differentpass",
            },
            "the new one is too short": {
                "old_password": "secretpassword",
                "password": "123",
                "password_2": "123",
            },
        }
        for reason, payload in cases.items():
            with self.subTest(reason=reason):
                response = self.app.post(
                    "auth/change-password",
                    data=json.dumps(payload),
                    headers=headers,
                )
                self.assertEqual(response.status_code, 400)
                self.post("auth/login", self.credentials, 200)

    def test_change_password_while_locked_out(self):
        """
        check_auth applies the login lockout here too, and the handler
        used to let TooManyLoginFailedAttempts out as a 500.
        """
        _, headers = self.login()
        Person.get(self.person_dict["id"]).update(
            {
                "login_failed_attemps": 5,
                "last_login_failed": date_helpers.get_utc_now_datetime(),
            }
        )
        response = self.app.post(
            "auth/change-password",
            data=json.dumps(
                {
                    "old_password": "secretpassword",
                    "password": "newpassword1",
                    "password_2": "newpassword1",
                }
            ),
            headers=headers,
        )
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.data.decode("utf-8"))
        self.assertTrue(data["too_many_failed_login_attemps"])
