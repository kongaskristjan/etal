"""What the storage area mixins share: the connection, the data directory and the clock."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path


def utc_now() -> str:
    """The current time as ISO 8601 UTC text; fixed width, so it sorts chronologically."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


class StoreBase:
    """Attributes every area mixin relies on; `Storage` sets them when it opens."""

    data_dir: Path
    db: sqlite3.Connection
