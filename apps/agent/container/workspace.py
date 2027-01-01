#!/usr/bin/env python3
"""Creates the dedicated clone of the coding agent and starts the containers only on such a clone."""

import os
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

# A guard against mounting a working clone by mistake, not a security boundary.
MARKER = "agent-clone"
COMPOSE = Path(__file__).resolve().parent / "compose.yaml"


class Refused(Exception):
    pass


def write_new(path, text):
    # Mode "x" fails on an existing file or link, so nothing is written through it.
    with open(path, "x", encoding="utf-8") as file:
        file.write(text)


def create(source, directory):
    # Git stores the source URL in .git/config of the clone, which the agent reads.
    url = urlsplit(source)
    if url.password is not None or (url.scheme in ("http", "https") and url.username is not None):
        raise Refused("the source URL holds a credential; use a local path or a credential helper")
    # Path drops a trailing slash, which would hide a dangling link; "" becomes ".".
    if os.path.lexists(Path(directory)):
        raise Refused(f"{directory} already exists")
    target = Path(directory).resolve()
    for parent in target.parents:
        if os.path.lexists(parent / ".git"):
            raise Refused(f"{target} lies inside the Git work tree {parent}")
    # --no-local copies the objects, so the clone shares no file with the source.
    done = subprocess.run(["git", "clone", "--no-local", "--", source, str(target)])
    if done.returncode != 0:
        return done.returncode
    git = target / ".git"
    (git / "hooks").mkdir(exist_ok=True)
    write_new(git / "commondir", ".\n")
    write_new(git / "config.worktree", "")
    write_new(git / MARKER, "Dedicated clone of the coding agent.\n")
    print(f"Created {target}")
    return 0


def mode(path):
    try:
        return os.lstat(path).st_mode
    except FileNotFoundError:
        return 0


# Only the file system is read: Git must never run here, because .git of the clone is not trusted.
def check(clone):
    git = clone / ".git"
    if not stat.S_ISDIR(mode(git)):
        raise Refused(f"{git} is not a real directory")
    for name in (MARKER, "config", "commondir", "config.worktree"):
        if not stat.S_ISREG(mode(git / name)):
            raise Refused(f"{git / name} is not a regular file; only a clone made by 'create' is started")
    if (git / "commondir").read_bytes() not in (b".", b".\n"):
        raise Refused(f"{git / 'commondir'} does not contain '.'")
    hooks = git / "hooks"
    if not mode(hooks):
        # Docker would create a missing mount source as root.
        hooks.mkdir()
    elif not stat.S_ISDIR(mode(hooks)):
        raise Refused(f"{hooks} is not a real directory")


def up(directory):
    clone = Path(directory).resolve()
    check(clone)
    return subprocess.run(["docker", "compose", "-f", str(COMPOSE), "up", "-d"],
                          env={**os.environ, "AGENT_WORKSPACE": str(clone)}).returncode


def main(args):
    commands = {("create", 3): create, ("up", 2): up}
    command = commands.get((args[0], len(args))) if args else None
    if not command:
        print("usage: workspace.py create <source> <directory> | up <directory>", file=sys.stderr)
        return 2
    try:
        return command(*args[1:])
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
