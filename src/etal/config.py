"""Process configuration read from the environment."""

import os
from dataclasses import dataclass
from pathlib import Path

HOST = "127.0.0.1"


@dataclass(frozen=True)
class Config:
    port: int = 8000
    data_dir: Path = Path("data")

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            port=int(os.environ.get("PORT", cls.port)),
            data_dir=Path(os.environ.get("DATA_DIR", cls.data_dir)),
        )
