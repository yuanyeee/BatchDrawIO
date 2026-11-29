"""Encoding utilities for Shift-JIS (CP932) and UTF-8 mainframe/batch exports."""

from __future__ import annotations

from pathlib import Path


def read_text_with_encoding(path: str | Path, encoding: str = "auto") -> tuple[str, str]:
    """Read a text file safely, handling UTF-8 (with/without BOM) and CP932 (Shift-JIS).

    Returns:
        (decoded_text, encoding_used)
    """
    raw = Path(path).read_bytes()

    if encoding != "auto":
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            return raw.decode(encoding, errors="replace"), f"{encoding} (replace)"

    # Auto-detection order:
    # 1) UTF-8 with optional BOM (strict)
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass

    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    # 2) CP932 / Shift-JIS strict
    try:
        return raw.decode("cp932"), "cp932"
    except UnicodeDecodeError:
        pass

    # 3) CP932 with replacement for vendor/half-width edge cases
    return raw.decode("cp932", errors="replace"), "cp932 (replace)"


def read_text_safe(path: str | Path, encoding: str = "auto") -> str:
    """Convenience wrapper returning only the decoded text."""
    text, _ = read_text_with_encoding(path, encoding=encoding)
    return text
