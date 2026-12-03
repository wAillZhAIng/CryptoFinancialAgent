"""Secret-redacting structured logging configuration."""

from __future__ import annotations

import logging
import re

_SENSITIVE_PATTERN = re.compile(
    r"(?i)(api[_-]?key|api[_-]?secret|passphrase|password|authorization|totp[_-]?secret|kek|dek)"
    r"(\s*[:=]\s*['\"]?)([^\s,'\"\}]+)"
)


class SecretRedactionFilter(logging.Filter):
    """Mask sensitive credentials before any log message is emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _SENSITIVE_PATTERN.sub(r"\1\2[REDACTED]", record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: "[REDACTED]"
                    if any(
                        tok in str(k).lower()
                        for tok in ("secret", "password", "passphrase", "api_key", "token", "kek")
                    )
                    else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _SENSITIVE_PATTERN.sub(r"\1\2[REDACTED]", arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        handler.addFilter(SecretRedactionFilter())
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.addFilter(SecretRedactionFilter())
