"""
FIDO/WebAuthn route tests. The registration options and session state go
through the real fido2 server. To register a key in one call, the tests
mock its attestation check (register_complete). The login tests sign the
challenge with a software key.
"""

import hashlib
from unittest import mock

import meteorjson as json
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.cose import ES256
from fido2.utils import websafe_encode

from tests.base import ApiDBTestCase
from zou.app.models.person import Person
from zou.app.services import persons_service

# Recovery codes are hashed with bcrypt and their verification is exactly
# what the unregister tests assert.
pytestmark = pytest.mark.real_bcrypt


class FidoRoutesTestCase(ApiDBTestCase):

    def _fake_auth_data(self, credential_id=b"\x02" * 32, public_key=None):
        auth_data = mock.MagicMock()
        auth_data.credential_data.aaguid = b"\x01" * 16
        auth_data.credential_data.credential_id = credential_id
        auth_data.credential_data.public_key = public_key or {
            1: 2,
            3: -7,
            -1: 1,
            -2: b"\x03" * 32,
            -3: b"\x04" * 32,
        }
        return auth_data

    def _register_device(
        self, device_name="security-key", code=200, auth_data=None, **factor
    ):
        self.put("auth/fido", {})
        with mock.patch.object(
            self.flask_app.extensions["fido_server"],
            "register_complete",
            return_value=auth_data or self._fake_auth_data(),
        ):
            return self.post(
                "auth/fido",
                {
                    "registration_response": {"id": "fake"},
                    "device_name": device_name,
                    **factor,
                },
                code,
            )

    def test_get_challenge_unknown_user(self):
        # Answering 404 here and 400 below told a registered address from
        # an unknown one, unauthenticated, in a single request.
        unknown = self.get("auth/fido?email=ghost@example.com", 400)
        known = self.get(f"auth/fido?email={self.user['email']}", 400)
        self.assertEqual(unknown, known)

    def test_get_challenge_unactive_user(self):
        self._register_device()
        person = Person.get(self.user["id"])
        person.update({"active": False})
        persons_service.clear_person_cache()

        self.get(f"auth/fido?email={self.user['email']}", 400)

    def test_pre_register_returns_webauthn_options(self):
        options = self.put("auth/fido", {})
        self.assertIn("challenge", options)
        self.assertEqual(options["rp"]["name"], "Kitsu")
        self.assertEqual(options["user"]["name"], self.user["email"])

    def test_register_without_preregistration(self):
        self.post(
            "auth/fido",
            {"registration_response": {"id": "fake"}, "device_name": "key"},
            400,
        )

    def test_register_device(self):
        result = self._register_device()
        self.assertGreater(len(result["otp_recovery_codes"]), 0)
        self.assertIn("access_token", result)
        person = Person.get(self.user["id"])
        self.assertTrue(person.fido_enabled)
        self.assertEqual(
            person.fido_credentials[0]["device_name"], "security-key"
        )
        self.assertEqual(
            person.preferred_two_factor_authentication.code, "fido"
        )

    def test_second_device_needs_an_existing_factor(self):
        recovery_code = self._register_device()["otp_recovery_codes"][0]
        refused = self._register_device("second-key", 400)
        self.assertTrue(refused["wrong_existing_OTP"])
        self._register_device("second-key", 400, recovery_code="wrong")
        person = Person.get(self.user["id"])
        self.assertEqual(len(person.fido_credentials), 1)

        self._register_device("second-key", recovery_code=recovery_code)
        person = Person.get(self.user["id"])
        self.assertEqual(len(person.fido_credentials), 2)

    def test_second_device_keeps_the_factor_when_it_is_refused(self):
        recovery_code = self._register_device()["otp_recovery_codes"][0]
        codes = len(Person.get(self.user["id"]).otp_recovery_codes)
        # No registration is pending: the device is refused first.
        self.post(
            "auth/fido",
            {
                "registration_response": {"id": "fake"},
                "device_name": "second-key",
                "recovery_code": recovery_code,
            },
            400,
        )
        person = Person.get(self.user["id"])
        self.assertEqual(len(person.otp_recovery_codes), codes)

    def test_second_device_stays_pending_after_a_wrong_factor(self):
        recovery_code = self._register_device()["otp_recovery_codes"][0]
        self.put("auth/fido", {})
        body = {
            "registration_response": {"id": "fake"},
            "device_name": "second-key",
        }
        with mock.patch.object(
            self.flask_app.extensions["fido_server"],
            "register_complete",
            return_value=self._fake_auth_data(),
        ):
            refused = self.post(
                "auth/fido", {**body, "recovery_code": "wrong"}, 400
            )
            self.assertTrue(refused["wrong_existing_OTP"])
            self.post(
                "auth/fido", {**body, "recovery_code": recovery_code}, 200
            )
        person = Person.get(self.user["id"])
        self.assertEqual(len(person.fido_credentials), 2)

    def test_second_device_with_the_first_one_as_factor(self):
        # The challenge of the first key and the registration of the second
        # one are both pending in the session at the same time.
        self._register_device()
        self.get(f"auth/fido?email={self.user['email']}")
        with mock.patch.object(
            self.flask_app.extensions["fido_server"], "authenticate_complete"
        ):
            self._register_device(
                "second-key", fido_authentication_response={"id": "fake"}
            )
        person = Person.get(self.user["id"])
        self.assertEqual(len(person.fido_credentials), 2)

    def test_registered_user_gets_a_challenge(self):
        self._register_device()
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        self.assertIn("challenge", challenge)

    def _register_software_key(self, credential_id):
        private_key = ec.generate_private_key(ec.SECP256R1())
        public_key = ES256.from_cryptography_key(private_key.public_key())
        self._register_device(
            auth_data=self._fake_auth_data(credential_id, public_key)
        )
        return private_key

    def _sign_challenge(self, private_key, credential_id, challenge):
        """
        Answer the challenge as a key holding this private key and this
        credential ID does.
        """
        client_data = json.dumps(
            {
                "type": "webauthn.get",
                "challenge": challenge["challenge"],
                "origin": "https://localhost:8080",
            }
        )
        # RP ID hash, user present flag, signature counter.
        authenticator_data = (
            hashlib.sha256(challenge["rpId"].encode()).digest()
            + b"\x01"
            + b"\x00\x00\x00\x01"
        )
        signature = private_key.sign(
            authenticator_data + hashlib.sha256(client_data).digest(),
            ec.ECDSA(hashes.SHA256()),
        )
        return {
            "id": websafe_encode(credential_id),
            "rawId": websafe_encode(credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": websafe_encode(client_data),
                "authenticatorData": websafe_encode(authenticator_data),
                "signature": websafe_encode(signature),
            },
        }

    def _log_in_with_key(
        self, private_key, credential_id, challenge, code=200
    ):
        # A key answers only to an ID the challenge offers.
        self.assertIn(
            websafe_encode(credential_id),
            [c["id"] for c in challenge.get("allowCredentials", [])],
        )
        return self.post(
            "auth/login",
            {
                "email": self.user["email"],
                "password": "mypassword",
                "fido_authentication_response": self._sign_challenge(
                    private_key, credential_id, challenge
                ),
            },
            code,
        )

    def test_log_in_with_a_key(self):
        credential_id = b"\x02" * 32
        private_key = self._register_software_key(credential_id)
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        tokens = self._log_in_with_key(private_key, credential_id, challenge)
        self.assertIn("access_token", tokens)

    def test_a_copied_login_cannot_be_played_again(self):
        credential_id = b"\x02" * 32
        private_key = self._register_software_key(credential_id)
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        # The session cookie holds the state of the challenge.
        session_cookie = self.app.get_cookie("session").value
        self._log_in_with_key(private_key, credential_id, challenge)
        self.app.set_cookie("session", session_cookie)
        self._log_in_with_key(private_key, credential_id, challenge, 400)

    def test_log_in_with_a_credential_id_starting_with_zero(self):
        # About one random ID in 256 starts with a zero byte. Its leading
        # zero bytes were lost on save: the browser was offered a shorter
        # ID, and the key was refused at every login.
        credential_id = b"\x00" + b"\x02" * 31
        private_key = self._register_software_key(credential_id)
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        self.assertEqual(
            [credential["id"] for credential in challenge["allowCredentials"]],
            [websafe_encode(credential_id)],
        )
        tokens = self._log_in_with_key(private_key, credential_id, challenge)
        self.assertIn("access_token", tokens)

    def _drop_stored_id_lengths(self):
        """
        Store the keys as Zou did before it kept the length of their ID.
        """
        legacy_fields = (
            "device_name",
            "aaguid",
            "credential_id",
            "public_key",
        )
        stored = Person.get(self.user["id"]).fido_credentials
        Person.get(self.user["id"]).update(
            {
                "fido_credentials": [
                    {field: credential[field] for field in legacy_fields}
                    for credential in stored
                ]
            }
        )
        persons_service.clear_person_cache()

    def test_log_in_with_a_key_saved_without_its_id_length(self):
        # Almost every key registered before the fix: no stored length,
        # and an ID that does not start with a zero byte.
        credential_id = b"\x02" * 32
        private_key = self._register_software_key(credential_id)
        self._drop_stored_id_lengths()

        challenge = self.get(f"auth/fido?email={self.user['email']}")
        tokens = self._log_in_with_key(private_key, credential_id, challenge)
        self.assertIn("access_token", tokens)

    def test_log_in_with_an_old_key_starting_with_zero(self):
        # Saved without its length too: the forms of the ID with one or
        # two leading zero bytes are offered next to the stored one.
        credential_id = b"\x00" + b"\x02" * 31
        private_key = self._register_software_key(credential_id)
        self._drop_stored_id_lengths()

        challenge = self.get(f"auth/fido?email={self.user['email']}")
        self.assertEqual(
            [credential["id"] for credential in challenge["allowCredentials"]],
            [
                websafe_encode(b"\x00" * zeros + b"\x02" * 31)
                for zeros in range(3)
            ],
        )
        tokens = self._log_in_with_key(private_key, credential_id, challenge)
        self.assertIn("access_token", tokens)

    def test_log_in_with_another_private_key_is_refused(self):
        credential_id = b"\x02" * 32
        self._register_software_key(credential_id)
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        other_key = ec.generate_private_key(ec.SECP256R1())
        refused = self._log_in_with_key(
            other_key, credential_id, challenge, 400
        )
        self.assertTrue(refused["wrong_OTP"])

    def test_an_added_form_of_an_old_key_lets_no_other_key_in(self):
        # The forms with leading zero bytes carry the public key of the
        # stored entry: only its private key can sign for them.
        self._register_software_key(b"\x02" * 32)
        self._drop_stored_id_lengths()
        challenge = self.get(f"auth/fido?email={self.user['email']}")
        other_key = ec.generate_private_key(ec.SECP256R1())
        refused = self._log_in_with_key(
            other_key, b"\x00" + b"\x02" * 32, challenge, 400
        )
        self.assertTrue(refused["wrong_OTP"])

    def test_registration_options_exclude_the_exact_id(self):
        # The shorter ID did not stop the same key from being registered
        # a second time.
        credential_id = b"\x00" + b"\x02" * 31
        self._register_software_key(credential_id)
        options = self.put("auth/fido", {})
        self.assertEqual(
            [credential["id"] for credential in options["excludeCredentials"]],
            [websafe_encode(credential_id)],
        )

    def test_unregister_device(self):
        result = self._register_device()
        recovery_code = result["otp_recovery_codes"][0]
        response = self.app.delete(
            "auth/fido",
            data=json.dumps(
                {
                    "device_name": "security-key",
                    "recovery_code": recovery_code,
                }
            ),
            headers=self.post_headers,
        )
        self.assertEqual(response.status_code, 200)
        person = Person.get(self.user["id"])
        self.assertFalse(person.fido_enabled)
        self.assertEqual(person.fido_credentials, [])

    def test_unregister_a_removed_device_keeps_the_recovery_code(self):
        # A key removed from another tab is refused before the 2FA code,
        # which a recovery code would spend for nothing.
        codes = self._register_device()["otp_recovery_codes"]
        self._register_device("second-key", recovery_code=codes[0])

        def unregister(device_name, recovery_code):
            return self.app.delete(
                "auth/fido",
                data=json.dumps(
                    {
                        "device_name": device_name,
                        "recovery_code": recovery_code,
                    }
                ),
                headers=self.post_headers,
            )

        self.assertEqual(unregister("second-key", codes[1]).status_code, 200)
        refused = unregister("second-key", codes[2])
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(
            json.loads(refused.data)["message"], "FIDO device not found."
        )
        self.assertEqual(unregister("security-key", codes[2]).status_code, 200)

    def test_unregister_device_wrong_otp(self):
        self._register_device()
        response = self.app.delete(
            "auth/fido",
            data=json.dumps(
                {"device_name": "security-key", "recovery_code": "wrong"}
            ),
            headers=self.post_headers,
        )
        self.assertEqual(response.status_code, 400)
        # The flag the clients read to tell a wrong code from another error,
        # as on the TOTP and email OTP routes.
        self.assertTrue(json.loads(response.data)["wrong_OTP"])
        self.assertTrue(Person.get(self.user["id"]).fido_enabled)

    def test_unregister_device_without_code(self):
        self._register_device()
        response = self.app.delete(
            "auth/fido",
            data=json.dumps({"device_name": "security-key"}),
            headers=self.post_headers,
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(json.loads(response.data)["wrong_OTP"])
        self.assertTrue(Person.get(self.user["id"]).fido_enabled)
