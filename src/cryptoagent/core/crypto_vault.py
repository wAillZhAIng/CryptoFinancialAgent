"""Envelope encryption vault with pluggable KeyProvider (Local KEK -> Cloud KMS/Vault)."""

from __future__ import annotations

import base64
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_SIZE = 12


class KeyProvider(ABC):
    """Abstract Key Encryption Key (KEK) provider.

    Locally backed by LocalEnvelopeKeyProvider; in cloud production swap to AWS KMS,
    Aliyun KMS, or HashiCorp Vault without changing vault callers or database schema.
    """

    @abstractmethod
    def wrap_dek(self, dek: bytes) -> bytes:
        raise NotImplementedError

    @abstractmethod
    def unwrap_dek(self, wrapped_dek: bytes) -> bytes:
        raise NotImplementedError


class LocalEnvelopeKeyProvider(KeyProvider):
    """AES-256-GCM local KEK provider for zero-cost local & Tailscale SaaS development."""

    def __init__(self, kek_b64: str) -> None:
        kek = base64.b64decode(kek_b64)
        if len(kek) != 32:
            raise ValueError("LOCAL_KEK_B64 must decode to exactly 32 bytes (AES-256)")
        self._aead = AESGCM(kek)

    def wrap_dek(self, dek: bytes) -> bytes:
        nonce = os.urandom(_NONCE_SIZE)
        return nonce + self._aead.encrypt(nonce, dek, None)

    def unwrap_dek(self, wrapped_dek: bytes) -> bytes:
        nonce, ciphertext = wrapped_dek[:_NONCE_SIZE], wrapped_dek[_NONCE_SIZE:]
        return self._aead.decrypt(nonce, ciphertext, None)


@dataclass(frozen=True)
class EncryptedCredentialBundle:
    dek_enc: bytes
    api_key_enc: bytes
    api_secret_enc: bytes
    passphrase_enc: bytes | None


@dataclass(frozen=True)
class PlainCredentials:
    api_key: str
    api_secret: str
    passphrase: str | None = None


class EnvelopeVault:
    """Encrypts sensitive per-user secrets using a fresh random AES-256 DEK."""

    def __init__(self, key_provider: KeyProvider) -> None:
        self._provider = key_provider

    @staticmethod
    def _encrypt_with_dek(dek: bytes, plaintext: str) -> bytes:
        nonce = os.urandom(_NONCE_SIZE)
        return nonce + AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), None)

    @staticmethod
    def _decrypt_with_dek(dek: bytes, blob: bytes) -> str:
        nonce, ciphertext = blob[:_NONCE_SIZE], blob[_NONCE_SIZE:]
        return AESGCM(dek).decrypt(nonce, ciphertext, None).decode("utf-8")

    def encrypt_credentials(
        self,
        *,
        api_key: str,
        api_secret: str,
        passphrase: str | None = None,
    ) -> EncryptedCredentialBundle:
        dek = os.urandom(32)
        dek_enc = self._provider.wrap_dek(dek)
        return EncryptedCredentialBundle(
            dek_enc=dek_enc,
            api_key_enc=self._encrypt_with_dek(dek, api_key),
            api_secret_enc=self._encrypt_with_dek(dek, api_secret),
            passphrase_enc=(
                self._encrypt_with_dek(dek, passphrase) if passphrase is not None else None
            ),
        )

    def decrypt_credentials(self, bundle: EncryptedCredentialBundle) -> PlainCredentials:
        dek = self._provider.unwrap_dek(bundle.dek_enc)
        return PlainCredentials(
            api_key=self._decrypt_with_dek(dek, bundle.api_key_enc),
            api_secret=self._decrypt_with_dek(dek, bundle.api_secret_enc),
            passphrase=(
                self._decrypt_with_dek(dek, bundle.passphrase_enc)
                if bundle.passphrase_enc is not None
                else None
            ),
        )

    def encrypt_text(self, plaintext: str) -> str:
        """Encrypt a single sensitive string (e.g. TOTP secret) into a base64 token."""
        wrapped = self._provider.wrap_dek(plaintext.encode("utf-8"))
        return base64.b64encode(wrapped).decode("ascii")

    def decrypt_text(self, token_b64: str) -> str:
        raw = base64.b64decode(token_b64.encode("ascii"))
        return self._provider.unwrap_dek(raw).decode("utf-8")
