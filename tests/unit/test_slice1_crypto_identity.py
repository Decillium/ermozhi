"""Unit tests for AES-256-GCM envelope encryption and Meta BSUID/E.164 HMAC identity."""

from __future__ import annotations

import base64
import os

import pytest

from src.platform.security import (
    AesGcmTargetCipher,
    DeliveryTarget,
    EncryptedDeliveryTarget,
    EncryptionError,
    InvalidIdentityError,
    build_conversation_ref,
    build_target_aad,
    compute_participant_ref,
    is_valid_bsuid,
    normalize_e164_phone,
    resolve_delivery_target,
    verify_meta_verify_token,
)
from src.platform.security.signature import SecurityConfigurationError


def test_aes_gcm_round_trip_phone_and_bsuid() -> None:
    key1 = os.urandom(32)
    cipher = AesGcmTargetCipher(keyring={"k1": key1}, active_key_id="k1")
    aad = build_target_aad("msg_1", "part_abc", "conv_part_abc")

    for target in (
        DeliveryTarget(kind="bsuid", value="IN.40731866125599102847"),
        DeliveryTarget(kind="phone", value="919876543210"),
    ):
        encrypted = cipher.encrypt(target, aad=aad)
        assert encrypted.key_id == "k1"
        assert encrypted.alg == "AES-256-GCM"
        assert target.value not in encrypted.ciphertext_b64

        decrypted = cipher.decrypt(encrypted, aad=aad)
        assert decrypted == target


def test_aes_gcm_wrong_aad_and_tampered_ciphertext_rejected() -> None:
    cipher = AesGcmTargetCipher(keyring={"k1": os.urandom(32)}, active_key_id="k1")
    target = DeliveryTarget(kind="bsuid", value="IN.99887766554433221100")
    aad_ok = build_target_aad("msg_1", "part_1", "conv_1")
    aad_wrong = build_target_aad("msg_2", "part_1", "conv_1")

    encrypted = cipher.encrypt(target, aad=aad_ok)

    with pytest.raises(EncryptionError, match="authentication failed"):
        cipher.decrypt(encrypted, aad=aad_wrong)

    raw_ct = bytearray(base64.b64decode(encrypted.ciphertext_b64))
    raw_ct[0] ^= 0xFF
    tampered = EncryptedDeliveryTarget(
        key_id=encrypted.key_id,
        nonce_b64=encrypted.nonce_b64,
        ciphertext_b64=base64.b64encode(bytes(raw_ct)).decode("ascii"),
    )
    with pytest.raises(EncryptionError, match="authentication failed"):
        cipher.decrypt(tampered, aad=aad_ok)


def test_aes_gcm_key_rotation_decrypts_old_and_encrypts_with_active() -> None:
    k1 = os.urandom(32)
    k2 = os.urandom(32)
    aad = build_target_aad("msg_rot", "part_rot", "conv_rot")
    target = DeliveryTarget(kind="phone", value="919876543210")

    old_cipher = AesGcmTargetCipher(keyring={"k1": k1}, active_key_id="k1")
    old_envelope = old_cipher.encrypt(target, aad=aad)

    rotated_cipher = AesGcmTargetCipher(keyring={"k1": k1, "k2": k2}, active_key_id="k2")
    assert rotated_cipher.active_key_id == "k2"
    assert rotated_cipher.decrypt(old_envelope, aad=aad) == target

    new_envelope = rotated_cipher.encrypt(target, aad=aad)
    assert new_envelope.key_id == "k2"
    assert rotated_cipher.decrypt(new_envelope, aad=aad) == target

    with pytest.raises(EncryptionError, match="Unknown encryption key_id"):
        old_cipher.decrypt(new_envelope, aad=aad)


def test_aes_gcm_rejects_short_key_and_missing_active() -> None:
    with pytest.raises(EncryptionError, match="exactly 32 bytes"):
        AesGcmTargetCipher(keyring={"k1": b"short"}, active_key_id="k1")
    with pytest.raises(EncryptionError, match="not present"):
        AesGcmTargetCipher(keyring={"k1": os.urandom(32)}, active_key_id="k9")


def test_bsuid_and_e164_resolution_and_hmac_stability() -> None:
    hmac_key = os.urandom(32)
    other_key = os.urandom(32)
    bsuid = "IN.40731866125599102847"

    assert is_valid_bsuid(bsuid) is True
    assert is_valid_bsuid("919876543210") is False
    assert normalize_e164_phone("+91 98765-43210") == "919876543210"
    assert normalize_e164_phone("whatsapp:+919876543210") == "919876543210"
    assert normalize_e164_phone("invalid") is None

    # Prefer BSUID when both BSUID and phone exist
    t_both = resolve_delivery_target(from_user_id=bsuid, from_phone="919876543210")
    t_bsuid_only = resolve_delivery_target(contact_user_id=bsuid)
    assert t_both == DeliveryTarget(kind="bsuid", value=bsuid)
    assert t_bsuid_only == t_both

    # Same participant_ref whether phone is visible or hidden via username
    ref_both = compute_participant_ref(t_both, hmac_key)
    ref_bsuid_only = compute_participant_ref(t_bsuid_only, hmac_key)
    assert ref_both == ref_bsuid_only
    assert len(ref_both) == 32
    assert bsuid not in ref_both
    assert build_conversation_ref(ref_both) == f"conv_{ref_both}"

    # Different HMAC key produces different participant_ref
    assert compute_participant_ref(t_both, other_key) != ref_both

    # Phone fallback when no BSUID is present
    t_phone = resolve_delivery_target(from_phone="+919876543210")
    assert t_phone == DeliveryTarget(kind="phone", value="919876543210")
    ref_phone = compute_participant_ref(t_phone, hmac_key)
    assert ref_phone != ref_both

    with pytest.raises(InvalidIdentityError):
        resolve_delivery_target(from_user_id="bad", from_phone="abc")


def test_verify_meta_verify_token_fail_closed() -> None:
    assert verify_meta_verify_token("secret_tok", "secret_tok", "subscribe") is True
    assert verify_meta_verify_token("wrong", "secret_tok", "subscribe") is False
    assert verify_meta_verify_token("secret_tok", "secret_tok", "unsubscribe") is False
    with pytest.raises(SecurityConfigurationError):
        verify_meta_verify_token("tok", "", "subscribe")
