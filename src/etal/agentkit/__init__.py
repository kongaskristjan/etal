"""The agent kit: standard-library-only files shipped into the sandbox, and their installer."""

import shutil
from pathlib import Path

_HERE = Path(__file__).parent


def install_kit(directory: Path) -> None:
    """Install the `etal` command and the importable `etal_gpu` module into `directory`.

    The sandbox puts the directory on both `PATH` and `PYTHONPATH`. Both files only need a
    `python3` with its standard library.
    """
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_HERE / "cli.py", directory / "etal")
    (directory / "etal").chmod(0o755)
    shutil.copyfile(_HERE / "gpu.py", directory / "etal_gpu.py")
