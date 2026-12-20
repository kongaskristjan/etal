"""A stand-in for the `docker` CLI in tests (see the `fake_docker` fixture).

It records the arguments of every invocation in `$FAKE_DOCKER_DIR/calls.jsonl` and plays the
few commands the Docker sandbox uses. `exec` runs the command locally, with the environment of
its container's `run` and with the paths of that container's volumes mapped back to the host;
on a host without `setsid` it does what the container's `setsid --wait` does.
Files in the directory steer it: `network` holds what `network inspect` prints (it is missing
until `network create`), `stale` what `ps` prints, and `fail-run` makes `run` fail.
"""

import itertools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

state = Path(os.environ["FAKE_DOCKER_DIR"])
args = sys.argv[1:]
with (state / "calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\n")


def values(arguments: list[str], flag: str) -> list[str]:
    return [value for name, value in itertools.pairwise(arguments) if name == flag]


match args:
    case ["network", "inspect", *_]:
        if not (state / "network").exists():
            sys.exit("Error response from daemon: network etal not found")
        print((state / "network").read_text())
    case ["network", "create", *_]:
        (state / "network").write_text("true 127.0.0.1")
    case ["ps", *_]:
        print((state / "stale").read_text() if (state / "stale").exists() else "")
    case ["run", *rest]:
        if (state / "fail-run").exists():
            sys.exit("Unable to find image 'missing:latest' locally")
        container = {
            "env": dict(value.split("=", 1) for value in values(rest, "--env")),
            "volumes": [value.split(":")[:2] for value in values(rest, "--volume")],
        }
        (state / values(rest, "--name")[0]).write_text(json.dumps(container))
        print("0123456789ab")
    case ["inspect", *_]:
        print("127.0.0.1")
    case ["exec", "--workdir", directory, name, *command]:
        os.chdir(directory)
        args = ["exec", name, *command]
    case ["rm", "--force", *names]:
        for name in names:
            (state / name).unlink(missing_ok=True)
            for pid_file in Path("/tmp").glob(f"{name}-*.pid"):  # in the container's /tmp
                pid_file.unlink(missing_ok=True)

if args[0] == "exec":
    _, name, *command = args
    if not (state / name).exists():
        sys.exit(f"Error response from daemon: No such container: {name}")
    container = json.loads((state / name).read_text())

    def on_host(text: str) -> str:
        for host, inside in container["volumes"]:
            if text == inside or text.startswith(inside + "/"):
                return host + text[len(inside) :]
        return text

    env = os.environ | {name: on_host(value) for name, value in container["env"].items()}
    env["PATH"] = on_host("/opt/etal/kit") + os.pathsep + env["PATH"]  # as the image has it
    command = [on_host(argument) for argument in command]
    if command[:2] == ["setsid", "--wait"] and not shutil.which("setsid", path=env["PATH"]):
        # The image has util-linux `setsid`, a host may not (macOS): the same, as a new session.
        status = subprocess.run(command[2:], env=env, start_new_session=True).returncode
        sys.exit(status if status >= 0 else 128 - status)
    os.execvpe(command[0], command, env)
