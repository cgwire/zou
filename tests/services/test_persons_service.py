import datetime
from unittest import mock

from freezegun import freeze_time
from redis.commands.core import BasicKeyCommands

from tests.services.cases import AuthTestCase, PersonsTestCase
from zou.app import config, db
from zou.app.exceptions import (
    PersonInProtectedAccounts,
    PersonNotFoundException,
    WrongParameterException,
)
from zou.app.models.desktop_login_log import DesktopLoginLog
from zou.app.models.person import Person
from zou.app.services import (
    index_service,
    persons_service,
    time_spents_service,
)
from zou.app.stores import auth_tokens_store
from zou.app.utils import auth, events, fields


class PersonReadTestCase(PersonsTestCase):
    """
    Reading one person. The default serialization is the safe one, since
    these dicts end up in payloads any team member can read.
    """

    def test_get_person(self):
        person = persons_service.get_person(self.person_id)
        self.assertEqual(person["id"], self.person_id)

    def test_get_person_of_an_unparsable_id(self):
        """
        The id reaches the service straight from the path, so a value the
        driver cannot read as a uuid answers a 404 rather than a 500.
        """
        self.assertRaises(
            PersonNotFoundException, persons_service.get_person, "wrong-id"
        )
        self.assertRaises(
            PersonNotFoundException, persons_service.get_person_raw, None
        )

    def test_get_person_hides_the_credentials(self):
        """
        Everything that authenticates a person is stripped unless the
        caller serializes the raw person, which only the account owner's
        own routes do.
        """
        self.person.update({"totp_secret": "a-secret", "jti": "a-token-id"})

        safe = persons_service.get_person(self.person_id)
        for field in ("password", "totp_secret", "jti", "otp_recovery_codes"):
            self.assertNotIn(field, safe)

        unsafe = persons_service.get_person_raw(self.person_id).serialize()
        self.assertEqual(unsafe["totp_secret"], "a-secret")

    def test_get_person_by_email(self):
        person = persons_service.get_person_by_email(self.person_email)
        self.assertEqual(person["id"], self.person_id)
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_by_email,
            "wrong-email",
        )

    def test_get_person_by_email_of_a_bot(self):
        """
        A bot authenticates on its token, never on an email and password,
        so it is not reachable by email.
        """
        bot = persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_by_email,
            bot["email"],
        )

    def test_get_person_by_desktop_login(self):
        person = persons_service.get_person_by_desktop_login(
            self.person_desktop_login
        )
        self.assertEqual(person["id"], self.person_id)
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_by_desktop_login,
            "wrong-login",
        )

    def test_get_person_by_email_desktop_login(self):
        """
        The desktop client sends whichever of the two the artist typed.
        """
        for credential in (self.person_email, self.person_desktop_login):
            with self.subTest(credential=credential):
                self.assertEqual(
                    persons_service.get_person_by_email_desktop_login(
                        credential
                    )["id"],
                    self.person_id,
                )

    def test_get_person_by_ldap_uid(self):
        self.person.update({"ldap_uid": "jdoe"})
        self.assertEqual(
            persons_service.get_person_by_ldap_uid("jdoe")["id"],
            self.person_id,
        )
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_by_ldap_uid,
            None,
        )
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_by_ldap_uid,
            "nonexistent-uid",
        )

    def test_get_person_raw_cached(self):
        """
        The JWT identity loader goes through here on every request, so the
        record it hands back has to be attached to the running session,
        and to carry the departments the permission checks read.
        """
        persons_service.add_to_department(
            str(self.department.id), self.person_id
        )
        person = persons_service.get_person_raw_cached(self.person_id)
        self.assertEqual(str(person.id), self.person_id)
        self.assertEqual(
            [str(department.id) for department in person.departments],
            [str(self.department.id)],
        )
        self.assertRaises(
            PersonNotFoundException,
            persons_service.get_person_raw_cached,
            fields.gen_uuid(),
        )

    def test_get_persons_by_ids(self):
        self.assertEqual(persons_service.get_persons_by_ids([]), [])
        persons = persons_service.get_persons_by_ids([self.person_id])
        self.assertEqual(
            [person["id"] for person in persons], [self.person_id]
        )
        self.assertNotIn("password", persons[0])

    def test_get_short_person(self):
        """
        The author embedded in every comment and news entry. It carries a
        guest too, which the team listings leave out.
        """
        guest = self.a_guest()
        short = persons_service.get_short_person(str(guest.id))
        self.assertEqual(
            short,
            {
                "id": str(guest.id),
                "first_name": "Guest",
                "last_name": "Reviewer",
                "full_name": "Guest Reviewer",
                "has_avatar": False,
                "role": "client",
            },
        )

    def test_get_short_person_is_cached(self):
        """
        Comment feeds read the same authors over and over: the short dict
        stays cached until the person caches are dropped.
        """
        short = persons_service.get_short_person(self.person_id)
        person = Person.get(self.person_id)
        person.update({"first_name": "Updated"})
        cached = persons_service.get_short_person(self.person_id)
        self.assertEqual(cached["first_name"], short["first_name"])
        persons_service.clear_person_cache()
        fresh = persons_service.get_short_person(self.person_id)
        self.assertEqual(fresh["first_name"], "Updated")

    def test_get_short_persons_map(self):
        self.assertEqual(persons_service.get_short_persons_map([]), {})
        short_map = persons_service.get_short_persons_map([self.person_id])
        self.assertEqual(list(short_map), [self.person_id])
        self.assertNotIn("password", short_map[self.person_id])

    def test_get_persons_map(self):
        persons_map = persons_service.get_persons_map()
        self.assertEqual(persons_map[self.person_id]["id"], self.person_id)
        self.assertNotIn("password", persons_map[self.person_id])

    def test_is_admin(self):
        self.assertFalse(persons_service.is_admin({"role": "user"}))
        self.assertTrue(persons_service.is_admin({"role": "admin"}))

    def test_is_jti_revoked(self):
        """
        A bot token carries its jti on the person row: dropping it there is
        what revokes the token. The token of an account that is not a bot
        (an old person API token) is refused.
        """
        person_id = self.person_id
        self.person.update({"jti": "a-token-id"})
        persons_service.clear_person_cache()
        self.assertTrue(
            persons_service.is_jti_revoked(person_id, "a-token-id")
        )
        self.person.update({"is_bot": True})
        persons_service.clear_person_cache()
        self.assertFalse(
            persons_service.is_jti_revoked(person_id, "a-token-id")
        )
        self.assertTrue(
            persons_service.is_jti_revoked(person_id, "another-token-id")
        )
        self.assertTrue(
            persons_service.is_jti_revoked(fields.gen_uuid(), "a-token-id")
        )

    def test_a_new_token_revokes_the_previous_one_at_once(self):
        bot = persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        raw_bot = Person.get(bot["id"])
        jti = raw_bot.jti
        self.assertFalse(persons_service.is_jti_revoked(bot["id"], jti))

        persons_service.create_access_token_for_raw_person(raw_bot)

        self.assertTrue(persons_service.is_jti_revoked(bot["id"], jti))


class PersonListTestCase(PersonsTestCase):
    """
    Listing the studio. Guests come from the shared playlist flow and are
    not team members, so they stay out unless asked for.
    """

    def test_get_persons(self):
        persons = persons_service.get_persons()
        self.assertEqual(
            sorted(person["full_name"] for person in persons),
            ["John Did", "John Doe"],
        )
        self.assertNotIn("password", persons[0])

    def test_get_persons_minimal(self):
        persons = persons_service.get_persons(minimal=True)
        self.assertEqual(len(persons), 2)
        self.assertNotIn("password", persons[0])
        # The minimal form is a hand built dict rather than a trimmed
        # serialization: it carries what a person chip shows and no more.
        self.assertNotIn("email", persons[0])
        self.assertIn("full_name", persons[0])

    def test_get_persons_leaves_out_the_guests(self):
        guest = self.a_guest()
        self.assertNotIn(
            str(guest.id),
            [person["id"] for person in persons_service.get_persons()],
        )

    def test_get_active_persons(self):
        # Created last and sorting first, so the order is the query's and
        # not the insertion one.
        self.generate_fixture_person(
            first_name="Alice",
            last_name="Zulu",
            desktop_login="alice.zulu",
            email="alice.zulu@example.com",
        )
        # A third John, so the last name is what breaks the tie.
        self.generate_fixture_person(
            first_name="John",
            last_name="Aaa",
            desktop_login="john.aaa",
            email="john.aaa@example.com",
        )
        self.assertEqual(
            [
                person["full_name"]
                for person in persons_service.get_active_persons()
            ],
            ["Alice Zulu", "John Aaa", "John Did", "John Doe"],
        )

        # self.person_id, not self.person: the two fixtures above repointed
        # self.person at the last one they built.
        persons_service.update_person(self.person_id, {"active": False})
        self.assertEqual(
            [
                person["full_name"]
                for person in persons_service.get_active_persons()
            ],
            ["Alice Zulu", "John Aaa", "John Did"],
        )

    def test_active_persons_leave_out_the_guests(self):
        guest_id = str(self.a_guest().id)
        self.assertNotIn(
            guest_id,
            [
                str(person.id)
                for person in index_service.get_all_raw_active_persons()
            ],
        )
        self.assertNotIn(
            guest_id,
            [person["id"] for person in persons_service.get_active_persons()],
        )

    def test_count_active_users_leaves_out_bots_and_guests(self):
        before = persons_service.count_active_users()
        persons_service.create_person(
            "bot@example.com", None, "Bot", "Account", is_bot=True
        )
        self.a_guest()
        self.assertEqual(persons_service.count_active_users(), before)
        persons_service.create_person(
            "human@example.com", None, "Human", "Account"
        )
        self.assertEqual(persons_service.count_active_users(), before + 1)

    def test_import_person_creates_then_updates_on_demand(self):
        self.generate_fixture_department()
        department_id = str(self.department.id)
        data = {"first_name": "Ada", "last_name": "Lovelace"}

        person = persons_service.import_person(
            "ada@example.com", data, [department_id]
        )
        self.assertEqual(person["first_name"], "Ada")
        self.assertEqual(
            persons_service.get_person(person["id"], relations=True)[
                "departments"
            ],
            [department_id],
        )

        # Without update, an existing account is left alone.
        person = persons_service.import_person(
            "ada@example.com", {"first_name": "Augusta"}, None
        )
        self.assertEqual(person["first_name"], "Ada")
        person = persons_service.import_person(
            "ada@example.com", {"first_name": "Augusta"}, [], update=True
        )
        self.assertEqual(person["first_name"], "Augusta")
        self.assertEqual(
            persons_service.get_person(person["id"], relations=True)[
                "departments"
            ],
            [],
        )

    def test_is_user_limit_reached(self):
        # The limit is process wide: put it back whatever this test does.
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)

        self.assertFalse(persons_service.is_user_limit_reached())
        config.USER_LIMIT = 2
        self.assertTrue(persons_service.is_user_limit_reached())

    def test_the_user_limit_counts_neither_guests_nor_bots(self):
        """
        A studio pays for its team. A guest reviewer and a bot are not
        seats.
        """
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = 3

        self.a_guest()
        persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        self.assertFalse(persons_service.is_user_limit_reached())

        persons_service.create_person(
            "third@example.com", None, "Third", "Member"
        )
        self.assertTrue(persons_service.is_user_limit_reached())

    def test_an_inactive_person_does_not_hold_a_seat(self):
        self.addCleanup(setattr, config, "USER_LIMIT", config.USER_LIMIT)
        config.USER_LIMIT = 2

        self.assertTrue(persons_service.is_user_limit_reached())
        persons_service.update_person(self.person_id, {"active": False})
        self.assertFalse(persons_service.is_user_limit_reached())


class PersonWriteTestCase(PersonsTestCase):
    """
    Creating and changing a person, and what each write has to announce
    and drop.
    """

    def test_get_person_by_empty_desktop_login(self):
        # create_person defaults desktop_login to "" and the column is not
        # unique, so an empty lookup used to return the first account
        # without a desktop login.
        persons_service.create_person(
            "no.login@example.com",
            auth.encrypt_password("passwordhash"),
            "No",
            "Login",
        )
        for empty in ["", None]:
            self.assertRaises(
                PersonNotFoundException,
                persons_service.get_person_by_desktop_login,
                empty,
            )
            self.assertRaises(
                PersonNotFoundException,
                persons_service.get_person_by_email_desktop_login,
                empty,
            )

    def test_lockout_state_is_not_published(self):
        # serialize_safe published how far each account was into its login
        # burst, and the field being filterable answered who is locked
        # right now. The unsafe serialization still carries it.
        person = persons_service.get_person(self.person_id)
        self.assertNotIn("login_failed_attemps", person)
        self.assertNotIn("last_login_failed", person)

        person = persons_service.get_person_raw(self.person_id).serialize()
        self.assertIn("login_failed_attemps", person)

    def test_create_person(self):
        person = persons_service.create_person(
            "john.doe2@example.com",
            auth.encrypt_password("passwordhash"),
            "John",
            "Doe",
        )
        self.assertEqual(
            persons_service.get_person_by_email(person["email"])["id"],
            person["id"],
        )

    def test_create_person_trims_the_email(self):
        """
        A pasted address carries the spaces and the newline that came with
        it, and the email is the login.
        """
        persons_service.create_person(
            " john.doe3@example.com \n",
            auth.encrypt_password("passwordhash"),
            "John",
            "Doe",
        )
        person = persons_service.get_person_by_email("john.doe3@example.com")
        self.assertEqual(person["first_name"], "John")

    def test_create_person_with_an_empty_department(self):
        person = persons_service.create_person(
            "john.doe4@example.com",
            auth.encrypt_password("passwordhash"),
            "John",
            "Doe",
            departments=[None],
        )
        self.assertEqual(person["departments"], [])

    def test_create_person_expiring_in_the_past(self):
        self.assertRaises(
            WrongParameterException,
            persons_service.create_person,
            "expired@example.com",
            None,
            "Ex",
            "Pired",
            expiration_date="2020-01-01",
        )

    def test_create_person_with_an_unreadable_expiration_date(self):
        self.assertRaises(
            WrongParameterException,
            persons_service.create_person,
            "expired@example.com",
            None,
            "Ex",
            "Pired",
            expiration_date="not-a-date",
        )

    def test_create_bot(self):
        """
        A bot is handed its access token at creation, and the token id is
        stored on the row so that dropping it revokes the token.
        """
        bot = persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        self.assertIn("access_token", bot)
        self.assertIsNotNone(Person.get(bot["id"]).jti)

    def test_a_new_person_shows_up_in_the_memoized_listing(self):
        persons_service.get_persons()
        persons_service.create_person("new@example.com", None, "New", "Member")
        self.assertIn(
            "new@example.com",
            [person["email"] for person in persons_service.get_persons()],
        )

    def test_update_person(self):
        persons_service.get_person(self.person_id)
        result = persons_service.update_person(
            self.person_id, {"first_name": "Updated"}
        )
        self.assertEqual(result["first_name"], "Updated")
        # Read back through the memoized path, which the update has to drop.
        self.assertEqual(
            persons_service.get_person(self.person_id)["first_name"],
            "Updated",
        )

    def test_update_person_drops_the_cached_email_lookup(self):
        person = persons_service.get_person_by_email("john.doe@example.com")
        person_raw = Person.get(person["id"])
        person_raw.update({"email": "jhon.doe.bis@example.com"})
        person = persons_service.get_person_by_email("john.doe@example.com")

        person = persons_service.update_person(
            person["id"], {"email": "john.doe2@example.com"}
        )
        with self.assertRaises(PersonNotFoundException):
            persons_service.get_person_by_email("john.doe@example.com")
        person = persons_service.get_person_by_email("john.doe2@example.com")

    def test_update_person_announces_it_with_the_cache_cleared(self):
        """
        A client reads the person again on person:update, and Kitsu reads
        the user on the authenticated route, from the person cache.
        """
        persons_service.get_person(self.person_id)
        persons_service.get_person_raw_cached(self.person_id)
        read = []

        class Handler:
            __name__ = "person_update_reader"

            def handle_event(self, data=None):
                person_id = data["person_id"]
                read.append(
                    (
                        persons_service.get_person(person_id)["first_name"],
                        persons_service.get_person_raw_cached(
                            person_id
                        ).first_name,
                    )
                )

        events.unregister_all()
        events.register("person:update", Handler.__name__, Handler())
        persons_service.update_person(
            self.person_id, {"first_name": "Updated"}
        )

        self.assertEqual(read, [("Updated", "Updated")])

    def test_update_person_expiration_date_in_past(self):
        self.assertRaises(
            WrongParameterException,
            persons_service.update_person,
            self.person_id,
            {"expiration_date": "2020-01-01"},
        )

    def test_update_person_keeps_the_past_date_of_an_expired_person(self):
        """
        As on the CRUD route: a request that sends again the date of an
        expired person works, or nobody can edit expired accounts.
        """
        self.person.update({"expiration_date": datetime.date(2020, 1, 1)})
        person = persons_service.update_person(
            self.person_id,
            {"expiration_date": "2020-01-01", "first_name": "Expired"},
        )
        self.assertEqual(person["first_name"], "Expired")

    def test_update_person_with_an_unknown_role(self):
        self.assertRaises(
            WrongParameterException,
            persons_service.update_person,
            self.person_id,
            {"role": "emperor"},
        )

    def test_check_expiration_date(self):
        self.assertIsNone(persons_service.check_expiration_date(None))
        self.assertEqual(
            persons_service.check_expiration_date("2100-01-02"),
            datetime.date(2100, 1, 2),
        )
        self.assertEqual(
            persons_service.check_expiration_date(
                datetime.datetime(2100, 1, 2, 10)
            ),
            datetime.date(2100, 1, 2),
        )
        past = datetime.date(2020, 1, 1)
        self.assertEqual(
            persons_service.check_expiration_date("2020-01-01", past), past
        )
        for value in ["2020-01-01", "02/01/2100", 20200101]:
            self.assertRaises(
                WrongParameterException,
                persons_service.check_expiration_date,
                value,
            )

    def test_update_person_with_an_unreadable_expiration_date(self):
        self.assertRaises(
            WrongParameterException,
            persons_service.update_person,
            self.person_id,
            {"expiration_date": "not-a-date"},
        )

    def test_update_person_expiration_date_rotates_the_token_of_a_bot(self):
        """
        The expiration date is baked into the token, so setting one hands
        a bot a fresh token and stores its id. A person gets none: it would
        be a token issued without their password.
        """
        data = {"expiration_date": "2100-01-01"}
        bot = persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        jti = Person.get(bot["id"]).jti
        result = persons_service.update_person(bot["id"], data)
        self.assertIn("access_token", result)
        self.assertNotEqual(Person.get(bot["id"]).jti, jti)

        result = persons_service.update_person(self.person_id, data)
        self.assertNotIn("access_token", result)
        self.assertIsNone(Person.get(self.person_id).jti)

    def test_a_protected_account_cannot_be_disabled_nor_demoted(self):
        """
        The accounts listed in the configuration are how a studio gets
        back in: nothing can take their role or their access away.
        """
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        config.PROTECTED_ACCOUNTS = [self.person_email]

        for data in (
            {"active": False},
            {"active": 0},
            {"active": None},
            {"role": "user"},
        ):
            with self.subTest(data=data):
                self.assertRaises(
                    PersonInProtectedAccounts,
                    persons_service.update_person,
                    self.person_id,
                    data,
                )
        # Keeping them active passes.
        persons_service.update_person(self.person_id, {"active": True})
        # Anything else about them stays editable.
        persons_service.update_person(self.person_id, {"phone": "0123"})

    def test_a_protected_account_keeps_its_email(self):
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        config.PROTECTED_ACCOUNTS = [self.person_email]

        self.assertRaises(
            PersonInProtectedAccounts,
            persons_service.update_person,
            self.person_id,
            {"email": "new.address@example.com"},
        )
        # Sending the current address back passes.
        persons_service.update_person(
            self.person_id, {"email": self.person_email, "phone": "0123"}
        )

    def test_a_protected_account_keeps_its_bot_flag(self):
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        config.PROTECTED_ACCOUNTS = [self.person_email]

        self.assertRaises(
            PersonInProtectedAccounts,
            persons_service.update_person,
            self.person_id,
            {"is_bot": True},
        )
        # Sending the current flag back passes.
        persons_service.update_person(
            self.person_id, {"is_bot": False, "phone": "0123"}
        )

    def test_the_protected_accounts_guard_can_be_bypassed(self):
        """
        The guard is about what a request may do. The LDAP synchronisation
        deactivates whoever left the directory, and it speaks for the
        studio rather than for a user.
        """
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        config.PROTECTED_ACCOUNTS = [self.person_email]

        persons_service.update_person(
            self.person_id, {"active": False}, bypass_protected_accounts=True
        )

        self.assertFalse(persons_service.get_person(self.person_id)["active"])

    def test_a_protected_bot_is_not_a_protected_account(self):
        """
        The list holds the addresses a studio gets back in with. A bot
        carrying one of them is still only a bot.
        """
        self.addCleanup(
            setattr,
            config,
            "PROTECTED_ACCOUNTS",
            config.PROTECTED_ACCOUNTS,
        )
        bot = persons_service.create_person(
            "bot@example.com", None, "Bot", "One", is_bot=True
        )
        config.PROTECTED_ACCOUNTS = ["bot@example.com"]

        persons_service.update_person(bot["id"], {"active": False})

        self.assertFalse(persons_service.get_person(bot["id"])["active"])

    def test_update_password(self):
        new_password = auth.encrypt_password("newpassword")
        persons_service.update_password(self.person_email, new_password)
        self.assertEqual(Person.get(self.person_id).password, new_password)

    def test_add_to_department(self):
        department_id = str(self.department.id)
        persons_service.get_person(self.person_id)
        persons_service.add_to_department(department_id, self.person_id)
        self.assertEqual(
            persons_service.get_person(self.person_id)["departments"],
            [department_id],
        )

    def test_remove_from_department(self):
        department_id = str(self.department.id)
        persons_service.add_to_department(department_id, self.person_id)
        persons_service.remove_from_department(department_id, self.person_id)
        self.assertEqual(
            persons_service.get_person(self.person_id)["departments"], []
        )

    def test_clear_avatar(self):
        self.person.update({"has_avatar": True})
        persons_service.clear_person_cache()
        persons_service.get_person(self.person_id)

        events = self.capture_events("person:update")
        result = persons_service.clear_avatar(self.person_id)

        self.assertFalse(result["has_avatar"])
        self.assertFalse(
            persons_service.get_person(self.person_id)["has_avatar"]
        )
        # Setting an avatar goes through update_person and is announced;
        # dropping one deletes the file, so the other sessions have to hear
        # about it too.
        self.assertEqual(len(events), 1)


class PresenceTestCase(PersonsTestCase):
    """
    What tells a studio someone was around: a desktop login and hours
    logged on a task.
    """

    def test_add_desktop_login_logs(self):
        """
        Newest first. now() truncates to the second, so two calls in a row
        would carry the same date and prove nothing about the order.
        """
        self.assertEqual(
            persons_service.get_desktop_login_logs(self.person_id), []
        )
        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-14T09:00:00"
        )
        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-15T09:00:00"
        )

        logs = persons_service.get_desktop_login_logs(self.person_id)
        self.assertEqual(
            [log["date"] for log in logs],
            ["2021-06-15T09:00:00", "2021-06-14T09:00:00"],
        )
        self.assertEqual(logs[0]["person_id"], self.person_id)

    def test_desktop_login_logs_are_read_per_person(self):
        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-14T09:00:00"
        )
        self.assertEqual(
            persons_service.get_desktop_login_logs(self.user["id"]), []
        )

    def a_task(self):
        self.generate_fixture_project_status()
        self.generate_fixture_project()
        self.generate_fixture_asset_type()
        self.generate_fixture_asset()
        self.generate_fixture_task_type()
        self.generate_fixture_task_status()
        self.generate_fixture_assigner()
        return str(self.generate_fixture_task().id)

    def stored_presence(self):
        """
        Read from the row: the presence write leaves the person cache as it
        is.
        """
        return fields.serialize_value(
            Person.query.with_entities(Person.last_presence)
            .filter(Person.id == self.person_id)
            .scalar()
        )

    def test_update_person_last_presence(self):
        """
        The latest of the two things that count as a presence: a time spent
        and a desktop login. They are stored in different types, a date for
        one and a datetime for the other, and either can be missing.
        """
        task_id = self.a_task()

        def log_in(date):
            persons_service.create_desktop_login_logs(self.person_id, date)

        def work(date):
            time_spents_service.create_or_update_time_spent(
                task_id, self.person_id, date, 600
            )

        cases = [
            ("a time spent alone", work, "2021-06-01", "2021-06-01"),
            ("a later one", work, "2021-06-20", "2021-06-20"),
            ("a login after it", log_in, "2021-06-25", "2021-06-25"),
            # Each case keeps what the ones before it added, so an older
            # login is read against the login of the case above.
            ("an older login", log_in, "2021-06-10", "2021-06-25"),
            ("a time spent after the login", work, "2021-07-01", "2021-07-01"),
        ]
        for reason, add, date, expected in cases:
            with self.subTest(reason=reason):
                add(date)
                self.assertEqual(self.stored_presence(), expected)

    def test_update_person_last_presence_on_a_login_alone(self):
        # A person who only ever opens the desktop application has no time
        # spent to fall back on.
        persons_service.create_desktop_login_logs(self.person_id, "2021-06-01")

        self.assertEqual(self.stored_presence(), "2021-06-01")

    def test_update_person_last_presence_on_nothing_at_all(self):
        # With no time spent and no login left, the presence is cleared.
        Person.query.filter(Person.id == self.person_id).update(
            {"last_presence": datetime.date(2021, 6, 1)}
        )

        self.assertTrue(
            persons_service.update_person_last_presence(self.person_id)
        )
        self.assertIsNone(self.stored_presence())

    def test_a_presence_of_a_recorded_day_writes_nothing(self):
        """
        Most time spents and logins fall on a day already recorded: the row
        is only written when the day moves.
        """
        Person.query.filter(Person.id == self.person_id).update(
            {"last_presence": datetime.date(2021, 6, 1)}
        )
        DesktopLoginLog.create(
            person_id=self.person_id, date=datetime.datetime(2021, 6, 1, 18)
        )
        self.assertFalse(
            persons_service.update_person_last_presence(self.person_id)
        )

        DesktopLoginLog.create(
            person_id=self.person_id, date=datetime.datetime(2021, 6, 2, 9)
        )
        self.assertTrue(
            persons_service.update_person_last_presence(self.person_id)
        )
        self.assertEqual(self.stored_presence(), "2021-06-02")

    def test_a_presence_is_committed(self):
        """
        The desktop login routes commit nothing after the service, and the
        request teardown rolls back what is left.
        """
        self.spare_fixtures_from_rollbacks()

        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-01T09:00:00"
        )
        db.session.rollback()

        self.assertEqual(self.stored_presence(), "2021-06-01")

    def test_a_presence_keeps_updated_at(self):
        """
        Kitsu versions the avatar URL with updated_at: while every new time
        spent changed it, the managers downloaded the avatar of its author
        again.
        """
        task_id = self.a_task()
        last_edit = datetime.datetime(2021, 1, 1, 12, 0)
        Person.query.filter(Person.id == self.person_id).update(
            {"updated_at": last_edit}
        )

        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2021-06-01", 600
        )
        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-02T09:00:00"
        )

        self.assertEqual(self.stored_presence(), "2021-06-02")
        self.assertEqual(
            Person.query.with_entities(Person.updated_at)
            .filter(Person.id == self.person_id)
            .scalar(),
            last_edit,
        )

    def test_a_presence_is_not_announced(self):
        """
        person:update makes every connected client reload the person, for a
        field Kitsu never reads.
        """
        task_id = self.a_task()
        events = self.capture_events("person:update")

        time_spents_service.create_or_update_time_spent(
            task_id, self.person_id, "2021-06-01", 600
        )
        persons_service.create_desktop_login_logs(
            self.person_id, "2021-06-02T09:00:00"
        )

        self.assertEqual(self.stored_presence(), "2021-06-02")
        self.assertEqual(events, [])

    def test_a_presence_leaves_the_person_cache_and_the_index_alone(self):
        """
        clear_person_cache drops every memoized person of the instance, the
        lookup of the JWT loader included, and the index only holds names.
        """
        task_id = self.a_task()
        with mock.patch.object(
            persons_service, "clear_person_cache"
        ) as clear_person_cache, mock.patch.object(
            persons_service, "index_service"
        ) as index:
            time_spents_service.create_or_update_time_spent(
                task_id, self.person_id, "2021-06-01", 600
            )
            persons_service.create_desktop_login_logs(
                self.person_id, "2021-06-02T09:00:00"
            )

        self.assertEqual(self.stored_presence(), "2021-06-02")
        clear_person_cache.assert_not_called()
        self.assertEqual(index.mock_calls, [])

    def test_get_presence_logs(self):
        """
        One row per active person, one column per day of the month, and an
        X on the days they logged in. The first cell of the header is the
        year, since the sheet is read as a calendar.
        """
        persons_service.create_desktop_login_logs(self.person_id, "2021-03-15")
        persons_service.create_desktop_login_logs(self.person_id, "2021-03-17")
        # Outside the month, so it must not mark any of its days.
        persons_service.create_desktop_login_logs(self.person_id, "2021-04-02")

        headers, *rows = persons_service.get_presence_logs(2021, 3)

        self.assertEqual(headers[0], "2021")
        self.assertEqual(headers[1:], [str(day) for day in range(1, 32)])
        by_name = {row[0]: row for row in rows}
        self.assertEqual(sorted(by_name), ["John Did", "John Doe"])
        marked = [
            headers[index]
            for index, cell in enumerate(by_name["John Doe"])
            if cell == "X"
        ]
        self.assertEqual(marked, ["15", "17"])
        self.assertEqual(by_name["John Did"].count("X"), 0)

    def test_get_presence_logs_of_a_short_month(self):
        headers, *_ = persons_service.get_presence_logs(2021, 2)
        self.assertEqual(headers[-1], "28")

    def test_get_presence_logs_of_december(self):
        """
        The end of the sheet rolls over into the next year.
        """
        persons_service.create_desktop_login_logs(self.person_id, "2021-12-05")
        persons_service.create_desktop_login_logs(self.person_id, "2022-01-05")

        _, *rows = persons_service.get_presence_logs(2021, 12)

        by_name = {row[0]: row for row in rows}
        self.assertEqual(by_name["John Doe"].count("X"), 1)


class TokenTestCase(AuthTestCase):
    def test_generate_reset_token(self):
        token = persons_service.generate_reset_token()
        self.assertEqual(len(token), 64)
        self.assertNotEqual(token, persons_service.generate_reset_token())

    def is_valid(self, token, email=None):
        return persons_service.is_reset_token_valid(email or self.email, token)

    def test_create_reset_token(self):
        """
        Each email gets a token of its own, and the tokens of earlier emails
        stay valid, whatever the case of the address in the link.
        """
        first = persons_service.create_reset_token(self.email, 3600)
        second = persons_service.create_reset_token(self.email, 3600)

        self.assertNotEqual(first, second)
        self.assertTrue(self.is_valid(first))
        self.assertTrue(self.is_valid(second, self.email.upper()))
        self.assertFalse(self.is_valid("wrong-token"))
        self.assertFalse(self.is_valid(first, "nobody@example.com"))

    def test_reset_tokens_expire_on_their_own(self):
        with freeze_time("2026-11-16T10:00:00") as frozen:
            short_token = persons_service.create_reset_token(self.email, 3600)
            long_token = persons_service.create_reset_token(self.email, 7200)
            frozen.tick(datetime.timedelta(seconds=3601))

            self.assertFalse(self.is_valid(short_token))
            self.assertTrue(self.is_valid(long_token))

    def test_reset_tokens_make_room_for_the_new_one(self):
        """
        An address keeps 10 tokens at most: the ones that expire first make
        room for the new one, even when it expires before all of them.
        """
        week = 3600 * 24 * 7
        invitation = persons_service.create_reset_token(self.email, week)
        tokens = [
            persons_service.create_reset_token(self.email, 3600)
            for _ in range(10)
        ]

        self.assertTrue(self.is_valid(invitation))
        self.assertFalse(self.is_valid(tokens[0]))
        self.assertTrue(all(self.is_valid(token) for token in tokens[1:]))

        invitations = [
            persons_service.create_reset_token(self.email, week)
            for _ in range(9)
        ]
        token = persons_service.create_reset_token(self.email, 3600)

        self.assertTrue(self.is_valid(token))
        self.assertFalse(self.is_valid(invitation))
        self.assertTrue(all(self.is_valid(other) for other in invitations))

    def test_use_reset_token(self):
        """
        A token works once, and the other tokens of the address stay valid.
        """
        first = persons_service.create_reset_token(self.email, 3600)
        second = persons_service.create_reset_token(self.email, 3600)

        self.assertTrue(
            persons_service.use_reset_token(self.email.upper(), first)
        )
        self.assertFalse(persons_service.use_reset_token(self.email, first))
        self.assertFalse(self.is_valid(first))
        self.assertTrue(self.is_valid(second))
        self.assertFalse(
            persons_service.use_reset_token("nobody@example.com", second)
        )

    def act_during_read(self, action):
        """
        Run given action, as another request would, right after the next
        read of the reset tokens of the person: that read still gives what
        was stored before the action.
        """
        key = f"reset-tokens-{self.email}"
        read = BasicKeyCommands.get
        actions = [action]

        def read_then_act(client, name):
            value = read(client, name)
            if name == key and actions:
                actions.pop()()
            return value

        return mock.patch.object(BasicKeyCommands, "get", read_then_act)

    def test_use_reset_token_once_for_two_requests(self):
        """
        Of two requests with the same token, only one uses it, even when
        the second one reads the token before the first removes it.
        """
        token = persons_service.create_reset_token(self.email, 3600)
        first_request = []

        with self.act_during_read(
            lambda: first_request.append(
                persons_service.use_reset_token(self.email, token)
            )
        ):
            used = persons_service.use_reset_token(self.email, token)

        self.assertEqual(first_request, [True])
        self.assertFalse(used)

    def test_create_reset_token_keeps_a_token_stored_meanwhile(self):
        """
        A token that another request stores between the read and the write
        stays, for its whole lifetime.
        """
        week = 3600 * 24 * 7
        other_request = []

        with self.act_during_read(
            lambda: other_request.append(
                persons_service.create_reset_token(self.email, week)
            )
        ):
            token = persons_service.create_reset_token(self.email, 3600)

        self.assertTrue(self.is_valid(token))
        self.assertTrue(self.is_valid(other_request[0]))
        self.assertGreater(
            auth_tokens_store.revoked_tokens_store.ttl(
                f"reset-tokens-{self.email}"
            ),
            week - 100,
        )

    def test_reset_token_stored_by_a_former_version(self):
        """
        The single token that former versions stored under the address of
        the link, as typed for a recovery email, stays valid until it is
        used.
        """
        for email in [self.email, self.email.upper()]:
            with self.subTest(email=email):
                key = f"reset-token-{email}"
                auth_tokens_store.add(key, "former-token", ttl=3600)

                self.assertFalse(self.is_valid("former-tokén", email))
                self.assertTrue(self.is_valid("former-token", email))
                self.assertTrue(
                    persons_service.use_reset_token(email, "former-token")
                )
                self.assertFalse(
                    persons_service.use_reset_token(email, "former-token")
                )
                self.assertIsNone(auth_tokens_store.get(key))

    def test_update_password_cancels_the_reset_links(self):
        """
        A new password, whoever sets it, cancels the pending reset links.
        """
        auth_tokens_store.add(
            f"reset-token-{self.email}", "former-token", ttl=3600
        )
        tokens = [
            persons_service.create_reset_token(self.email, 3600)
            for _ in range(2)
        ]

        persons_service.update_password(
            self.email.upper(), auth.encrypt_password("new-password-123")
        )

        for token in tokens + ["former-token"]:
            self.assertFalse(self.is_valid(token))

    def test_update_password_without_redis_changes_nothing(self):
        """
        Without Redis, the password stays as it was.
        """
        person = persons_service.get_person_by_email_raw(self.email)
        before = person.password
        with mock.patch.object(
            auth_tokens_store,
            "delete",
            side_effect=ConnectionError("Redis is down"),
        ):
            self.assertRaises(
                ConnectionError,
                persons_service.update_password,
                self.email,
                auth.encrypt_password("new-password-123"),
            )
        self.assertEqual(Person.get(person.id).password, before)
