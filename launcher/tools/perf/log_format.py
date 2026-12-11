"""Build capture patterns from the firmware's printf formats."""
import re

from build.c_header import read_define


def log_pattern(header, name, fields, *, prefix="", suffix=""):
    """Match a literal format using caller-supplied named patterns for its fields."""
    parts = re.split(r"%[+\d.]*(?:ll|z)?[sudf]", prefix + read_define(header, name) + suffix)
    if len(parts) != len(fields) + 1:
        raise ValueError(f"{name}: format fields differ from parser")
    literals = [re.escape(part.replace("%%", "%")) for part in parts]
    captures = [rf"\s*(?P<{field}>{pattern})" for field, pattern in fields]
    return "".join(literal + capture for literal, capture in zip(literals, captures)) + literals[-1]
