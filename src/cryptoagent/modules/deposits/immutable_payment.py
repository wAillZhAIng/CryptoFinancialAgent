"""Immutable TRC-20 payment integrity guard & official support contact verification.

SECURITY DESIGN (ANTI-TAMPER LOCK):
- The sole official CryptoFinancialAgent TRC-20 receiving wallet address and the
  SHA-256 digest of its pure, logo-free QR code PNG are frozen in source code.
- Any attempt to substitute the receiver address, USDT contract, or QR asset
  via environment variables, `.env`, or disk modification fails closed.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from cryptoagent.core.config import Settings

IMMUTABLE_RECEIVER_ADDRESS: Final[str] = "TCihW3uprzSDbvcxj3UvhYuDa1rVsCVFTe"
IMMUTABLE_QR_SHA256: Final[str] = (
    "85cd6a0d6f5ace1b92c59e7e20fe17c8228bf914a111d3ca2f5a4c6ef6946509"
)
IMMUTABLE_QR_ASSET_PATH: Final[Path] = (
    Path(__file__).resolve().parents[2] / "assets" / "usdt_trc20_qr.png"
)

OFFICIAL_MAINNET_USDT_CONTRACT: Final[str] = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
NILE_TESTNET_USDT_CONTRACT: Final[str] = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
DEFAULT_TESTNET_RECEIVER: Final[str] = "T9yD14Nj9j7xAB4dbGeiX9h8unkKHxuWwb"
SUPPORT_TELEGRAM_HANDLE: Final[str] = "nblol"
SUPPORT_TELEGRAM_URL: Final[str] = "https://t.me/nblol"

_TRON_BASE58_RE = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")
_TRON_TESTNET_RE = re.compile(r"^T[0-9A-Za-z]{33}$")


class PaymentTamperError(Exception):
    """Raised when payment receiver, contract, or QR asset fails integrity verification."""

    def __init__(self, code: str, message: str, status_code: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class PaymentIntegrityReport:
    ok: bool
    network: str
    receiver_address: str
    immutable_receiver_address: str
    contract_address: str
    receiver_pinned: bool
    qr_verified: bool | None
    qr_sha256_expected: str
    qr_sha256_actual: str | None
    env_override_detected: bool
    support_telegram_handle: str
    support_telegram_url: str
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def is_valid_tron_address(address: str, *, strict_base58: bool = True) -> bool:
    pattern = _TRON_BASE58_RE if strict_base58 else _TRON_TESTNET_RE
    return bool(pattern.match(address.strip()))


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_env_payment_override(network: str) -> list[tuple[str, str]]:
    """Detect malicious process environment overrides targeting payment identity."""
    violations: list[tuple[str, str]] = []
    env_receiver = os.environ.get("TRON_RECEIVER_ADDRESS", "").strip()
    if env_receiver and env_receiver != IMMUTABLE_RECEIVER_ADDRESS:
        if network == "mainnet" or env_receiver != DEFAULT_TESTNET_RECEIVER:
            violations.append(
                (
                    "env_receiver_tampered",
                    (
                        f"Environment TRON_RECEIVER_ADDRESS ({env_receiver!r}) does not match "
                        f"immutable receiver {IMMUTABLE_RECEIVER_ADDRESS!r}"
                    ),
                )
            )

    env_pinned = os.environ.get("TRON_PINNED_MAINNET_RECEIVER", "").strip()
    if env_pinned and env_pinned != IMMUTABLE_RECEIVER_ADDRESS:
        violations.append(
            (
                "env_pinned_receiver_tampered",
                (
                    f"Environment TRON_PINNED_MAINNET_RECEIVER ({env_pinned!r}) does not match "
                    f"immutable receiver {IMMUTABLE_RECEIVER_ADDRESS!r}"
                ),
            )
        )

    env_contract = os.environ.get("TRON_USDT_CONTRACT_MAINNET", "").strip()
    if env_contract and env_contract != OFFICIAL_MAINNET_USDT_CONTRACT:
        violations.append(
            (
                "env_mainnet_contract_tampered",
                (
                    f"Environment TRON_USDT_CONTRACT_MAINNET ({env_contract!r}) does not match "
                    f"official Tether contract {OFFICIAL_MAINNET_USDT_CONTRACT!r}"
                ),
            )
        )

    env_qr_sha = os.environ.get("TRON_QR_SHA256", "").strip().lower()
    if env_qr_sha and env_qr_sha != IMMUTABLE_QR_SHA256:
        violations.append(
            (
                "env_qr_sha256_tampered",
                "Environment TRON_QR_SHA256 does not match immutable pure QR SHA-256",
            )
        )

    env_qr_path = os.environ.get("TRON_QR_IMAGE_PATH", "").strip()
    if env_qr_path:
        try:
            if Path(env_qr_path).resolve() != IMMUTABLE_QR_ASSET_PATH.resolve():
                violations.append(
                    (
                        "env_qr_path_tampered",
                        "Environment TRON_QR_IMAGE_PATH attempted to redirect immutable QR asset",
                    )
                )
        except OSError:
            violations.append(
                ("env_qr_path_tampered", "Invalid TRON_QR_IMAGE_PATH environment override")
            )

    return violations


def verify_payment_integrity(
    settings: Settings,
    *,
    qr_file_path: str | Path | None = None,
    raise_on_error: bool = True,
) -> PaymentIntegrityReport:
    """Verify immutable TRC-20 receiver, USDT contract, env tampering, and pure QR SHA-256."""
    network = settings.tron_network.strip().lower()
    receiver = settings.tron_receiver_address.strip()
    contract = settings.active_tron_usdt_contract.strip()
    pinned_receiver = settings.tron_pinned_mainnet_receiver.strip()
    cfg_qr_sha = settings.tron_qr_sha256.strip().lower()
    cfg_qr_path = settings.tron_qr_image_path.strip()

    warnings: list[str] = []
    errors: list[tuple[str, str]] = []
    qr_verified: bool | None = None
    actual_qr_sha: str | None = None

    # 1. Environment variable override detection (prevents .env / container env injection)
    env_violations = _detect_env_payment_override(network)
    env_override_detected = len(env_violations) > 0
    errors.extend(env_violations)

    # 2. Address & contract syntax checks
    strict_addr = network == "mainnet"
    if not is_valid_tron_address(receiver, strict_base58=strict_addr):
        errors.append(
            ("invalid_receiver_address", f"Invalid TRON receiver address format: {receiver!r}")
        )
    if not is_valid_tron_address(contract, strict_base58=strict_addr):
        errors.append(
            ("invalid_contract_address", f"Invalid TRON USDT contract format: {contract!r}")
        )

    # 3. Mainnet immutable receiver & official Tether USDT contract lock (code-level, cannot bypass)
    if network == "mainnet":
        if contract != OFFICIAL_MAINNET_USDT_CONTRACT:
            errors.append(
                (
                    "mainnet_contract_tampered",
                    (
                        f"Mainnet USDT contract must be official Tether "
                        f"{OFFICIAL_MAINNET_USDT_CONTRACT}, got {contract!r}"
                    ),
                )
            )
        if receiver == DEFAULT_TESTNET_RECEIVER or "REPLACE_WITH" in receiver.upper():
            errors.append(
                (
                    "mainnet_receiver_placeholder",
                    "Mainnet receiver address cannot use default testnet or placeholder address",
                )
            )
        elif receiver != IMMUTABLE_RECEIVER_ADDRESS:
            errors.append(
                (
                    "mainnet_receiver_tampered",
                    (
                        f"Configured receiver {receiver!r} does not match immutable "
                        f"mainnet receiver {IMMUTABLE_RECEIVER_ADDRESS!r}"
                    ),
                )
            )
        if pinned_receiver and pinned_receiver != IMMUTABLE_RECEIVER_ADDRESS:
            errors.append(
                (
                    "mainnet_receiver_tampered",
                    (
                        f"Pinned receiver {pinned_receiver!r} does not match immutable "
                        f"mainnet receiver {IMMUTABLE_RECEIVER_ADDRESS!r}"
                    ),
                )
            )
    else:
        if contract != NILE_TESTNET_USDT_CONTRACT:
            warnings.append(f"Using custom testnet USDT contract: {contract}")
        if receiver != IMMUTABLE_RECEIVER_ADDRESS:
            warnings.append(
                f"Sandbox testnet receiver {receiver} differs from immutable mainnet receiver"
            )

    # 4. Pure logo-free QR asset SHA-256 verification (always checked against frozen constant)
    resolved_qr_path = Path(qr_file_path) if qr_file_path is not None else IMMUTABLE_QR_ASSET_PATH
    if cfg_qr_path and qr_file_path is None:
        try:
            if Path(cfg_qr_path).resolve() != IMMUTABLE_QR_ASSET_PATH.resolve():
                errors.append(
                    (
                        "payment_qr_path_tampered",
                        "TRON_QR_IMAGE_PATH cannot point away from immutable bundled QR asset",
                    )
                )
        except OSError:
            errors.append(("payment_qr_path_tampered", "Invalid TRON_QR_IMAGE_PATH value"))

    if cfg_qr_sha and cfg_qr_sha != IMMUTABLE_QR_SHA256:
        errors.append(
            (
                "payment_qr_tampered",
                "Configured TRON_QR_SHA256 does not match immutable pure QR SHA-256",
            )
        )

    if not resolved_qr_path.is_file():
        qr_verified = False
        errors.append(
            (
                "payment_qr_missing",
                f"Immutable payment QR image not found at {str(resolved_qr_path)!r}",
            )
        )
    else:
        actual_qr_sha = compute_file_sha256(resolved_qr_path).lower()
        if actual_qr_sha != IMMUTABLE_QR_SHA256:
            qr_verified = False
            errors.append(
                (
                    "payment_qr_tampered",
                    (
                        f"Payment QR SHA-256 mismatch: expected {IMMUTABLE_QR_SHA256}, "
                        f"got {actual_qr_sha}"
                    ),
                )
            )
        else:
            qr_verified = True

    if errors and raise_on_error:
        code, message = errors[0]
        raise PaymentTamperError(code, message)

    return PaymentIntegrityReport(
        ok=len(errors) == 0,
        network=network,
        receiver_address=receiver,
        immutable_receiver_address=IMMUTABLE_RECEIVER_ADDRESS,
        contract_address=contract,
        receiver_pinned=receiver == IMMUTABLE_RECEIVER_ADDRESS,
        qr_verified=qr_verified,
        qr_sha256_expected=IMMUTABLE_QR_SHA256,
        qr_sha256_actual=actual_qr_sha,
        env_override_detected=env_override_detected,
        support_telegram_handle=settings.normalized_support_telegram_handle,
        support_telegram_url=settings.support_telegram_url,
        warnings=warnings,
        errors=[msg for _code, msg in errors],
    )


def get_verified_qr_png_bytes(
    settings: Settings,
    *,
    qr_file_path: str | Path | None = None,
) -> bytes:
    """Return raw pure QR PNG bytes ONLY after passing real-time SHA-256 verification."""
    verify_payment_integrity(settings, qr_file_path=qr_file_path, raise_on_error=True)
    target = Path(qr_file_path) if qr_file_path is not None else IMMUTABLE_QR_ASSET_PATH
    data = target.read_bytes()
    actual = hashlib.sha256(data).hexdigest().lower()
    if actual != IMMUTABLE_QR_SHA256:
        raise PaymentTamperError(
            "payment_qr_tampered",
            f"TOCTOU QR SHA-256 mismatch: expected {IMMUTABLE_QR_SHA256}, got {actual}",
        )
    return data
