"""The Bash launcher installer preserves existing profiles and forwards arguments."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def install(checkout: Path, home: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "-C", str(checkout), "install"],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.parametrize(
    "definition",
    [
        "etal-swarm() { echo custom; }",
        "  etal-swarm ()\n{ echo custom; }",
        "function etal-swarm { echo custom; }",
        "function etal-swarm () { echo custom; }",
    ],
)
def test_install_preserves_existing_function(tmp_path, definition):
    profile = tmp_path / ".bashrc"
    original = f"return 1\n{definition}"
    profile.write_text(original)

    assert "already defined" in install(ROOT, tmp_path).stdout
    assert profile.read_text() == original


@pytest.mark.parametrize("original", [None, "# etal-swarm() { echo old; }"])
def test_install_adds_function_once(tmp_path, original):
    profile = tmp_path / ".bashrc"
    if original is not None:
        profile.write_text(original)

    assert "source ~/.bashrc" in install(ROOT, tmp_path).stdout
    installed = profile.read_text()
    if original is not None:
        assert installed.startswith(original + "\n")
    assert "etal-swarm() {" in installed

    assert "already defined" in install(ROOT, tmp_path).stdout
    assert profile.read_text() == installed


def test_installed_function_uses_checkout_and_callers_directory(tmp_path):
    checkout = tmp_path / "source checkout's path"
    checkout.mkdir()
    shutil.copy(ROOT / "Makefile", checkout)
    shutil.copytree(ROOT / "scripts", checkout / "scripts")
    project = tmp_path / "research project's path"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    install(checkout, home)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_stub = bin_dir / "make"
    make_stub.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\"\n")
    make_stub.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-c",
            'source "$HOME/.bashrc"; etal-swarm "$@"',
            "_",
            "login-codex",
            "PORT=8400",
            "SETTING=two words",
        ],
        cwd=project,
        env={**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        check=True,
    )
    assert result.stdout.split(b"\0") == [
        b"-C",
        os.fsencode(checkout),
        b"SANDBOX=docker",
        os.fsencode(f"DATA_DIR={project}/.etal"),
        b"login-codex",
        b"PORT=8400",
        b"SETTING=two words",
        b"",
    ]
