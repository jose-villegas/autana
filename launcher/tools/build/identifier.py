"""Identifiers stored in an asset pack name field."""

import re

from asset.asset_pack import NAME_BYTES


def is_identifier(text):
    """Whether text is an ASCII identifier that fits a pack name field."""
    return isinstance(text, str) and len(text) < NAME_BYTES and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text) is not None
