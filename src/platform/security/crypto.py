"""AES-256-GCM envelope encryption with AAD binding and multi-key rotation."""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.contracts.v1.common import DeliveryTarget, EncryptedDeliveryTarget
from src.platform.security.signature import SecurityError

AES_256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12


class EncryptionError(SecurityError):
    """Raised when AES-256-GCM encryption or decryption fails."""


def build_target_aad(
    message_id: str,
    participant_ref: str,
    conversation_ref: str,
) -> bytes:
    """Build deterministic AAD binding ciphertext to message, participant, and conversation."""
    return f"{message_id}|{participant_ref}|{conversation_ref}".encode()


class AesGcmTargetCipher:
    """AES-256-GCM cipher for ephemeral queue-only delivery target protection."""

    def __init__(self, keyring: dict[str, bytes], active_key_id: str) -> None:
        if not keyring:
            raise EncryptionError("Encryption keyring must contain at least one key.")
        if active_key_id not in keyring:
            raise EncryptionError(
                f"Active key_id '{active_key_id}' is not present in encryption keyring."
            )

        validated_aeads: dict[str, AESGCM] = {}
        for key_id, key_bytes in keyring.items():
            if not key_id.strip():
                raise EncryptionError("Key IDs must be non-empty strings.")
            if len(key_bytes) != AES_256_KEY_BYTES:
                raise EncryptionError(
                    f"Key '{key_id}' must be exactly {AES_256_KEY_BYTES} bytes "
                    f"(got {len(key_bytes)})."
                )
            validated_aeads[key_id] = AESGCM(key_bytes)

        self._aeads = validated_aeads
        self._active_key_id = active_key_id

    @property
    def active_key_id(self) -> str:
        """Return the key ID currently used for new encryptions."""
        return self._active_key_id

    def encrypt(
        self,
        target: DeliveryTarget,
        *,
        aad: bytes,
    ) -> EncryptedDeliveryTarget:
        """Encrypt `target` using the active AES-256-GCM key and unique 96-bit CSPRNG nonce."""
        nonce = os.urandom(GCM_NONCE_BYTES)
        plaintext = target.model_dump_json().encode("utf-8")
        ciphertext = self._aeads[self._active_key_id].encrypt(nonce, plaintext, aad)
        return EncryptedDeliveryTarget(
            key_id=self._active_key_id,
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
        )

    def decrypt(
        self,
        encrypted: EncryptedDeliveryTarget,
        *,
        aad: bytes,
    ) -> DeliveryTarget:
        """Decrypt `encrypted` using the envelope's `key_id` and verify GCM tag + AAD."""
        aead = self._aeads.get(encrypted.key_id)
        if aead is None:
            raise EncryptionError(
                f"Unknown encryption key_id '{encrypted.key_id}'; cannot decrypt target."
            )

        try:
            nonce = base64.b64decode(encrypted.nonce_b64, validate=True)
            ciphertext = base64.b64decode(encrypted.ciphertext_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise EncryptionError(f"Malformed base64 in encrypted target envelope: {exc}") from exc

        if len(nonce) != GCM_NONCE_BYTES:
            raise EncryptionError(
                f"Invalid GCM nonce length: expected {GCM_NONCE_BYTES} bytes, got {len(nonce)}."
            )

        try:
            plaintext = aead.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise EncryptionError(
                "AES-256-GCM authentication failed (tampered ciphertext, wrong key, or wrong AAD)."
            ) from exc

        try:
            return DeliveryTarget.model_validate_json(plaintext)
        except Exception as exc:
            raise EncryptionError(f"Decrypted target payload failed validation: {exc}") from exc
