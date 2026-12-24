"""
SAML SSO route tests. The pysaml2 client (network + XML signature checks)
is mocked: only Zou's own behaviour is exercised, that is the enabled
gate, user provisioning from the assertion, updates on later logins and
the auth cookies.
"""

from unittest import mock

from tests.base import ApiDBTestCase
from zou.app import config
from zou.app.models.person import Person
from zou.app.models.studio import Studio
from zou.app.services import (
    auth_service,
    persons_service,
    task_types_service,
)
from zou.app.stores import auth_tokens_store
from zou.app.utils import fields

IDP = "https://idp.example.com/saml"
JANE = {"first_name": ["Jane"], "last_name": ["Doe"]}


def _fake_authn_response(email, ava, issuer=IDP, request_id="a-request"):
    # unsafe: mock refuses an attribute whose name starts with "assert".
    response = mock.MagicMock(unsafe=True)
    response.get_identity.return_value = ava
    response.get_subject.return_value.text = email
    response.issuer.return_value = issuer
    response.ava = ava
    response.assertion.id = str(fields.gen_uuid())
    confirmation = mock.MagicMock()
    confirmation.subject_confirmation_data.in_response_to = request_id
    response.assertion.subject.subject_confirmation = [confirmation]
    return response


class SamlRoutesTestCase(ApiDBTestCase):

    def setUp(self):
        super().setUp()
        self._saml_enabled = config.SAML_ENABLED
        self._subject_attribute = config.SAML_SUBJECT_ATTRIBUTE
        self._protected_accounts = config.PROTECTED_ACCOUNTS
        self._enforce_2fa = config.ENFORCE_2FA
        self._skip_2fa = config.SAML_SKIP_2FA
        config.SAML_ENABLED = True
        self.flask_app.extensions["saml_client"] = mock.MagicMock()

    def tearDown(self):
        config.SAML_ENABLED = self._saml_enabled
        config.SAML_SUBJECT_ATTRIBUTE = self._subject_attribute
        config.PROTECTED_ACCOUNTS = self._protected_accounts
        config.ENFORCE_2FA = self._enforce_2fa
        config.SAML_SKIP_2FA = self._skip_2fa
        super().tearDown()

    def _post_sso(self, email, ava, issuer=IDP):
        auth_tokens_store.add("saml-request-a-request", "true", ttl=60)
        self.app.set_cookie("saml-request-a-request", "true")
        self.flask_app.extensions[
            "saml_client"
        ].parse_authn_request_response.return_value = _fake_authn_response(
            email, ava, issuer
        )
        return self.app.post(
            "auth/saml/sso",
            data={"SAMLResponse": "fake"},
            headers=self.base_headers,
        )

    def test_sso_disabled_returns_400(self):
        config.SAML_ENABLED = False
        response = self.app.post(
            "auth/saml/sso",
            data={"SAMLResponse": "fake"},
            headers=self.base_headers,
        )
        self.assertEqual(response.status_code, 400)

    def test_login_redirect_disabled_returns_400(self):
        config.SAML_ENABLED = False
        response = self.app.get("auth/saml/login", headers=self.base_headers)
        self.assertEqual(response.status_code, 400)

    def test_login_redirect_points_to_idp(self):
        self.flask_app.extensions[
            "saml_client"
        ].prepare_for_authenticate.return_value = (
            None,
            {"headers": [("Location", "https://idp.example.com/sso")]},
        )
        response = self.app.get("auth/saml/login", headers=self.base_headers)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"], "https://idp.example.com/sso"
        )

    def test_sso_needs_a_login_request(self):
        client = self.flask_app.extensions["saml_client"]
        request_id = str(fields.gen_uuid())
        client.prepare_for_authenticate.return_value = (
            request_id,
            {"headers": [("Location", "https://idp.example.com/sso")]},
        )

        def post_sso(request_id, **data):
            client.parse_authn_request_response.return_value = (
                _fake_authn_response(
                    "jane@example.com", JANE, request_id=request_id
                )
            )
            return self.app.post(
                "auth/saml/sso", data={"SAMLResponse": "fake", **data}
            )

        self.assertEqual(post_sso(request_id).status_code, 400)

        # The tile of the portal: no session, but a login that starts here.
        response = post_sso(None)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.headers["Location"].endswith("/api/auth/saml/login")
        )
        self.assertNotIn("Set-Cookie", response.headers)

        response = self.app.get("auth/saml/login")
        cookie = response.headers["Set-Cookie"]
        name = f"saml-request-{request_id}"
        self.assertTrue(cookie.startswith(f"{name}=true;"), cookie)
        for attribute in ("Secure", "HttpOnly", "SameSite=None"):
            self.assertIn(attribute, cookie)
        relay_state = client.prepare_for_authenticate.call_args.kwargs[
            "relay_state"
        ]
        # The browser of a victim gets the answer to the login of an attacker.
        self.app.delete_cookie(name)
        response = post_sso(request_id, RelayState=relay_state)
        self.assertEqual(response.status_code, 400)
        self.app.set_cookie(name, "true")
        response = post_sso(request_id, RelayState=relay_state)
        self.assertEqual(response.status_code, 302)
        self.assertIn("access_token_cookie", response.headers["Set-Cookie"])
        # A new assertion for the same request.
        self.assertEqual(post_sso(request_id).status_code, 400)
        # A provider that never gives the request ID: no endless redirect.
        self.assertEqual(
            post_sso(None, RelayState=relay_state).status_code, 400
        )

    def test_login_builds_the_client_missing_at_startup(self):
        del self.flask_app.extensions["saml_client"]
        client = mock.MagicMock()
        client.prepare_for_authenticate.return_value = (
            None,
            {"headers": [("Location", "https://idp.example.com/sso")]},
        )
        with mock.patch(
            "zou.app.blueprints.auth.resources.saml_client_for",
            return_value=client,
        ):
            response = self.app.get(
                "auth/saml/login", headers=self.base_headers
            )
        self.assertEqual(response.status_code, 302)
        self.assertIs(self.flask_app.extensions["saml_client"], client)

    def test_sso_provisions_new_user(self):
        response = self._post_sso(
            "newcomer@example.com",
            {
                "first_name": ["Jane"],
                "last_name": ["Doe"],
                "country": ["fr"],
            },
        )
        self.assertEqual(response.status_code, 302)
        person = persons_service.get_person_by_email("newcomer@example.com")
        self.assertEqual(person["first_name"], "Jane")
        self.assertEqual(person["last_name"], "Doe")
        # country is normalized to its canonical uppercase form.
        self.assertEqual(person["country"], "FR")
        self.assertIn("access_token_cookie", response.headers["Set-Cookie"])

    def test_an_assertion_works_one_time_only(self):
        first = self._post_sso("jane@example.com", JANE)
        copy = self.app.post(
            "auth/saml/sso",
            data={"SAMLResponse": "fake"},
            headers=self.base_headers,
        )
        self.assertEqual([first.status_code, copy.status_code], [302, 400])

    def test_sso_creates_nobody_above_the_user_limit(self):
        with mock.patch.object(
            persons_service, "is_user_limit_reached", return_value=True
        ):
            response = self._post_sso("jane@example.com", JANE)
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(Person.get_by(email="jane@example.com"))

    def test_sso_provisions_new_user_without_names(self):
        self._post_sso("nameless@example.com", {"country": ["fr"]})
        person = persons_service.get_person_by_email("nameless@example.com")
        self.assertEqual(person["first_name"], "")
        self.assertEqual(person["last_name"], "")

    def test_sso_provisions_new_user_without_names_through_the_subject(
        self,
    ):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        person_id = self._sign_in("nameless@example.com", {"uid": ["nobody"]})
        self.assertIsNotNone(person_id)
        person = persons_service.get_person(person_id)
        self.assertEqual(person["first_name"], "")

    def test_sso_updates_existing_user(self):
        self.generate_fixture_person(
            first_name="Old", last_name="Name", email="known@example.com"
        )
        self._post_sso(
            "known@example.com",
            {"first_name": ["New"], "last_name": ["Name"]},
        )
        person = persons_service.get_person_by_email("known@example.com")
        self.assertEqual(person["first_name"], "New")

    def test_sso_drops_malformed_country(self):
        self._post_sso(
            "badcountry@example.com",
            {
                "first_name": ["Ada"],
                "last_name": ["Lovelace"],
                "country": ["Wonderland"],
            },
        )
        person = Person.get_by(email="badcountry@example.com")
        self.assertIsNotNone(person)
        self.assertIn(person.country, (None, ""))

    def test_sso_stores_one_phone_and_one_studio(self):
        studio = Studio.create(name="Paris", color="#000000")
        self._post_sso(
            "phone@example.com",
            {**JANE, "phone": ["+33 1 23"], "studio_id": [str(studio.id)]},
        )
        person = persons_service.get_person_by_email("phone@example.com")
        self.assertEqual(person["phone"], "+33 1 23")
        self.assertEqual(person["studio_id"], str(studio.id))

    def test_sso_keeps_the_studio_on_a_malformed_value(self):
        studio = Studio.create(name="Paris", color="#000000")
        person_id = self._sign_in(
            "malformed@example.com", {**JANE, "studio_id": [str(studio.id)]}
        )
        with mock.patch.object(
            task_types_service,
            "get_studio",
            wraps=task_types_service.get_studio,
        ) as get_studio:
            self.assertEqual(
                self._sign_in(
                    "malformed@example.com", {**JANE, "studio_id": ["Paris"]}
                ),
                person_id,
            )
        get_studio.assert_not_called()
        self.assertEqual(str(Person.get(person_id).studio_id), str(studio.id))

    def test_sso_keeps_the_studio_on_an_unknown_value(self):
        studio = Studio.create(name="Paris", color="#000000")
        person_id = self._sign_in(
            "unknown@example.com", {**JANE, "studio_id": [str(studio.id)]}
        )
        with mock.patch.object(
            task_types_service,
            "get_studio",
            wraps=task_types_service.get_studio,
        ) as get_studio:
            self.assertEqual(
                self._sign_in(
                    "unknown@example.com",
                    {**JANE, "studio_id": [str(fields.gen_uuid())]},
                ),
                person_id,
            )
        get_studio.assert_called_once()
        self.assertEqual(str(Person.get(person_id).studio_id), str(studio.id))

    def test_sso_leaves_an_unchanged_person_alone(self):
        self.generate_fixture_department()
        ava = {
            **JANE,
            "phone": ["+33 1 23"],
            "departments": [str(self.department.id)],
        }
        self.assertIsNotNone(self._sign_in("same@example.com", ava))
        with mock.patch.object(
            persons_service,
            "update_person",
            wraps=persons_service.update_person,
        ) as update_person:
            self.assertIsNotNone(self._sign_in("same@example.com", ava))
        update_person.assert_not_called()

    def test_sso_clears_the_studio_on_an_empty_value(self):
        studio = Studio.create(name="Paris", color="#000000")
        person_id = self._sign_in(
            "empty@example.com", {**JANE, "studio_id": [str(studio.id)]}
        )
        self.assertEqual(str(Person.get(person_id).studio_id), str(studio.id))
        self.assertEqual(
            self._sign_in("empty@example.com", {**JANE, "studio_id": [""]}),
            person_id,
        )
        self.assertIsNone(Person.get(person_id).studio_id)

    def test_sso_compares_the_departments_in_any_order(self):
        self.generate_fixture_department()
        departments = [
            str(self.department.id),
            str(self.department_animation.id),
        ]
        ava = {**JANE, "departments": departments}
        self.assertIsNotNone(self._sign_in("order@example.com", ava))
        with mock.patch.object(
            persons_service,
            "update_person",
            wraps=persons_service.update_person,
        ) as update_person:
            for order in (departments, departments[::-1]):
                ava = {**JANE, "departments": order}
                self.assertIsNotNone(self._sign_in("order@example.com", ava))
        update_person.assert_not_called()

    def test_sso_stores_one_phone_and_one_studio_through_the_subject(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        studio = Studio.create(name="Paris", color="#000000")
        person_id = self._sign_in(
            "subject@example.com",
            {
                **JANE,
                "uid": ["jane"],
                "phone": ["+33 1 23"],
                "studio_id": [str(studio.id)],
            },
        )
        person = persons_service.get_person(person_id)
        self.assertEqual(person["phone"], "+33 1 23")
        self.assertEqual(person["studio_id"], str(studio.id))

    def _sign_in(self, email, ava, issuer=IDP):
        """
        Post the assertion and return the id of the person who got a
        session, or None when the sign-in was refused.
        """
        with mock.patch.object(
            auth_service,
            "create_auth_tokens",
            wraps=auth_service.create_auth_tokens,
        ) as create_tokens:
            self._post_sso(email, ava, issuer)
        if not create_tokens.called:
            return None
        return create_tokens.call_args.args[0]

    def test_returning_user_is_found_by_subject_not_by_email(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        person_id = self._sign_in(
            "jane@example.com", {**JANE, "uid": ["jane"]}
        )
        self.assertIsNotNone(person_id)
        # The provider renamed her: same subject, new email.
        self.assertEqual(
            self._sign_in("jane.doe@example.com", {**JANE, "uid": ["jane"]}),
            person_id,
        )
        self.assertIsNone(Person.get_by(email="jane.doe@example.com"))

    def test_other_subject_with_same_email_is_rejected(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        self.generate_fixture_person(
            first_name="John", email="known@example.com"
        )
        self.assertEqual(
            self._sign_in(
                "known@example.com", {"uid": ["owner"], "first_name": ["John"]}
            ),
            str(self.person.id),
        )
        ava = {"uid": ["mallory"], "first_name": ["Mallory"]}
        response = self._post_sso("known@example.com", ava)
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self._sign_in("known@example.com", ava))
        self.assertEqual(Person.get(self.person.id).first_name, "John")

    def test_protected_account_is_not_linked_by_email(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        self.generate_fixture_person(email="known@example.com")
        config.PROTECTED_ACCOUNTS = ["known@example.com"]
        response = self._post_sso("known@example.com", {"uid": ["mallory"]})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(Person.get(self.person.id).saml_subject)

    def test_missing_subject_attribute_is_rejected(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        response = self._post_sso("nouid@example.com", JANE)
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(Person.get_by(email="nouid@example.com"))

    def test_account_is_linked_again_when_the_provider_changes(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        person_id = self._sign_in(
            "jane@example.com", {**JANE, "uid": ["jane"]}
        )
        new_idp = "https://new-idp.example.com/saml"
        self.assertEqual(
            self._sign_in(
                "jane@example.com", {**JANE, "uid": ["0042"]}, new_idp
            ),
            person_id,
        )

    def test_saml_and_oidc_identities_are_independent(self):
        config.SAML_SUBJECT_ATTRIBUTE = "uid"
        person_id = self._sign_in(
            "jane@example.com", {**JANE, "uid": ["jane"]}
        )
        persons_service.link_sso_identity(
            person_id, "oidc", "https://idp.example.com", "jane-oidc"
        )
        person = Person.get(person_id)
        self.assertEqual(person.saml_subject, "jane")
        self.assertEqual(person.oidc_subject, "jane-oidc")
        self.assertIsNone(
            self._sign_in("jane@example.com", {**JANE, "uid": ["eve"]})
        )

    def test_without_subject_attribute_accounts_are_matched_by_email(self):
        person_id = self._sign_in(
            "jane@example.com", {**JANE, "uid": ["jane"]}
        )
        self.assertEqual(
            self._sign_in("jane@example.com", {**JANE, "uid": ["other"]}),
            person_id,
        )
        self.assertIsNone(Person.get(person_id).saml_subject)

    def test_an_inactive_person_gets_no_session(self):
        self.generate_fixture_person(email="inactive@example.com")
        self.person.update({"active": False})
        persons_service.clear_person_cache()
        self.assertIsNone(self._sign_in("inactive@example.com", JANE))
        # A refusal, not a redirection to the login page without a word.
        response = self._post_sso("inactive@example.com", JANE)
        self.assertEqual(response.status_code, 400)

    def test_a_response_that_is_not_valid_is_refused(self):
        parse = self.flask_app.extensions[
            "saml_client"
        ].parse_authn_request_response
        for outcome in (Exception("Assertion expired"), [None]):
            with self.subTest(outcome=repr(outcome)):
                parse.side_effect = outcome
                response = self.app.post(
                    "auth/saml/sso",
                    data={"SAMLResponse": "fake"},
                    headers=self.base_headers,
                )
                self.assertEqual(response.status_code, 400)

    def test_two_first_logins_at_once_share_the_account(self):
        # The other request creates the account after the read of this one.
        self.spare_fixtures_from_rollbacks()
        create_person = persons_service.create_person

        def create_twice(*args, **kwargs):
            create_person(*args, **kwargs)
            return create_person(*args, **kwargs)

        with mock.patch.object(
            persons_service, "create_person", side_effect=create_twice
        ):
            person_id = self._sign_in("jane@example.com", JANE)
        person = Person.get_by(email="jane@example.com")
        self.assertEqual(person_id, str(person.id))

    def test_enforced_2fa_restricts_the_session(self):
        config.ENFORCE_2FA = True
        config.SAML_SKIP_2FA = False
        with mock.patch.object(
            auth_service,
            "create_auth_tokens",
            wraps=auth_service.create_auth_tokens,
        ) as create_tokens:
            self._post_sso("needs2fa@example.com", JANE)
        additional_claims = create_tokens.call_args.args[1]
        self.assertTrue(additional_claims.get("requires_2fa_setup"))

    def test_skip_2fa_bypasses_the_setup_gate(self):
        config.ENFORCE_2FA = True
        config.SAML_SKIP_2FA = True
        with mock.patch.object(
            auth_service,
            "create_auth_tokens",
            wraps=auth_service.create_auth_tokens,
        ) as create_tokens:
            self._post_sso("skip2fa@example.com", JANE)
        additional_claims = create_tokens.call_args.args[1]
        self.assertNotIn("requires_2fa_setup", additional_claims)
        self.assertTrue(additional_claims.get("skip_2fa_setup"))
