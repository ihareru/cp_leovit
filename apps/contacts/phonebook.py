import json
from pathlib import Path

from django.conf import settings


def load_phonebook():
    """Read the temporary directory from private, non-versioned storage."""
    path = Path(settings.PRIVATE_UPLOAD_ROOT) / "contacts" / "phonebook.json"
    with path.open(encoding="utf-8") as source:
        data = json.load(source)

    if not isinstance(data, dict):
        raise ValueError("Invalid phonebook structure")
    if not isinstance(data.get("address"), str):
        raise ValueError("Invalid phonebook address")
    sections = data.get("sections")
    if not isinstance(sections, list):
        raise ValueError("Invalid phonebook sections")

    for section in sections:
        if (
            not isinstance(section, dict)
            or not isinstance(section.get("title"), str)
            or not isinstance(section.get("major"), bool)
            or not isinstance(section.get("rows"), list)
        ):
            raise ValueError("Invalid phonebook section")
        for row in section["rows"]:
            if (
                not isinstance(row, list)
                or len(row) != 6
                or not all(isinstance(cell, str) for cell in row)
            ):
                raise ValueError("Invalid phonebook row")

    return data
