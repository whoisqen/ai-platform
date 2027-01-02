#!/usr/bin/env python3
"""Picks the checks-test targets for a change, splits them into shards and verifies what each target reads."""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG = ROOT / "scripts" / "ci" / "test_targets.toml"
SHARDS = 4

# A change to any of these runs every target, so mappings need not list them.
ALWAYS = (
    ".github/workflows/",
    "Makefile",
    "mise.toml",
    "mise.lock",
    "scripts/checks/",
    "scripts/ci/test_select.py",
    "scripts/ci/test_targets.toml",
)

CALL = re.compile(r"^\s*\d+(?:<([^>]*)>)?\s+(\w+)\((.*)$")
DIRFD = re.compile(r"^(?:AT_FDCWD|\d+)<([^>]*)>(?:, )?")
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
# A path argument that does not start with a slash.
RELATIVE = re.compile(r'\(\s*"[^/]')
READS = {"open", "openat", "openat2", "stat", "lstat", "newfstatat", "statx", "access", "faccessat",
         "faccessat2", "readlink", "readlinkat", "execve"}


def load(path=CONFIG):
    with open(path, "rb") as handle:
        return tomllib.load(handle)


def make_database(root=ROOT):
    env = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")}
    result = subprocess.run(["make", "-pn", "checks-test"], cwd=root, env=env, capture_output=True, text=True, check=True)
    return {m.group(1): (m.group(2) or "").split() for m in re.finditer(r"(?m)^([\w-]+):(?: (.*))?$", result.stdout)}


def checks_test_targets(root=ROOT):
    database = make_database(root)
    targets = database["checks-test"]
    if not targets:
        raise SystemExit("make reports no prerequisites of checks-test")
    return targets


def guard(config, targets):
    assigned = config["targets"]
    errors = [f"{t}: in checks-test but not in test_targets.toml" for t in sorted(set(targets) - set(assigned))]
    errors += [f"{t}: in test_targets.toml but not in checks-test" for t in sorted(set(assigned) - set(targets))]
    errors += [f"{t}: shard must be 1..{SHARDS}" for t, entry in sorted(assigned.items())
               if entry.get("shard") not in range(1, SHARDS + 1)]
    return errors


def matrix(config, targets):
    entries = []
    for shard in range(1, SHARDS + 1):
        names = sorted(t for t in targets if config["targets"][t]["shard"] == shard)
        if names:
            entries.append({"shard": shard, "targets": " ".join(names)})
    return entries


def always(path):
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in ALWAYS)


def matches(pattern, path, status="M"):
    if pattern == "**":
        return True
    if pattern.endswith("/"):
        return path.startswith(pattern)
    if pattern == "*" or pattern.endswith("/*"):
        # A listed directory: a direct file, or anything added or removed below it.
        directory = pattern[:-1]
        return path.startswith(directory) and ("/" not in path[len(directory):] or status in ("A", "D"))
    return path == pattern


def select(config, changes):
    everything = sorted(config["targets"])
    chosen = set()
    for status, path in changes:
        if always(path):
            return everything
        hit = {t for t, entry in config["targets"].items() if any(matches(p, path, status) for p in entry["paths"])}
        # A target that reads the whole tree says nothing about whether the path is known.
        if not hit - {t for t, entry in config["targets"].items() if "**" in entry["paths"]} and not any(matches(p, path, status) for p in config["inert"]):
            print(f"no mapping for {path}, running every target", file=sys.stderr)
            return everything
        chosen |= hit
    return sorted(chosen)


def parse_trace(lines, root):
    """Files read or probed, and directories listed, relative to root."""
    root = str(root)
    files, listed = set(), set()

    def relative(path):
        path = os.path.normpath(path)
        if path == root:
            return "."
        return path[len(root) + 1:] if path.startswith(root + "/") else None

    for line in lines:
        call = CALL.match(line)
        if not call:
            continue
        process, name, rest = call.groups()
        # make only reads the Makefile, which is in ALWAYS, and probes for implicit rules.
        if process == "make":
            continue
        dirfd = DIRFD.match(rest)
        if name == "getdents64":
            found = dirfd and relative(dirfd.group(1))
            if found:
                listed.add(found)
            continue
        if name not in READS:
            continue
        base = dirfd.group(1) if dirfd else root
        quoted = QUOTED.search(rest)
        if not quoted or not quoted.group(1):
            continue
        if name.startswith("open") and re.search(r"O_WRONLY|O_TRUNC|O_DIRECTORY", rest[quoted.end():]):
            continue
        found = relative(os.path.join(base, quoted.group(1)))
        if found and found != ".":
            files.add(found)
    return files, listed


def covered_listing(pattern, directory):
    if directory == ".":
        return pattern == "*"
    return pattern == f"{directory}/*" or (pattern.endswith("/") and f"{directory}/".startswith(pattern))


def uncovered(config, target, files, listed):
    patterns = config["targets"][target]["paths"]
    if "**" in patterns:
        return []
    missing = {f for f in files if not always(f) and not any(matches(p, f) for p in patterns)}
    for directory in listed:
        if not always(f"{directory}/") and not any(covered_listing(p, directory) for p in patterns):
            missing.add("*" if directory == "." else f"{directory}/*")
    return sorted(missing)


def repository_reads(files, listed, root=ROOT):
    """Drops git internals, ignored paths, and bare directory lookups."""
    # Reading the index means the target depends on which files exist.
    if ".git/index" in files:
        listed = listed | {"."}
    files = {f for f in files if f.split("/")[0] != ".git" and "__pycache__" not in f and not (root / f).is_dir()}
    listed = {d for d in listed if d.split("/")[0] != ".git" and "__pycache__" not in d}
    names = sorted(files | {d for d in listed if d != "."})
    ignored = set()
    if names:
        result = subprocess.run(["git", "check-ignore", "-z", "--stdin"], cwd=root, input="\0".join(names) + "\0",
                                capture_output=True, text=True)
        if result.returncode not in (0, 1):
            raise SystemExit(f"git check-ignore failed: {result.stderr.strip()}")
        ignored = set(result.stdout.split("\0"))
    # Probes for paths that neither exist nor have a parent in the repository are search noise.
    files = {f for f in files - ignored if (root / f).parent.is_dir()}
    return files, listed - ignored


def test_environment():
    # Go stamps binaries with "git status", which would make every Go target read the whole tree.
    return dict(os.environ, GOFLAGS=f"{os.environ.get('GOFLAGS', '')} -buildvcs=false".strip())


def trace(command, root=ROOT):
    """Runs the command under strace and returns its exit code, read files and listed directories."""
    with tempfile.TemporaryDirectory() as directory:
        pipe = os.path.join(directory, "trace")
        os.mkfifo(pipe)
        # Both ends are held open so the reader sees no early end of file and strace never blocks on open.
        reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
        keeper = os.open(pipe, os.O_WRONLY)
        os.set_blocking(reader, True)
        needle, kept = str(root), []

        def collect():
            with open(reader, encoding="utf-8", errors="replace") as stream:
                kept.extend(line for line in stream
                            if needle in line or "getdents64" in line or RELATIVE.search(line))

        collector = threading.Thread(target=collect)
        collector.start()
        try:
            code = subprocess.run(
                ["strace", "-f", "--seccomp-bpf", "-qq", "-y", "-Y", "-e", "trace=%file,getdents64", "-e", "signal=none",
                 "-o", pipe, "--", *command], cwd=root, env=test_environment()).returncode
        finally:
            os.close(keeper)
            collector.join()
        return code, *parse_trace(kept, root)


def run(targets, config, root=ROOT):
    database = make_database(root)
    output = os.environ.get("TEST_TRACE_OUT")
    failed = []
    for target in targets:
        # A prerequisite that is a target of its own runs once, in its own turn.
        skip = [arg for dep in database.get(target, []) if dep in config["targets"] for arg in ("-o", dep)]
        print(f"::group::make {target}", flush=True)
        started = time.monotonic()
        code, files, listed = trace(["make", "--no-builtin-rules", *skip, target], root)
        files, listed = repository_reads(files, listed, root)
        print(f"::endgroup::\n{target}: exit {code}, {time.monotonic() - started:.1f}s", flush=True)
        if output:
            pathlib.Path(output, f"{target}.json").write_text(
                json.dumps({"code": code, "files": sorted(files), "listed": sorted(listed)}), encoding="utf-8")
        if code:
            failed.append(f"{target}: make exited with {code}")
        elif not files and not listed:
            failed.append(f"{target}: the trace is empty, reads were not verified")
        missing = uncovered(config, target, files, listed)
        if missing:
            failed.append(f"{target}: reads paths its mapping does not cover: {', '.join(missing)}")
    for message in failed:
        print(f"::error::{message}", flush=True)
    return 1 if failed else 0


def changed_paths(root=ROOT):
    # The checked out pull request commit is a merge, so its first parent is the base branch.
    result = subprocess.run(["git", "diff", "--name-status", "--no-renames", "-z", "HEAD^1", "HEAD"], cwd=root,
                            capture_output=True, text=True, check=True)
    fields = result.stdout.split("\0")[:-1]
    return list(zip(fields[::2], fields[1::2]))


def main(argv):
    config = load()
    targets = checks_test_targets()
    errors = guard(config, targets)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    command = argv[0] if argv else ""
    if command == "matrix":
        chosen = sorted(targets)
        if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
            try:
                chosen = select(config, changed_paths())
            except (subprocess.CalledProcessError, OSError, ValueError) as error:
                print(f"cannot list changed paths ({error}), running every target", file=sys.stderr)
        print(f"selected {len(chosen)} of {len(targets)}: {' '.join(chosen)}", file=sys.stderr)
        print(f"matrix={json.dumps(matrix(config, chosen))}")
        return 0
    if command == "run" and argv[1:]:
        unknown = sorted(set(argv[1:]) - set(targets))
        if unknown:
            print(f"not a checks-test target: {' '.join(unknown)}", file=sys.stderr)
            return 1
        return run(argv[1:], config)
    print("usage: test_select.py matrix | run TARGET...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
