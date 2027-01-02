#!/usr/bin/env python3
"""Prints a JSON list of images from images/ and apps/ changed since the base commit."""

import argparse
import json
import re
import subprocess
import sys

ROOTS = ("images", "apps")
# The name goes into package and artifact names, so the character set is restricted.
NAME = re.compile(r"[a-z0-9]+([._-][a-z0-9]+)*")


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout


def paths(*args):
    return [path for path in git(*args).split("\0") if path]


def all_images(head):
    found = {}
    for path in paths("ls-tree", "-r", "-z", "--name-only", head, "--", *ROOTS):
        parts = path.split("/")
        if len(parts) != 3 or parts[2] != "Dockerfile":
            continue
        name, context = parts[1], "/".join(parts[:2])
        if not NAME.fullmatch(name):
            raise ValueError(f"invalid image name: {context}")
        if name in found:
            raise ValueError(f"two directories named {name}: {found[name]} and {context}")
        found[name] = context
    return found


def known_commit(revision):
    if not revision.strip("0"):
        return False
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def changed(base, head, merge_base):
    images = all_images(head)
    # Without a reachable base (first push, force push, manual run) everything is built.
    if known_commit(base):
        if merge_base:
            base = git("merge-base", base, head).strip()
        diff = paths(
            "diff", "-z", "--name-only", "--no-renames", base, head, "--", *ROOTS
        )
        # <context>/chart holds the Helm chart with the promoted digest, never image sources
        touched = {
            "/".join(p.split("/")[:2])
            for p in diff
            if p.count("/") >= 2 and not (p.count("/") >= 3 and p.split("/")[2] == "chart")
        }
        images = {n: c for n, c in images.items() if c in touched}
    return [{"name": name, "context": images[name]} for name in sorted(images)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="", help="empty means all images")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--merge-base", action="store_true", help="for pull requests")
    args = parser.parse_args()
    try:
        images = changed(args.base, args.head, args.merge_base)
    except subprocess.CalledProcessError as error:
        print(f"git error: {error.stderr.strip()}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(images, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
