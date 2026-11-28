# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
WebAuthn crypto core (py_webauthn 2.7.0). This is the only module that imports ``webauthn``;
import it lazily from endpoint bodies so a broken crypto wheel cannot affect the rest of the app.

Sign-count policy is ours, not the library's: we always pass 0 as the stored count and compare
afterwards, so a regression becomes a review flag instead of an exception.
"""

import json

import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)


class EngineError(Exception):
    """Any verification failure. The message is for logs, never for the client."""


def challenge_from_client_data(credential):
    """The base64url challenge the browser signed, read from clientDataJSON."""
    try:
        raw = base64url_to_bytes(credential["response"]["clientDataJSON"])
        challenge = json.loads(raw)["challenge"]
    except Exception as exc:
        raise EngineError(f"unreadable clientDataJSON: {exc}") from exc
    if not isinstance(challenge, str) or not challenge:
        raise EngineError("missing challenge")
    return challenge


def registration_options(rp_id, rp_name, employee, employee_name, user_handle, existing_credential_ids):
    """Creation options (as a JSON-able dict) and the challenge. Discoverable credential, UV required."""
    options = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name=rp_name,
        user_id=user_handle,
        user_name=employee,
        user_display_name=employee_name or employee,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(c)) for c in existing_credential_ids
        ],
    )
    return json.loads(options_to_json(options)), bytes_to_base64url(options.challenge)


def verify_registration(credential, challenge_b64, rp_id, origin):
    """Verify a creation response. Returns the values to store."""
    try:
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(challenge_b64),
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except Exception as exc:
        raise EngineError(f"registration failed: {exc}") from exc
    transports = (credential.get("response") or {}).get("transports") or []
    return {
        "credential_id": bytes_to_base64url(verified.credential_id),
        "public_key": bytes_to_base64url(verified.credential_public_key),
        "sign_count": verified.sign_count,
        "aaguid": str(verified.aaguid or ""),
        "backup_eligible": 1 if verified.credential_device_type == "multi_device" else 0,
        "backup_state": 1 if verified.credential_backed_up else 0,
        "transports": ",".join(str(t) for t in transports),
    }


def authentication_options(rp_id):
    """Request options for a discoverable credential (no username typed), UV required."""
    options = webauthn.generate_authentication_options(
        rp_id=rp_id,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return json.loads(options_to_json(options)), bytes_to_base64url(options.challenge)


def verify_authentication(credential, challenge_b64, rp_id, origin, public_key_b64):
    """Verify an assertion. Returns the authenticator's new sign count."""
    try:
        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(challenge_b64),
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=base64url_to_bytes(public_key_b64),
            credential_current_sign_count=0,
            require_user_verification=True,
        )
    except Exception as exc:
        raise EngineError(f"assertion failed: {exc}") from exc
    return verified.new_sign_count


def sign_count_regressed(stored, new):
    """
    True when the counter went backwards or stood still after having advanced. Authenticators
    that never count (Apple platform passkeys report 0 forever) are fine.
    """
    if stored == 0 and new == 0:
        return False
    return new <= stored
