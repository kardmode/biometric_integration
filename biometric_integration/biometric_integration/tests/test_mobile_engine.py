# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
WebAuthn engine tests with a software authenticator. Needs ``webauthn==2.7.0`` (bench env), not Frappe:

    cd ~/frappe-bench/apps/biometric_integration
    ../../env/bin/python -m unittest biometric_integration.biometric_integration.tests.test_mobile_engine
"""

import unittest

try:
    from biometric_integration.biometric_integration.mobile import engine
except ImportError:  # webauthn not installed (for example on a plain Windows Python)
    engine = None

from biometric_integration.biometric_integration.tests.soft_authenticator import (
    EDDSA,
    ES256,
    SoftAuthenticator,
)

RP = "punch.test"
ORIGIN = "https://punch.test"


@unittest.skipIf(engine is None, "webauthn is not installed")
class TestEngine(unittest.TestCase):
    def register(self, auth=None, **overrides):
        auth = auth or SoftAuthenticator()
        options, challenge = engine.registration_options(
            RP, "Test", "EMP-1", "Test Person", b"u" * 32, []
        )
        args = {"challenge_b64": challenge, "rp_id": RP, "origin": ORIGIN}
        args.update(overrides)
        credential = auth.registration(**args)
        return auth, options, challenge, credential

    def assert_fails(self, func, *args):
        with self.assertRaises(engine.EngineError):
            func(*args)

    def test_registration_options_require_uv_and_discoverable(self):
        options, challenge = engine.registration_options(RP, "Test", "EMP-1", "Test Person", b"u" * 32, ["AAAA"])
        self.assertEqual(options["authenticatorSelection"]["residentKey"], "required")
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["attestation"], "none")
        self.assertEqual(options["rp"]["id"], RP)
        self.assertEqual(len(options["excludeCredentials"]), 1)
        self.assertEqual(options["challenge"], challenge)

    def test_registration_roundtrip(self):
        auth, _options, challenge, credential = self.register()
        stored = engine.verify_registration(credential, challenge, RP, ORIGIN)
        self.assertEqual(engine.challenge_from_client_data(credential), challenge)
        self.assertEqual(stored["sign_count"], 0)
        self.assertTrue(stored["credential_id"] and stored["public_key"])

    def test_registration_rejections(self):
        _a, _o, challenge, credential = self.register()
        self.assert_fails(engine.verify_registration, credential, "wrongchallenge", RP, ORIGIN)
        self.assert_fails(engine.verify_registration, credential, challenge, RP, "https://evil.test")
        self.assert_fails(engine.verify_registration, credential, challenge, "other.test", ORIGIN)
        _a, _o, challenge, credential = self.register(uv=False)
        self.assert_fails(engine.verify_registration, credential, challenge, RP, ORIGIN)
        _a, _o, challenge, credential = self.register(rp_id="other.test")
        self.assert_fails(engine.verify_registration, credential, challenge, RP, ORIGIN)

    def assertion(self, auth, **overrides):
        _options, challenge = engine.authentication_options(RP)
        args = {"challenge_b64": challenge, "rp_id": RP, "origin": ORIGIN, "sign_count": 1}
        args.update(overrides)
        return challenge, auth.assertion(**args)

    def test_authentication_roundtrip_for_each_algorithm(self):
        for alg in (ES256, EDDSA):
            auth, _o, reg_challenge, credential = self.register(SoftAuthenticator(alg, f"alg{alg}"))
            stored = engine.verify_registration(credential, reg_challenge, RP, ORIGIN)
            challenge, assertion = self.assertion(auth, sign_count=7)
            self.assertEqual(engine.verify_authentication(assertion, challenge, RP, ORIGIN, stored["public_key"]), 7)

    def test_authentication_rejections(self):
        auth, _o, reg_challenge, credential = self.register()
        key = engine.verify_registration(credential, reg_challenge, RP, ORIGIN)["public_key"]
        challenge, assertion = self.assertion(auth)
        self.assert_fails(engine.verify_authentication, assertion, "wrongchallenge", RP, ORIGIN, key)
        self.assert_fails(engine.verify_authentication, assertion, challenge, RP, "https://evil.test", key)
        self.assert_fails(engine.verify_authentication, assertion, challenge, "other.test", ORIGIN, key)
        challenge, assertion = self.assertion(auth, uv=False)
        self.assert_fails(engine.verify_authentication, assertion, challenge, RP, ORIGIN, key)

    def test_signature_from_a_different_key_is_rejected(self):
        auth, _o, reg_challenge, credential = self.register(SoftAuthenticator(ES256, "owner"))
        owner_key = engine.verify_registration(credential, reg_challenge, RP, ORIGIN)["public_key"]
        thief = SoftAuthenticator(ES256, "thief")
        challenge, assertion = self.assertion(thief)
        self.assert_fails(engine.verify_authentication, assertion, challenge, RP, ORIGIN, owner_key)
        self.assertIsNotNone(owner_key)

    def test_challenge_from_garbage(self):
        self.assert_fails(engine.challenge_from_client_data, {})
        self.assert_fails(engine.challenge_from_client_data, {"response": {"clientDataJSON": "!!"}})

    def test_sign_count_policy(self):
        self.assertFalse(engine.sign_count_regressed(0, 0))  # Apple passkeys never count
        self.assertFalse(engine.sign_count_regressed(0, 1))
        self.assertFalse(engine.sign_count_regressed(5, 6))
        self.assertTrue(engine.sign_count_regressed(5, 5))
        self.assertTrue(engine.sign_count_regressed(5, 3))
        self.assertTrue(engine.sign_count_regressed(5, 0))


if __name__ == "__main__":
    unittest.main()
