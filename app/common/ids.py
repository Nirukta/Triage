"""Row IDs: UUIDv7 strings (sortable). Python 3.12's uuid module lacks v7, so uuid-utils is used."""

from __future__ import annotations

import uuid_utils


def new_id() -> str:
    return str(uuid_utils.uuid7())
