"""Immutable TRC-20 payment integrity guard & official support contact verification."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from cryptoagent.core.config import Settings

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
    contract_address: str
    receiver_pinned: bool
    qr_verified: bool | None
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


def verify_payment_integrity(
    settings: Settings,
    *,
    qr_file_path: str | Path | None = None,
    raise_on_error: bool = True,
) -> PaymentIntegrityReport:
    """Verify TRC-20 receiver, USDT contract, optional receiver pin, and optional QR hash."""
    network = settings.tron_network.strip().lower()
    receiver = settings.tron_receiver_address.strip()
    contract = settings.active_tron_usdt_contract.strip()
    pinned_receiver = settings.tron_pinned_mainnet_receiver.strip()
    expected_qr_sha = settings.tron_qr_sha256.strip().lower()
    cfg_qr_path = settings.tron_qr_image_path.strip()
    resolved_qr_path = (
        Path(qr_file_path)
        if qr_file_path is not None
        else (Path(cfg_qr_path) if cfg_qr_path else None)
    )

    warnings: list[str] = []
    errors: list[tuple[str, str]] = []
    qr_verified: bool | None = None

    strict_addr = network == "mainnet"
    if not is_valid_tron_address(receiver, strict_base58=strict_addr):
        errors.append(
            ("invalid_receiver_address", f"Invalid TRON receiver address format: {receiver!r}")
        )
    if not is_valid_tron_address(contract, strict_base58=strict_addr):
        errors.append(
            ("invalid_contract_address", f"Invalid TRON USDT contract format: {contract!r}")
        )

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
        if pinned_receiver:
            if not is_valid_tron_address(pinned_receiver):
                errors.append(
                    ("invalid_pinned_receiver", f"Invalid pinned receiver: {pinned_receiver!r}")
                )
            elif receiver != pinned_receiver:
                errors.append(
                    (
                        "mainnet_receiver_tampered",
                        (
                            f"Configured receiver {receiver!r} does not match pinned "
                            f"mainnet receiver {pinned_receiver!r}"
                        ),
                    )
                )
        else:
            warnings.append("TRON_PINNED_MAINNET_RECEIVER is unset; pin it for tamper protection")
    else:
        if contract != NILE_TESTNET_USDT_CONTRACT:
            warnings.append(f"Using custom testnet USDT contract: {contract}")

    if expected_qr_sha:
        if resolved_qr_path is None or not resolved_qr_path.is_file():
            qr_verified = False
            errors.append(
                (
                    "payment_qr_missing",
                    f"Pinned payment QR image not found at {str(resolved_qr_path)!r}",
                )
            )
        else:
            actual_sha = compute_file_sha256(resolved_qr_path).lower()
            if actual_sha != expected_qr_sha:
                qr_verified = False
                errors.append(
                    (
                        "payment_qr_tampered",
                        (
                            f"Payment QR SHA-256 mismatch: expected {expected_qr_sha}, "
                            f"got {actual_sha}"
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
        contract_address=contract,
        receiver_pinned=bool(pinned_receiver and network == "mainnet"),
        qr_verified=qr_verified,
        support_telegram_handle=settings.normalized_support_telegram_handle,
        support_telegram_url=settings.support_telegram_url,
        warnings=warnings,
        errors=[msg for _code, msg in errors],
    )
