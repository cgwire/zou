import datetime
import socket
import ssl
from unittest import mock

import ldap3
import pyotp
import pytest
from ldap3.core.exceptions import (
    LDAPInvalidCredentialsResult,
    LDAPPasswordIsMandatoryError,
    LDAPSocketOpenError,
    LDAPSocketReceiveError,
    LDAPStartTLSError,
)

from tests.services.cases import AuthTestCase
from tests.services.ldap_fixtures import (
    BASE_DN,
    LdapDirectoryMixin,
    ad_user,
    openldap_group,
    openldap_person,
)
from zou.app import app, config, db
from zou.app.exceptions import (
    InactiveUserException,
    IsUserLimitReachedException,
    LdapAmbiguousGroupException,
    LdapAmbiguousUserException,
    LdapGroupNotFoundException,
    LdapUnavailableException,
    LdapUnreadableGroupException,
    MissingOTPException,
    NoAuthStrategyConfigured,
    TooManyLoginFailedAttempts,
    TwoFactorAuthenticationNotEnabledException,
    UserCantConnectDueToNoFallback,
    WrongPasswordException,
    WrongUserException,
)
from zou.app.models.person import SENSITIVE_FIELDS, Person
from zou.app.services import auth_service, ldap_service, persons_service
from zou.app.stores import auth_tokens_store
from zou.app.utils import auth, date_helpers

# The whole point of these is what a password check accepts and refuses.
pytestmark = pytest.mark.real_bcrypt


class CheckAuthTestCase(AuthTestCase):
    """
    What a login accepts and refuses, and what it hands back.
    """

    def test_local_auth_strategy(self):
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.assertEqual(self.authenticate()["first_name"], "John")

    def test_local_auth_strategy_with_a_wrong_password(self):
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")

    def test_local_auth_strategy_on_a_person_without_a_password(self):
        """
        An empty hash must not read as a match, whatever is sent.
        """
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.person.update({"password": None})
        self.assertRaises(WrongPasswordException, self.authenticate, "")

    def test_local_auth_strategy_on_an_unreadable_hash(self):
        """
        A row carrying something that is not a bcrypt hash makes the
        comparison raise. It is a wrong password, not a 500.
        """
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.person.update({"password": b"not-a-hash"})
        persons_service.clear_person_cache()
        self.assertRaises(WrongPasswordException, self.authenticate)

    def test_an_unknown_address(self):
        self.assertRaises(
            WrongUserException,
            auth_service.check_auth,
            app,
            "nobody@example.com",
            "secretpassword",
        )

    def test_no_address_at_all(self):
        self.assertRaises(
            WrongUserException, auth_service.check_auth, app, "", "password"
        )

    def test_an_unknown_address_costs_a_password_check(self):
        """
        Answering an unknown address without paying the bcrypt round the
        known ones pay tells an attacker which addresses are registered.
        """
        with mock.patch.object(
            auth_service, "_spend_password_check_time"
        ) as spend:
            self.assertRaises(
                WrongUserException,
                auth_service.check_auth,
                app,
                "nobody@example.com",
                "secretpassword",
            )
        spend.assert_called_once_with("secretpassword")

    def test_an_inactive_person(self):
        self.person.update({"active": False})
        persons_service.clear_person_cache()
        self.assertRaises(InactiveUserException, self.authenticate)

    def test_no_password_auth_strategy(self):
        app.config["AUTH_STRATEGY"] = "auth_local_no_password"
        self.assertEqual(self.authenticate("")["first_name"], "John")

    def test_no_strategy_configured(self):
        app.config["AUTH_STRATEGY"] = "auth_nothing_at_all"
        self.assertRaises(NoAuthStrategyConfigured, self.authenticate)

    def test_check_auth_hands_back_no_secret(self):
        """
        The dict this returns is the one the login route puts in its
        response body, and it was read with the unsafe serialization to
        reach the secrets it checks against.
        """
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.person.update(
            {
                "jti": "a-token-id",
                "totp_secret": "a-secret",
                "email_otp_secret": "another-secret",
                "otp_recovery_codes": [b"a-code"],
            }
        )
        persons_service.clear_person_cache()

        result = self.authenticate()

        self.assertEqual(
            [field for field in SENSITIVE_FIELDS if field in result], []
        )
        self.assertEqual(result["id"], self.person_id)

    def test_unactive_user_is_disclosed_to_the_right_password_only(self):
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.person.update({"active": False})
        persons_service.clear_person_cache()

        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.assertRaises(InactiveUserException, self.authenticate)

    def test_unactive_user_is_checked_before_the_second_factor(self):
        # Below the 2FA block, the check would let MissingOTPException go
        # first and hand the enabled 2FA methods of a deactivated account
        # to whoever holds its password.
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.person.update({"active": False, "totp_enabled": True})
        persons_service.clear_person_cache()

        self.assertRaises(InactiveUserException, self.authenticate)

    def test_check_auth_works_on_a_copy(self):
        """
        The person may come straight from the memoize cache, which the
        stripping must not reach into.
        """
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        person = persons_service.get_person_by_email_desktop_login(self.email)
        with mock.patch.object(
            persons_service,
            "get_person_by_email_desktop_login",
            return_value=person,
        ):
            result = self.authenticate()
        self.assertNotIn("password", result)
        self.assertIn("password", person)


class LdapStrategyTestCase(AuthTestCase):
    """
    What the strategy decides without reaching the directory. Reaching
    the directory itself is not this test's business.
    """

    def setUp(self):
        super().setUp()
        app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        self.addCleanup(
            app.config.__setitem__,
            "LDAP_FALLBACK",
            app.config["LDAP_FALLBACK"],
        )
        # The connection is a mock: the entry read after the bind is
        # LdapLegacyDirectoryTestCase's business.
        patcher = mock.patch.object(
            ldap_service, "get_legacy_refusal", return_value=None
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_local_person_falls_back_on_the_local_strategy(self):
        app.config["LDAP_FALLBACK"] = True
        self.assertEqual(self.authenticate()["first_name"], "John")
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")

    def test_a_local_person_without_a_fallback(self):
        app.config["LDAP_FALLBACK"] = False
        self.assertRaises(UserCantConnectDueToNoFallback, self.authenticate)

    def test_an_empty_password_is_a_wrong_password(self):
        """
        ldap3 refuses an empty password before sending the bind, with an
        error of its own that the login answered as a server failure.
        """
        self.person.update({"is_generated_from_ldap": True})
        with mock.patch("ldap3.Connection") as connection:
            connection.return_value.bind.side_effect = (
                LDAPPasswordIsMandatoryError(
                    "password is mandatory in simple bind"
                )
            )
            self.assertRaises(WrongPasswordException, self.authenticate, "")
        connection.assert_not_called()
        self.assertEqual(self.failed_attemps(), 1)

    def test_a_bind_the_directory_refuses_is_a_wrong_password(self):
        self.person.update({"is_generated_from_ldap": True})
        with mock.patch("ldap3.Connection") as connection:
            self.assertEqual(self.authenticate()["first_name"], "John")
            connection.side_effect = LDAPInvalidCredentialsResult()
            self.assertRaises(WrongPasswordException, self.authenticate)
        self.assertEqual(self.failed_attemps(), 1)

    def test_a_silent_directory_does_not_block_the_login(self):
        """
        A directory that accepts the connection and says nothing more.
        """
        self.person.update({"is_generated_from_ldap": True})
        self.use_timeouts(LDAP_TIMEOUT=1)
        with socket.create_server(("127.0.0.1", 0)) as server:
            with mock.patch.dict(
                app.config,
                {
                    "LDAP_HOST": "127.0.0.1",
                    "LDAP_PORT": server.getsockname()[1],
                    "LDAP_SSL": False,
                },
            ):
                self.assertRaises(LdapUnavailableException, self.authenticate)
        self.assertEqual(self.failed_attemps(), 0)

    def test_the_bind_has_timeouts(self):
        self.person.update({"is_generated_from_ldap": True})
        self.use_timeouts(LDAP_CONNECT_TIMEOUT=3, LDAP_TIMEOUT=7)
        with mock.patch("ldap3.Server") as server, mock.patch(
            "ldap3.Connection"
        ) as connection:
            self.authenticate()
        self.assertEqual(server.call_args.kwargs["connect_timeout"], 3)
        self.assertEqual(connection.call_args.kwargs["receive_timeout"], 7)

    def test_a_directory_that_does_not_answer(self):
        self.person.update({"is_generated_from_ldap": True})
        with mock.patch("ldap3.Connection") as connection:
            connection.side_effect = LDAPSocketReceiveError(
                "error receiving data: timed out"
            )
            self.assertRaises(LdapUnavailableException, self.authenticate)
        self.assertEqual(self.failed_attemps(), 0)

    def test_the_bind_uses_start_tls(self):
        """
        The legacy login shares the connection of the search-bind login:
        StartTLS and the certificate check apply to it too.
        """
        self.person.update({"is_generated_from_ldap": True})
        self.use_timeouts(
            LDAP_START_TLS=True,
            LDAP_VERIFY_CERTIFICATES=True,
            LDAP_HOST="ldap.studio.local",
        )
        with mock.patch("ldap3.Server") as server, mock.patch(
            "ldap3.Connection"
        ) as connection:
            self.authenticate()
        self.assertEqual(
            connection.call_args.kwargs["auto_bind"],
            ldap3.AUTO_BIND_TLS_BEFORE_BIND,
        )
        tls = server.call_args.kwargs["tls"]
        self.assertEqual(tls.validate, ssl.CERT_REQUIRED)
        self.assertEqual(tls.sni, "ldap.studio.local")

    def test_the_bind_builds_the_legacy_identity(self):
        self.person.update(
            {"is_generated_from_ldap": True, "desktop_login": "jdoe"}
        )
        self.use_timeouts(
            LDAP_IS_AD=False,
            LDAP_IS_AD_SIMPLE=False,
            LDAP_BASE_DN="ou=people,dc=studio,dc=local",
        )
        with mock.patch("ldap3.Connection") as connection:
            self.authenticate()
        self.assertEqual(
            connection.call_args.kwargs["user"],
            "uid=jdoe,ou=people,dc=studio,dc=local",
        )
        self.assertEqual(
            connection.call_args.kwargs["authentication"], ldap3.SIMPLE
        )

    def test_a_failed_start_tls_refuses_the_login(self):
        self.person.update({"is_generated_from_ldap": True})
        self.use_timeouts(LDAP_START_TLS=True)
        with mock.patch("ldap3.Connection") as connection:
            connection.side_effect = LDAPStartTLSError("no TLS")
            self.assertRaises(NoAuthStrategyConfigured, self.authenticate)
        self.assertEqual(self.failed_attemps(), 0)

    def use_timeouts(self, **settings):
        for key, value in settings.items():
            self.addCleanup(app.config.__setitem__, key, app.config[key])
            app.config[key] = value

    def test_an_empty_password_leaves_local_people_to_their_rules(self):
        """
        Only an account of the directory skips the bind on an empty
        password: a local person without a fallback is refused as before.
        """
        app.config["LDAP_FALLBACK"] = False
        self.assertRaises(
            UserCantConnectDueToNoFallback, self.authenticate, ""
        )


class LdapLegacyDirectoryTestCase(LdapDirectoryMixin, AuthTestCase):
    """
    The legacy login looks at the bound entry through its own connection,
    and refuses what this connection proves the sync would deactivate.
    """

    group = f"cn=Kitsu,ou=Groups,{BASE_DN}"

    def setUp(self):
        super().setUp()
        app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        self.person.update(
            {"is_generated_from_ldap": True, "desktop_login": "jdoe"}
        )
        persons_service.clear_person_cache()

    def use_directory(self, entries, **overrides):
        settings = self.directory(entries, **overrides)
        settings["LDAP_SEARCH_BIND"] = False
        for key, value in settings.items():
            self.addCleanup(app.config.__setitem__, key, app.config[key])
            app.config[key] = value

    def use_openldap(self, entries, **overrides):
        self.use_directory(
            entries, LDAP_IS_AD=False, LDAP_IS_AD_SIMPLE=False, **overrides
        )

    def jdoe(self, **attributes):
        attributes.setdefault("userPassword", "secret")
        return f"cn=jdoe,{BASE_DN}", ad_user("jdoe", **attributes)

    def openldap_jdoe(self, dn=f"uid=jdoe,{BASE_DN}", **attributes):
        entry = openldap_person("jdoe")
        entry["userPassword"] = "secret"
        entry.update(attributes)
        return dn, entry

    def kitsu_group(self):
        return self.group, {"objectClass": "group"}

    def assert_refused_and_kept(self):
        self.assertRaises(WrongUserException, self.authenticate, "secret")
        self.assertTrue(Person.get(self.person_id).active)
        self.assertEqual(self.failed_attemps(), 0)

    def assert_logs_in(self):
        self.assertEqual(self.authenticate("secret")["id"], self.person_id)

    def test_an_entry_of_the_group_logs_in(self):
        self.use_directory(
            [self.kitsu_group(), self.jdoe(memberOf=self.group)],
            LDAP_GROUP=self.group,
        )
        self.assert_logs_in()

    def test_a_wrong_password_is_still_counted(self):
        self.use_directory([self.jdoe()])
        self.assertRaises(WrongPasswordException, self.authenticate, "bad")
        self.assertEqual(self.failed_attemps(), 1)

    def test_an_entry_out_of_the_group_is_refused(self):
        self.use_directory(
            [self.kitsu_group(), self.jdoe()], LDAP_GROUP=self.group
        )
        self.assert_refused_and_kept()

    def test_an_inactive_entry_is_refused(self):
        self.use_directory([self.jdoe(userAccountControl=514)])
        self.assert_refused_and_kept()

    def test_an_excluded_account_is_refused_before_the_bind(self):
        self.use_directory([self.jdoe()], LDAP_EXCLUDED_ACCOUNTS="svc,jdoe")
        with mock.patch.object(ldap_service, "connect") as connect:
            self.assert_refused_and_kept()
        connect.assert_not_called()

    def test_an_unreadable_group_is_skipped(self):
        # As before the check: the legacy login stops only on a proof.
        self.use_directory([self.jdoe()], LDAP_GROUP=self.group)
        self.assert_logs_in()

    def test_a_group_with_unreadable_members_is_skipped(self):
        self.use_openldap(
            [self.openldap_jdoe(), (self.group, openldap_group("Kitsu", []))],
            LDAP_GROUP=self.group,
        )
        self.assert_logs_in()

    def test_a_protected_account_needs_its_password_only(self):
        """
        The sync leaves it alone, whatever the directory says: a backup
        admin must not be locked out.
        """
        self.use_directory(
            [self.kitsu_group(), self.jdoe(userAccountControl=514)],
            LDAP_GROUP=self.group,
            LDAP_EXCLUDED_ACCOUNTS="jdoe",
        )
        with mock.patch.object(config, "PROTECTED_ACCOUNTS", [self.email]):
            self.assert_logs_in()
            self.assertRaises(WrongPasswordException, self.authenticate, "bad")
        self.assertRaises(WrongUserException, self.authenticate, "secret")

    def test_an_unreadable_entry_logs_in(self):
        self.use_directory([self.jdoe()], LDAP_GROUP=self.group)
        with mock.patch.object(
            ldap_service, "read_bound_entry", return_value=None
        ):
            self.assert_logs_in()

    def test_an_openldap_entry_without_status_logs_in(self):
        _, entry = self.openldap_jdoe()
        del entry["organizationalStatus"]
        self.use_openldap([(f"uid=jdoe,{BASE_DN}", entry)])
        self.assert_logs_in()

    def test_an_openldap_entry_without_the_person_class_logs_in(self):
        self.use_openldap(
            [self.openldap_jdoe(objectClass=["account", "posixAccount"])]
        )
        self.assert_logs_in()

    def test_an_openldap_entry_marked_inactive_is_refused(self):
        self.use_openldap([self.openldap_jdoe(organizationalStatus="left")])
        self.assert_refused_and_kept()

    def test_the_group_is_checked_on_the_bound_entry(self):
        # Another entry of the same login sits in the group: it must not
        # let the bound entry in.
        other = f"uid=jdoe,ou=Other,{BASE_DN}"
        self.use_openldap(
            [
                self.openldap_jdoe(),
                self.openldap_jdoe(dn=other),
                (self.group, openldap_group("Kitsu", [other])),
            ],
            LDAP_GROUP=self.group,
        )
        self.assert_refused_and_kept()

    def test_an_openldap_member_of_the_group_logs_in(self):
        dn = f"uid=jdoe,{BASE_DN}"
        self.use_openldap(
            [
                self.openldap_jdoe(),
                (self.group, openldap_group("Kitsu", [dn])),
            ],
            LDAP_GROUP=self.group,
        )
        self.assert_logs_in()

    def test_an_ambiguous_group_stops_the_login(self):
        dn = f"uid=jdoe,{BASE_DN}"
        self.use_openldap(
            [
                self.openldap_jdoe(),
                (self.group, openldap_group("Kitsu", [dn])),
                (f"cn=Kitsu,{BASE_DN}", openldap_group("Kitsu", [dn])),
            ],
            LDAP_GROUP="Kitsu",
        )
        self.assertRaises(
            LdapAmbiguousGroupException, self.authenticate, "secret"
        )


class LdapSearchBindTestCase(LdapDirectoryMixin, AuthTestCase):
    """
    The login of a directory user found by a search under the base DN,
    then checked by a bind with the found entry.
    """

    def setUp(self):
        super().setUp()
        app.config["AUTH_STRATEGY"] = "auth_remote_ldap"
        self.use_settings(LDAP_SEARCH_BIND=True)

    def use_settings(self, **settings):
        for key, value in settings.items():
            self.addCleanup(app.config.__setitem__, key, app.config[key])
            app.config[key] = value

    def use_directory(self, entries, **overrides):
        settings = self.directory(entries, **overrides)
        settings["LDAP_SEARCH_BIND"] = app.config["LDAP_SEARCH_BIND"]
        self.use_settings(**settings)
        return settings

    def jdoe(self, dn=f"cn=jdoe,cn=Users,{BASE_DN}", **attributes):
        attributes.setdefault("userPassword", "secret")
        return dn, ad_user("jdoe", **attributes)

    def ldap_person(self, **kwargs):
        kwargs.setdefault("desktop_login", "jdoe")
        return persons_service.create_person(
            "jdoe@studio.local",
            b"default",
            "Given",
            "Jdoe",
            is_generated_from_ldap=True,
            **kwargs,
        )

    def login(self, identifier, password="secret"):
        return auth_service.check_auth(app, identifier, password)

    def test_first_login_creates_the_person(self):
        self.use_directory(
            [self.jdoe(dn=f"cn=jdoe,ou=Paris,ou=Staff,{BASE_DN}")]
        )
        person = self.login("jdoe")
        self.assertEqual(person["desktop_login"], "jdoe")
        self.assertNotIn("password", person)
        created = Person.get_by(desktop_login="jdoe")
        self.assertIsNotNone(created)
        self.assertTrue(created.is_generated_from_ldap)
        self.assertEqual(str(created.id), person["id"])

    def test_email_login_is_case_insensitive(self):
        self.use_directory([self.jdoe(mail="john.doe@studio.com")])
        first = self.login("john.doe@studio.com")
        second = self.login("John.Doe@Studio.com")
        self.assertEqual(first["id"], second["id"])

    def test_not_in_group_deactivates(self):
        group = f"cn=Kitsu,ou=Groups,{BASE_DN}"
        self.use_directory(
            [(group, {"objectClass": "group"}), self.jdoe()],
            LDAP_GROUP=group,
        )
        person = self.ldap_person()
        self.assertRaises(WrongUserException, self.login, "jdoe")
        self.assertFalse(Person.get(person["id"]).active)

    def test_missing_group_deactivates_nobody(self):
        self.use_directory(
            [self.jdoe()], LDAP_GROUP=f"cn=Missing,ou=Groups,{BASE_DN}"
        )
        person = self.ldap_person()
        self.assertRaises(LdapGroupNotFoundException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_unreadable_group_members_change_nobody(self):
        """
        The service account finds the group but cannot read its members,
        for LDAP_GROUP then for a role group.
        """
        group = f"cn=Kitsu,ou=Groups,{BASE_DN}"
        person = self.ldap_person(role="admin")
        jdoe = {**openldap_person("jdoe"), "userPassword": "secret"}
        for setting in ["LDAP_GROUP", "LDAP_ADMIN_GROUP"]:
            for nested in [False, True]:
                with self.subTest(setting=setting, nested=nested):
                    self.use_directory(
                        [
                            (f"uid=jdoe,ou=People,{BASE_DN}", jdoe),
                            (group, openldap_group("Kitsu", [])),
                        ],
                        **{
                            "LDAP_IS_AD_SIMPLE": False,
                            "LDAP_NESTED_GROUPS": nested,
                            "LDAP_GROUP": "",
                            "LDAP_ADMIN_GROUP": "",
                            setting: group,
                        },
                    )
                    self.assertRaises(
                        LdapUnreadableGroupException, self.login, "jdoe"
                    )
                    stored = Person.get(person["id"])
                    self.assertTrue(stored.active)
                    self.assertEqual(stored.role.code, "admin")

    def test_unreachable_directory_deactivates_nobody(self):
        self.use_directory([self.jdoe()])
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service,
            "open_service_connection",
            side_effect=LDAPSocketOpenError("unreachable"),
        ):
            self.assertRaises(LdapUnavailableException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_ambiguous_result_deactivates_nobody(self):
        self.use_directory(
            [
                self.jdoe(),
                self.jdoe(dn=f"cn=jdoe2,ou=Paris,{BASE_DN}", cn="jdoe2"),
            ]
        )
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service,
            "find_user_entry",
            side_effect=LdapAmbiguousUserException("two"),
        ):
            self.assertRaises(WrongUserException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_ambiguous_directory_deactivates_nobody(self):
        self.use_directory(
            [
                self.jdoe(mail="shared@studio.com"),
                self.jdoe(
                    dn=f"cn=jdoe2,ou=Paris,{BASE_DN}",
                    mail="shared@studio.com",
                    cn="jdoe2",
                ),
            ]
        )
        person = self.ldap_person()
        self.assertRaises(WrongUserException, self.login, "shared@studio.com")
        self.assertTrue(Person.get(person["id"]).active)

    def test_search_error_deactivates_nobody(self):
        self.use_directory([self.jdoe()])
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service,
            "search_entries",
            side_effect=LDAPSocketOpenError("lost"),
        ):
            self.assertRaises(LdapUnavailableException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_user_limit_reached_creates_nobody(self):
        self.use_directory([self.jdoe()])
        count = Person.query.count()
        with mock.patch.object(
            persons_service, "is_user_limit_reached", return_value=True
        ):
            self.assertRaises(IsUserLimitReachedException, self.login, "jdoe")
        self.assertEqual(Person.query.count(), count)

    def test_service_account_bind_failure(self):
        self.use_directory([self.jdoe()], LDAP_PASSWORD="wrong")
        person = self.ldap_person()
        with self.assertLogs(app.logger, "ERROR") as logs:
            self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")
        self.assertIn("service account bind failed", "".join(logs.output))
        self.assertNotIn("wrong", "".join(logs.output))
        self.assertTrue(Person.get(person["id"]).active)
        with mock.patch.object(
            ldap_service,
            "open_service_connection",
            side_effect=LDAPInvalidCredentialsResult("bad"),
        ):
            self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_email_collision_with_a_local_account(self):
        self.use_directory([self.jdoe(mail="taken@studio.local")])
        person = self.ldap_person(ldap_uid="{old}")
        local = persons_service.create_person(
            "taken@studio.local", b"x", "Local", "Account"
        )
        with self.assertLogs(app.logger, "ERROR"):
            self.assertRaises(WrongUserException, self.login, "jdoe")
        self.assertEqual(Person.get(person["id"]).email, "jdoe@studio.local")
        self.assertEqual(Person.get(local["id"]).email, "taken@studio.local")
        self.assertEqual(Person.get(local["id"]).first_name, "Local")

    def test_wrong_password_counted_once(self):
        self.use_directory([self.jdoe()])
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service, "connect", wraps=ldap_service.connect
        ) as connect:
            self.assertRaises(
                WrongPasswordException, self.login, "jdoe", "wrong"
            )
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(Person.get(person["id"]).login_failed_attemps, 1)

    def test_wrong_password_of_an_unknown_person(self):
        self.use_directory([self.jdoe()])
        self.assertRaises(WrongPasswordException, self.login, "jdoe", "x")
        self.assertIsNone(Person.get_by(desktop_login="jdoe"))

    def directory_keys(self):
        return [
            key
            for key in auth_tokens_store.keys()
            if key.startswith("ldap-login-failed:")
        ]

    def test_unknown_person_locked_out_after_failed_logins(self):
        """
        A directory user new to Zou has no person row: the failures are
        counted in the store, by entry, whatever identifier is typed.
        """
        self.use_directory([self.jdoe()])
        for identifier in ["jdoe", "jdoe@studio.local"] * 2 + ["jdoe"]:
            self.assertRaises(
                WrongPasswordException, self.login, identifier, "wrong"
            )
        with mock.patch.object(
            ldap_service, "check_user_password"
        ) as check_user_password:
            self.assertRaises(TooManyLoginFailedAttempts, self.login, "jdoe")
        check_user_password.assert_not_called()
        self.assertIsNone(Person.get_by(desktop_login="jdoe"))
        (key,) = self.directory_keys()
        ttl = auth_tokens_store.revoked_tokens_store.ttl(key)
        self.assertTrue(
            0 < ttl <= auth_service.LOGIN_LOCKOUT_DELAY.total_seconds()
        )

    def test_unknown_person_lockout_ends_with_the_counter(self):
        self.use_directory([self.jdoe()])
        for _ in range(auth_service.MAX_LOGIN_FAILED_ATTEMPS):
            self.assertRaises(
                WrongPasswordException, self.login, "jdoe", "wrong"
            )
        self.assertRaises(TooManyLoginFailedAttempts, self.login, "jdoe")
        for key in self.directory_keys():
            auth_tokens_store.delete(key)
        self.assertEqual(self.login("jdoe")["desktop_login"], "jdoe")

    def test_unknown_person_counter_cleared_on_success(self):
        self.use_directory([self.jdoe()])
        self.assertRaises(WrongPasswordException, self.login, "jdoe", "x")
        self.assertEqual(len(self.directory_keys()), 1)
        logged = self.login("jdoe")
        self.assertEqual(self.directory_keys(), [])
        self.assertEqual(Person.get(logged["id"]).login_failed_attemps, 0)

    def test_known_person_failures_stay_in_the_database(self):
        self.use_directory([self.jdoe()])
        self.ldap_person()
        self.assertRaises(WrongPasswordException, self.login, "jdoe", "x")
        self.assertEqual(self.directory_keys(), [])

    def test_entry_without_login_is_refused(self):
        """
        Found by email, an entry without a login attribute is refused
        before the password, as the sync skips it.
        """
        self.use_directory(
            [self.jdoe()], LDAP_LOGIN_ATTRIBUTE="sAMAccountName"
        )
        with mock.patch.object(
            ldap_service, "check_user_password"
        ) as check_user_password:
            self.assertRaises(
                WrongUserException, self.login, "jdoe@studio.local"
            )
        check_user_password.assert_not_called()
        self.assertIsNone(Person.get_by(email="jdoe@studio.local"))

    def test_wrong_login_attribute_deactivates_nobody(self):
        """
        The entry is found, so the person is not gone: LDAP_LOGIN_ATTRIBUTE
        is wrong, uid on Active Directory for example.
        """
        self.use_directory([self.jdoe()], LDAP_LOGIN_ATTRIBUTE="uid")
        person = self.ldap_person()
        self.assertRaises(WrongUserException, self.login, "jdoe@studio.local")
        self.assertTrue(Person.get(person["id"]).active)

    def test_entry_without_account_control_deactivates_nobody(self):
        dn, attributes = self.jdoe()
        del attributes["userAccountControl"]
        self.use_directory([(dn, attributes)])
        person = self.ldap_person()
        self.assertRaises(WrongUserException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_unknown_identifier(self):
        self.use_directory([self.jdoe()])
        self.assertRaises(WrongUserException, self.login, "nobody")

    def test_local_account_conflict(self):
        self.use_directory([self.jdoe()])
        local = persons_service.create_person(
            "jdoe@studio.local", b"x", "Local", "Account"
        )
        with self.assertLogs(app.logger, "ERROR") as logs:
            self.assertRaises(WrongUserException, self.login, "jdoe")
        self.assertIn(local["id"], "".join(logs.output))
        person = Person.get(local["id"])
        self.assertFalse(person.is_generated_from_ldap)
        self.assertIsNone(person.ldap_uid)
        self.assertEqual(person.first_name, "Local")

    def test_excluded_account_deactivated_without_a_bind(self):
        self.use_directory([self.jdoe()], LDAP_EXCLUDED_ACCOUNTS="jdoe")
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service, "check_user_password"
        ) as check_user_password:
            self.assertRaises(WrongUserException, self.login, "jdoe")
        check_user_password.assert_not_called()
        self.assertFalse(Person.get(person["id"]).active)

    def test_disabled_in_directory_deactivated_without_a_bind(self):
        """
        Active Directory refuses the bind of a disabled account, so the
        state comes from the entry, before the password.
        """
        self.use_directory([self.jdoe(userAccountControl=514)])
        person = self.ldap_person()
        with mock.patch.object(
            ldap_service, "check_user_password"
        ) as check_user_password:
            self.assertRaises(WrongUserException, self.login, "jdoe", "wrong")
        check_user_password.assert_not_called()
        stored = Person.get(person["id"])
        self.assertFalse(stored.active)
        self.assertEqual(stored.login_failed_attemps or 0, 0)

    def test_local_person_keeps_the_legacy_path(self):
        self.use_settings(LDAP_FALLBACK=True)
        with mock.patch.object(
            ldap_service, "open_service_connection"
        ) as open_service_connection:
            self.assertEqual(self.authenticate()["first_name"], "John")
        open_service_connection.assert_not_called()

    def test_no_service_account(self):
        self.use_directory([self.jdoe()], LDAP_USER="")
        self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")

    def test_first_login_with_custom_login_attribute(self):
        self.use_directory(
            [
                self.jdoe(
                    dn=f"cn=John Doe,cn=Users,{BASE_DN}",
                    cn="John Doe",
                    sAMAccountName="jdoe",
                )
            ],
            LDAP_LOGIN_ATTRIBUTE="sAMAccountName",
        )
        person = self.login("jdoe")
        self.assertEqual(person["desktop_login"], "jdoe")

    def test_unknown_mapped_attribute(self):
        self.use_directory(
            [self.jdoe()], LDAP_FIRST_NAME_ATTRIBUTE="notAnAttribute"
        )
        self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")

    def test_invalid_login_attribute(self):
        self.use_directory([self.jdoe()], LDAP_LOGIN_ATTRIBUTE="a b")
        self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")

    def role_settings(self):
        admins = f"cn=Admins,ou=Groups,{BASE_DN}"
        return admins, {"LDAP_ADMIN_GROUP": admins}

    def test_first_login_takes_role_from_group(self):
        admins, settings = self.role_settings()
        self.use_directory(
            [(admins, {"objectClass": "group"}), self.jdoe(memberOf=admins)],
            **settings,
        )
        person = self.login("jdoe")
        self.assertEqual(person["role"], "admin")

    def test_login_demotes_person_out_of_role_group(self):
        admins, settings = self.role_settings()
        person = self.ldap_person(role="admin")
        self.use_directory(
            [(admins, {"objectClass": "group"}), self.jdoe()], **settings
        )
        self.login("jdoe")
        self.assertEqual(Person.get(person["id"]).role.code, "user")

    def test_login_role_group_missing(self):
        person = self.ldap_person(role="admin")
        self.use_directory(
            [self.jdoe()],
            LDAP_ADMIN_GROUP=f"cn=Missing,ou=Groups,{BASE_DN}",
        )
        self.assertRaises(LdapGroupNotFoundException, self.login, "jdoe")
        self.assertEqual(Person.get(person["id"]).role.code, "admin")

    def test_no_service_password(self):
        person = self.ldap_person()
        self.use_directory([self.jdoe()], LDAP_PASSWORD="")
        self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_start_tls_failure(self):
        person = self.ldap_person()
        self.use_directory([self.jdoe()])
        with mock.patch.object(
            ldap_service,
            "open_service_connection",
            side_effect=ldap3.core.exceptions.LDAPStartTLSError("refused"),
        ):
            self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_directory_timeout(self):
        person = self.ldap_person()
        self.use_directory([self.jdoe()])
        with mock.patch.object(
            ldap_service,
            "find_user_entry",
            side_effect=LDAPSocketReceiveError(
                "error receiving data: timed out"
            ),
        ):
            self.assertRaises(LdapUnavailableException, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def test_missing_ca_file(self):
        self.use_directory(
            [self.jdoe()],
            LDAP_VERIFY_CERTIFICATES=True,
            LDAP_CA_FILE="/nonexistent/ca.pem",
        )
        with mock.patch.object(
            ldap_service,
            "get_server",
            side_effect=lambda settings, **kwargs: ldap3.Server(
                "mock", tls=ldap_service.get_tls(settings)
            ),
        ):
            self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")

    def test_invalid_user_filter(self):
        person = self.ldap_person()
        self.use_directory([self.jdoe()], LDAP_USER_FILTER="(objectClass=")
        self.assertRaises(NoAuthStrategyConfigured, self.login, "jdoe")
        self.assertTrue(Person.get(person["id"]).active)

    def lock(self, person_id):
        auth_service.update_login_failed_attempts(
            person_id,
            auth_service.MAX_LOGIN_FAILED_ATTEMPS,
            date_helpers.get_utc_now_datetime(),
        )

    def test_locked_person_cannot_log_in_by_upn(self):
        self.use_directory([self.jdoe(userPrincipalName="jdoe@corp.local")])
        person = self.ldap_person()
        self.lock(person["id"])
        self.assertRaises(
            TooManyLoginFailedAttempts, self.login, "jdoe@corp.local"
        )

    def test_wrong_password_by_upn_counted_on_the_person(self):
        self.use_directory([self.jdoe(userPrincipalName="jdoe@corp.local")])
        person = self.ldap_person()
        self.assertRaises(
            WrongPasswordException, self.login, "jdoe@corp.local", "wrong"
        )
        self.assertEqual(Person.get(person["id"]).login_failed_attemps, 1)

    def test_failed_count_reset_after_a_login_by_upn(self):
        self.use_directory([self.jdoe(userPrincipalName="jdoe@corp.local")])
        person = self.ldap_person()
        auth_service.update_login_failed_attempts(person["id"], 2)
        self.assertEqual(self.login("jdoe@corp.local")["id"], person["id"])
        self.assertEqual(Person.get(person["id"]).login_failed_attemps, 0)

    def test_generated_email_without_mail_attribute_is_not_deactivated(self):
        dn, attributes = self.jdoe()
        del attributes["mail"]
        self.use_directory([(dn, attributes)])
        person = self.ldap_person(ldap_uid="{stale-uid}")
        logged = self.login("jdoe@studio.local")
        self.assertEqual(logged["id"], person["id"])
        self.assertTrue(Person.get(person["id"]).active)

    def test_protected_ldap_account_left_intact(self):
        self.use_directory([self.jdoe(givenName="Directory")])
        person = self.ldap_person()
        with mock.patch.object(
            config, "PROTECTED_ACCOUNTS", ["jdoe@studio.local"]
        ), mock.patch.object(
            ldap_service, "open_service_connection"
        ) as open_service_connection, mock.patch(
            "ldap3.Connection"
        ), mock.patch.object(
            ldap_service, "get_legacy_refusal", return_value=None
        ):
            self.assertEqual(self.login("jdoe")["id"], person["id"])
        open_service_connection.assert_not_called()
        stored = Person.get(person["id"])
        self.assertEqual(stored.first_name, "Given")
        self.assertIsNone(stored.ldap_uid)
        self.assertTrue(stored.active)

    def test_flag_off_keeps_legacy_path(self):
        app.config["LDAP_SEARCH_BIND"] = False
        with mock.patch.object(
            ldap_service, "open_service_connection"
        ) as open_service_connection:
            self.assertRaises(WrongUserException, self.login, "nobody")
        open_service_connection.assert_not_called()


class LoginLockoutTestCase(AuthTestCase):
    """
    The burst of wrong passwords that shuts an account, and what reopens
    it.
    """

    def lock(self):
        """
        Put the account at the ceiling, as a burst of wrong passwords
        would.
        """
        auth_service.update_login_failed_attempts(
            self.person_id,
            auth_service.MAX_LOGIN_FAILED_ATTEMPS,
            date_helpers.get_utc_now_datetime(),
        )

    def test_a_wrong_password_counts(self):
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.assertEqual(self.failed_attemps(), 1)
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.assertEqual(self.failed_attemps(), 2)

    def test_wrong_passwords_in_parallel_all_count(self):
        """
        Each wrong password increments the stored count in the database,
        so concurrent failures all count.
        """
        read_count = auth_service.check_login_failed_attempts

        def read_then_two_failures_land(person):
            count = read_count(person)
            Person.query.filter(Person.id == self.person_id).update(
                {"login_failed_attemps": count + 2},
                synchronize_session=False,
            )
            return count

        with mock.patch.object(
            auth_service,
            "check_login_failed_attempts",
            side_effect=read_then_two_failures_land,
        ):
            self.assertRaises(
                WrongPasswordException, self.authenticate, "wrong"
            )
        self.assertEqual(self.failed_attemps(), 3)

    def test_a_count_left_empty_starts_from_zero(self):
        Person.query.filter(Person.id == self.person_id).update(
            {"login_failed_attemps": None}, synchronize_session=False
        )
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.assertEqual(self.failed_attemps(), 1)

    def test_a_right_password_clears_the_count(self):
        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.authenticate()
        self.assertEqual(self.failed_attemps(), 0)

    def test_a_burst_shuts_the_account(self):
        self.lock()
        persons_service.clear_person_cache()
        # Even with the right password: that is the whole point.
        self.assertRaises(TooManyLoginFailedAttempts, self.authenticate)

    def test_the_lockout_reads_the_row_not_the_session_copy(self):
        """
        The lockout reads the failed login count from the database row,
        not from the person object the request holds.
        """
        cached = Person.get(self.person_id)
        db.session.refresh(cached)
        db.session.expunge(cached)
        self.lock()
        persons_service.clear_person_cache()
        # The request holds it as the current user until it ends.
        identity = db.session.merge(cached, load=False)
        self.assertEqual(identity.login_failed_attemps, 0)
        self.assertRaises(TooManyLoginFailedAttempts, self.authenticate)

    def test_an_elapsed_window_reopens_the_account(self):
        """
        Leaving the counter at its ceiling meant one wrong password
        re-locked the account for another minute, so anyone knowing an
        address could hold it shut at one request a minute, the owner
        included. Rearming costs a fresh burst.
        """
        auth_service.update_login_failed_attempts(
            self.person_id,
            auth_service.MAX_LOGIN_FAILED_ATTEMPS,
            date_helpers.get_utc_now_datetime()
            - auth_service.LOGIN_LOCKOUT_DELAY
            - datetime.timedelta(seconds=1),
        )
        persons_service.clear_person_cache()

        self.authenticate()

        self.assertEqual(self.failed_attemps(), 0)

    def test_an_elapsed_window_closes_the_burst(self):
        """
        The window has to clear the burst, not merely let one request
        through. Left at its ceiling, the next wrong password shuts the
        account for another minute, so anyone knowing an address holds it
        closed at one request a minute.
        """
        auth_service.update_login_failed_attempts(
            self.person_id,
            auth_service.MAX_LOGIN_FAILED_ATTEMPS,
            date_helpers.get_utc_now_datetime()
            - auth_service.LOGIN_LOCKOUT_DELAY
            - datetime.timedelta(seconds=1),
        )
        persons_service.clear_person_cache()

        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")

        self.assertEqual(
            self.failed_attemps(), auth_service.LOGIN_LOCKOUT_STEP + 1
        )
        self.authenticate()
        self.assertEqual(self.failed_attemps(), 0)

    def test_each_lockout_is_longer_until_a_login(self):
        """
        With the same minute each time, a script tried five passwords a
        minute without end.
        """
        self.assertEqual(
            [
                auth_service.get_login_lockout_delay(nb_lockouts)
                for nb_lockouts in range(6)
            ],
            [
                datetime.timedelta(minutes=minutes)
                for minutes in (1, 2, 4, 8, 15, 15)
            ],
        )
        second_lockout = (
            auth_service.LOGIN_LOCKOUT_STEP
            + auth_service.MAX_LOGIN_FAILED_ATTEMPS
        )
        now = date_helpers.get_utc_now_datetime()
        auth_service.update_login_failed_attempts(
            self.person_id,
            second_lockout,
            now - datetime.timedelta(seconds=90),
        )
        self.assertRaises(TooManyLoginFailedAttempts, self.authenticate)
        auth_service.update_login_failed_attempts(
            self.person_id,
            second_lockout,
            now - datetime.timedelta(seconds=125),
        )
        self.authenticate()
        self.assertEqual(self.failed_attemps(), 0)

    def test_a_ceiling_without_a_date_reopens_the_account(self):
        """
        The rows that predate the date column carry a count and no date.
        """
        auth_service.update_login_failed_attempts(
            self.person_id, auth_service.MAX_LOGIN_FAILED_ATTEMPS
        )
        Person.get(self.person_id).update({"last_login_failed": None})
        persons_service.clear_person_cache()

        self.authenticate()

        self.assertEqual(self.failed_attemps(), 0)

    def test_update_login_failed_attemps_keeps_the_date_when_none_is_given(
        self,
    ):
        moment = date_helpers.get_utc_now_datetime()
        auth_service.update_login_failed_attempts(self.person_id, 3, moment)
        auth_service.update_login_failed_attempts(self.person_id, 0)
        self.assertIsNotNone(Person.get(self.person_id).last_login_failed)

    def test_the_count_keeps_updated_at(self):
        """
        Kitsu versions the avatar URL with updated_at: the failed login
        counter leaves it alone.
        """
        last_edit = datetime.datetime(2021, 1, 1, 12, 0)
        Person.query.filter(Person.id == self.person_id).update(
            {"updated_at": last_edit}
        )

        self.assertRaises(WrongPasswordException, self.authenticate, "wrong")
        self.assertEqual(self.failed_attemps(), 1)
        self.authenticate()
        self.assertEqual(self.failed_attemps(), 0)
        # The end of a lockout window clears the count through its own call.
        auth_service.update_login_failed_attempts(
            self.person_id,
            auth_service.MAX_LOGIN_FAILED_ATTEMPS,
            date_helpers.get_utc_now_datetime()
            - auth_service.LOGIN_LOCKOUT_DELAY
            - datetime.timedelta(seconds=1),
        )
        persons_service.clear_person_cache()
        self.authenticate()
        self.assertEqual(self.failed_attemps(), 0)

        self.assertEqual(
            Person.query.with_entities(Person.updated_at)
            .filter(Person.id == self.person_id)
            .scalar(),
            last_edit,
        )


class TwoFactorMethodTestCase(AuthTestCase):
    """
    Which methods a person can authenticate with, and what enabling or
    disabling one does to the preferred one and to the recovery codes.
    """

    def enable(self, *methods, preferred=None):
        self.person.update(
            {
                **{f"{method}_enabled": True for method in methods},
                "preferred_two_factor_authentication": preferred or methods[0],
                "otp_recovery_codes": [b"a-code"],
            }
        )
        persons_service.clear_person_cache()
        return self.person

    def test_person_two_factor_authentication_enabled(self):
        self.assertFalse(
            auth_service.person_two_factor_authentication_enabled_raw(
                self.person
            )
        )
        self.enable("email_otp")
        self.assertTrue(
            auth_service.person_two_factor_authentication_enabled_raw(
                self.person
            )
        )
        self.assertTrue(
            auth_service.person_two_factor_authentication_enabled(
                self.person.serialize()
            )
        )

    def test_get_two_factor_authentication_enabled(self):
        """
        A recovery code always works, whatever else is enabled.
        """
        self.assertEqual(
            auth_service.get_two_factor_authentication_enabled(
                self.person.serialize()
            ),
            ["recovery_code"],
        )
        self.enable("totp", "fido")
        self.assertEqual(
            auth_service.get_two_factor_authentication_enabled(
                self.person.serialize()
            ),
            ["recovery_code", "totp", "fido"],
        )

    def test_enabling_a_method_issues_the_recovery_codes_once(self):
        codes = auth_service._enable_two_factor_method(self.person, "totp")
        self.assertEqual(len(codes), 16)
        self.assertEqual(len(self.person.otp_recovery_codes), 16)
        self.assertNotIn(codes[0].encode(), self.person.otp_recovery_codes)
        self.assertEqual(
            self.person.preferred_two_factor_authentication, "totp"
        )

        stored = list(self.person.otp_recovery_codes)
        again = auth_service._enable_two_factor_method(self.person, "fido")
        self.assertIsNone(again)
        self.assertEqual(self.person.otp_recovery_codes, stored)
        # The first method enabled stays the preferred one.
        self.assertEqual(
            self.person.preferred_two_factor_authentication, "totp"
        )

    def test_disabling_the_preferred_method_falls_back(self):
        """
        The fallback order is fixed, and only an enabled method is picked.
        """
        self.enable("totp", "email_otp", preferred="totp")
        self.person.totp_enabled = False

        auth_service._disable_two_factor_method(self.person, "totp")

        self.assertEqual(
            self.person.preferred_two_factor_authentication, "email_otp"
        )

    def test_disabling_another_method_leaves_the_preferred_one(self):
        """
        Disabling a method that was not the preferred one changes nothing.
        The fallback order would have picked fido here, so a fallback that
        runs whatever was disabled shows up.
        """
        self.enable("totp", "email_otp", "fido", preferred="email_otp")
        self.person.totp_enabled = False

        auth_service._disable_two_factor_method(self.person, "totp")

        self.assertEqual(
            self.person.preferred_two_factor_authentication, "email_otp"
        )

    def test_disabling_the_last_method_drops_the_recovery_codes(self):
        self.enable("totp")
        self.person.totp_enabled = False

        auth_service._disable_two_factor_method(self.person, "totp")

        self.assertIsNone(self.person.preferred_two_factor_authentication)
        self.assertIsNone(self.person.otp_recovery_codes)

    def test_unregister_fido_keeps_it_preferred_while_a_key_remains(self):
        """
        Removing one key of two leaves FIDO on, so it stays the preferred
        method: only the last key falls back to another method.
        """
        self.enable("fido", "totp")
        self.person.update(
            {
                "fido_credentials": [
                    {"device_name": "security-key"},
                    {"device_name": "backup-key"},
                ]
            }
        )

        auth_service.unregister_fido(self.person_id, "security-key")

        person = Person.get(self.person_id)
        self.assertTrue(person.fido_enabled)
        self.assertEqual(person.preferred_two_factor_authentication, "fido")
        self.assertEqual(
            [key["device_name"] for key in person.fido_credentials],
            ["backup-key"],
        )

        auth_service.unregister_fido(self.person_id, "backup-key")

        person = Person.get(self.person_id)
        self.assertFalse(person.fido_enabled)
        self.assertEqual(person.preferred_two_factor_authentication, "totp")

    def test_unregister_fido_of_an_unknown_key_changes_nothing(self):
        self.enable("fido", "totp")
        self.person.update(
            {"fido_credentials": [{"device_name": "security-key"}]}
        )

        auth_service.unregister_fido(self.person_id, "lost-key")

        person = Person.get(self.person_id)
        self.assertTrue(person.fido_enabled)
        self.assertEqual(person.preferred_two_factor_authentication, "fido")
        self.assertEqual(len(person.fido_credentials), 1)

    def test_get_fido_credential_ids(self):
        """
        A stored length rebuilds the exact ID, even one made of zero bytes
        only. Without it, the stored number gets its shortest byte form and
        the forms with one or two leading zero bytes.
        """
        self.assertEqual(
            auth_service.get_fido_credential_ids(
                {"credential_id": 0, "credential_id_length": 16}
            ),
            [b"\x00" * 16],
        )
        self.assertEqual(
            auth_service.get_fido_credential_ids({"credential_id": 0x0102}),
            [b"\x01\x02", b"\x00\x01\x02", b"\x00\x00\x01\x02"],
        )

    def test_disable_two_factor_authentication_for_person(self):
        """
        The admin escape hatch: it turns every method off at once, for a
        user who lost the device they were enrolled with.
        """
        self.assertRaises(
            TwoFactorAuthenticationNotEnabledException,
            auth_service.disable_two_factor_authentication_for_person,
            self.person_id,
        )

        self.enable("totp")
        self.person.update({"totp_secret": "a-secret"})

        auth_service.disable_two_factor_authentication_for_person(
            self.person_id
        )

        person = Person.get(self.person_id)
        self.assertFalse(
            auth_service.person_two_factor_authentication_enabled_raw(person)
        )
        self.assertIsNone(person.totp_secret)
        self.assertIsNone(person.otp_recovery_codes)
        self.assertIsNone(person.preferred_two_factor_authentication)

    def test_disable_two_factor_authentication_for_person_tells_it(self):
        """
        The other open sessions of the person reload it: their profile
        stops showing the methods turned off. A refused call tells nothing.
        """
        events = self.capture_events("person:update")
        self.assertRaises(
            TwoFactorAuthenticationNotEnabledException,
            auth_service.disable_two_factor_authentication_for_person,
            self.person_id,
        )
        self.assertEqual(events, [])

        self.enable("totp")
        auth_service.disable_two_factor_authentication_for_person(
            self.person_id
        )

        self.assertEqual(
            [event["person_id"] for event in events], [str(self.person_id)]
        )

    def test_is_user_exempt_from_2fa(self):
        self.addCleanup(
            app.config.__setitem__,
            "TWO_FA_EXEMPT_USERS",
            app.config.get("TWO_FA_EXEMPT_USERS", []),
        )
        app.config["TWO_FA_EXEMPT_USERS"] = [self.email]
        self.assertTrue(
            auth_service.is_user_exempt_from_2fa(self.person.serialize(), app)
        )
        self.assertFalse(
            auth_service.is_user_exempt_from_2fa({"email": "other"}, app)
        )


class TwoFactorCheckTestCase(AuthTestCase):
    """
    Which of the submitted second factors is read, and what a recovery
    code costs.
    """

    def test_a_second_factor_is_required_when_one_is_enabled(self):
        self.person.update(
            {"totp_enabled": True, "otp_recovery_codes": [b"a-code"]}
        )
        persons_service.clear_person_cache()
        with self.assertRaises(MissingOTPException):
            self.authenticate()

    def test_the_missing_factor_names_what_would_be_accepted(self):
        self.person.update(
            {
                "totp_enabled": True,
                "preferred_two_factor_authentication": "totp",
                "otp_recovery_codes": [b"a-code"],
            }
        )
        with self.assertRaises(MissingOTPException) as raised:
            auth_service.check_two_factor_authentication(
                self.person.serialize()
            )
        self.assertEqual(
            raised.exception.args,
            ("totp", ["recovery_code", "totp"]),
        )

    def test_a_second_factor_that_is_not_enabled_is_not_read(self):
        """
        Submitting a code for a method the person never enrolled in must
        not be taken for the enabled one, in either direction: the
        enrolled method decides, never the code that arrived.
        """
        self.person.update({"totp_enabled": True})
        with self.assertRaises(MissingOTPException):
            auth_service.check_two_factor_authentication(
                self.person.serialize(), email_otp="123456"
            )

        self.person.update({"totp_enabled": False, "email_otp_enabled": True})
        with self.assertRaises(MissingOTPException):
            auth_service.check_two_factor_authentication(
                self.person.serialize(), totp="123456"
            )

    def test_a_recovery_code_is_accepted_once(self):
        codes = auth_service.generate_recovery_codes()
        self.person.update(
            {
                "totp_enabled": True,
                "otp_recovery_codes": auth_service.hash_recovery_codes(codes),
            }
        )

        self.assertTrue(
            auth_service.check_two_factor_authentication(
                self.person.serialize(), recovery_code=codes[0]
            )
        )
        self.assertEqual(
            len(Person.get(self.person_id).otp_recovery_codes), 15
        )
        self.assertFalse(
            auth_service.check_recovery_code(
                Person.get(self.person_id).serialize(), codes[0]
            )
        )

    def test_a_recovery_code_used_by_another_login_is_refused(self):
        codes = auth_service.generate_recovery_codes()
        self.person.update(
            {"otp_recovery_codes": auth_service.hash_recovery_codes(codes)}
        )
        # Both logins read the person before one of them uses the code.
        person = self.person.serialize()
        self.assertTrue(auth_service.check_recovery_code(person, codes[0]))
        self.assertFalse(auth_service.check_recovery_code(person, codes[0]))

    def test_a_recovery_code_typed_in_lowercase_is_accepted(self):
        # A phone keyboard capitalizes only the first letter typed.
        self.person.update(
            {
                "totp_enabled": True,
                "otp_recovery_codes": auth_service.hash_recovery_codes(
                    ["K7PZ2QW9AB"]
                ),
            }
        )

        self.assertTrue(
            auth_service.check_recovery_code(
                self.person.serialize(), " K7pz2qw9ab "
            )
        )
        self.assertEqual(Person.get(self.person_id).otp_recovery_codes, [])

    def test_a_totp_typed_with_spaces_is_accepted(self):
        # Authenticator apps show the code in two groups of digits.
        secret = pyotp.random_base32()
        self.person.update({"totp_enabled": True, "totp_secret": secret})
        code = pyotp.TOTP(secret).now()

        for typed in (f"{code[:3]} {code[3:]}", f" {code}\t"):
            self.assertTrue(
                auth_service.check_totp(
                    self.person.serialize(), typed, consume=False
                )
            )
        self.assertFalse(
            auth_service.check_totp(self.person.serialize(), "  ")
        )

    def test_a_totp_works_one_time_only(self):
        secret = pyotp.random_base32()
        self.person.update({"totp_enabled": True, "totp_secret": secret})
        person = self.person.serialize()
        code = pyotp.TOTP(secret).now()

        self.assertTrue(auth_service.check_totp(person, code))
        self.assertFalse(auth_service.check_totp(person, f" {code}"))

    def test_a_recovery_code_typed_with_spaces_is_accepted(self):
        self.person.update(
            {
                "totp_enabled": True,
                "otp_recovery_codes": auth_service.hash_recovery_codes(
                    ["K7PZ2QW9AB"]
                ),
            }
        )

        self.assertTrue(
            auth_service.check_recovery_code(
                self.person.serialize(), "K7PZ2 QW9AB"
            )
        )

    def test_an_email_otp_typed_with_spaces_is_accepted(self):
        secret = pyotp.random_base32()
        self.person.update(
            {"email_otp_enabled": True, "email_otp_secret": secret}
        )
        auth_tokens_store.add(f"email-otp-count-{self.email}", 42, ttl=60)
        code = pyotp.HOTP(secret).at(42)

        self.assertTrue(
            auth_service.check_email_otp(
                self.person.serialize(), f" {code[:3]} {code[3:]} "
            )
        )

    def test_a_wrong_recovery_code_consumes_nothing(self):
        codes = auth_service.generate_recovery_codes()
        self.person.update(
            {
                "totp_enabled": True,
                "otp_recovery_codes": auth_service.hash_recovery_codes(codes),
            }
        )
        self.assertFalse(
            auth_service.check_recovery_code(
                self.person.serialize(), "NOTACODE12"
            )
        )
        self.assertEqual(
            len(Person.get(self.person_id).otp_recovery_codes), 16
        )

    def test_a_wrong_second_factor_counts_as_a_failed_attempt(self):
        self.person.update(
            {
                "totp_enabled": True,
                "otp_recovery_codes": auth_service.hash_recovery_codes(
                    auth_service.generate_recovery_codes()
                ),
            }
        )
        persons_service.clear_person_cache()

        with self.assertRaises(Exception):
            self.authenticate(recovery_code="NOTACODE12")

        self.assertEqual(self.failed_attemps(), 1)

    def test_a_second_factor_is_skipped_when_the_caller_says_so(self):
        """
        Confirming a password before changing it re-authenticates without
        asking for the second factor again.
        """
        self.person.update(
            {"totp_enabled": True, "otp_recovery_codes": [b"a-code"]}
        )
        persons_service.clear_person_cache()
        self.assertEqual(self.authenticate(no_otp=True)["first_name"], "John")


class TokenTestCase(AuthTestCase):
    """
    The token pair a session is made of.
    """

    def test_create_auth_tokens(self):
        """
        The refresh token id rides in the access token claims, so that
        logging out revokes both from the access token alone.
        """
        from flask_jwt_extended import decode_token, get_jti

        with app.test_request_context():
            access_token, refresh_token = auth_service.create_auth_tokens(
                self.person_id
            )
        self.assertEqual(
            decode_token(access_token)["refresh_jti"], get_jti(refresh_token)
        )

    def test_create_auth_tokens_carries_the_given_claims(self):
        from flask_jwt_extended import decode_token

        with app.test_request_context():
            access_token, refresh_token = auth_service.create_auth_tokens(
                self.person_id, {"identity_type": "person"}
            )
        self.assertEqual(decode_token(access_token)["identity_type"], "person")
        self.assertEqual(
            decode_token(refresh_token)["identity_type"], "person"
        )

    def test_revoke_tokens(self):
        auth_service.revoke_tokens(
            app, "access-jti", refresh_jti="refresh-jti"
        )
        self.assertTrue(auth_tokens_store.is_revoked("access-jti"))
        self.assertTrue(auth_tokens_store.is_revoked("refresh-jti"))
        self.assertFalse(auth_tokens_store.is_revoked("other-jti"))

    def test_revoke_tokens_without_a_refresh_token(self):
        auth_service.revoke_tokens(app, "lone-jti")
        self.assertTrue(auth_tokens_store.is_revoked("lone-jti"))

    def test_logout_survives_an_unreachable_store(self):
        """
        The client drops its tokens either way, so a store that cannot be
        written to must not fail the request.
        """
        with app.test_request_context(), mock.patch.object(
            auth_service, "revoke_tokens", side_effect=Exception("down")
        ):
            auth_service.logout("a-jti")

    def test_is_default_password(self):
        app.config["AUTH_STRATEGY"] = "auth_local_classic"
        self.assertTrue(auth_service.is_default_password(app, "default"))
        self.assertFalse(auth_service.is_default_password(app, "other"))
        # A studio that logs in without a password has no default one to
        # be nagged about.
        app.config["AUTH_STRATEGY"] = "auth_local_no_password"
        self.assertFalse(auth_service.is_default_password(app, "default"))

    def test_generate_recovery_codes(self):
        codes = auth_service.generate_recovery_codes()
        self.assertEqual(len(codes), 16)
        self.assertEqual(len(set(codes)), 16)
        self.assertEqual({len(code) for code in codes}, {10})

    def test_hash_recovery_codes(self):
        codes = auth_service.generate_recovery_codes()
        hashes = auth_service.hash_recovery_codes(codes)
        self.assertNotIn(codes[0].encode(), hashes)
        self.assertTrue(auth.check_password(hashes[0], codes[0]))
