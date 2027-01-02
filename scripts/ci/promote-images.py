#!/usr/bin/env python3
"""Opens a pull request that moves the pinned digests of own images to the ones published from main."""

import argparse
import hashlib
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
REGISTRY = "ghcr.io/whoisqen/ai-platform"
# Only deployed manifests: policy test fixtures and documents keep their own references.
SOURCES = ("apps/", "platform/", "serving/", "clusters/")
PINNED = re.compile(re.escape(REGISTRY) + r"/([a-z0-9]+(?:[._-][a-z0-9]+)*)@(sha256:[a-f0-9]{64})")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


class Failed(Exception):
    pass


def run(*command, cwd=ROOT):
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise Failed(f"{command[0]} is not installed") from None
    if done.returncode:
        raise Failed(f"{' '.join(command)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def pinned(tree):
    """{path: text} of the manifests that pin an own image."""
    found = {}
    for path in run("git", "ls-files", "-z", "--", *SOURCES, cwd=tree).split("\0"):
        if path.endswith((".yaml", ".yml")) and not (tree / path).is_symlink():
            text = (tree / path).read_text(encoding="utf-8")
            if PINNED.search(text):
                found[path] = text
    return found


def published(name):
    # image.yml moves the tag main only after the image is signed
    reference = f"{REGISTRY}/{name}:main"
    digest = run("crane", "digest", reference)
    if not DIGEST.fullmatch(digest):
        raise Failed(f"the registry returned no digest for {reference}")
    return digest


def promote(tree, dry_run):
    files = pinned(tree)
    if not files:
        print("promote-images: no pinned own images, nothing to do")
        return
    digests = {name: published(name) for name in sorted({n for text in files.values() for n, _ in PINNED.findall(text)})}
    changed = {}
    for path, text in files.items():
        new = PINNED.sub(lambda found: f"{REGISTRY}/{found[1]}@{digests[found[1]]}", text)
        if new != text:
            changed[path] = new
    if not changed:
        print("promote-images: the pinned digests are up to date")
        return
    lines = [f"{name} {digest}" for name, digest in digests.items()]
    print("\n".join(lines + sorted(changed)))
    if dry_run:
        return

    # the same set of digests always has the same branch, so a rerun does not propose it twice
    branch = "release/images-" + hashlib.sha256("\n".join(lines).encode()).hexdigest()[:12]
    if run("git", "ls-remote", "--heads", "origin", branch, cwd=tree):
        if run("gh", "pr", "list", "--head", branch, "--state", "all", "--json", "number", "--jq", ".[].number", cwd=tree):
            print(f"promote-images: already proposed in {branch}")
            return
    else:
        for path, text in changed.items():
            (tree / path).write_text(text, encoding="utf-8")
        run("git", "commit", "-q", "-m", "release: promote image digests", "--", *changed, cwd=tree)
        run("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=tree)
    body = "Digests published from main (`scripts/ci/promote-images.py`):\n\n" + "\n".join(f"- `{line}`" for line in lines)
    run("gh", "pr", "create", "--base", "main", "--head", branch, "--title", "release: promote image digests",
        "--body", body, cwd=tree)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the new digests and change nothing")
    args = parser.parse_args()
    try:
        run("git", "fetch", "-q", "origin", "main")
        # a temporary worktree: the checkout of the person who runs this is not touched
        with tempfile.TemporaryDirectory(prefix="promote-") as directory:
            tree = pathlib.Path(directory) / "tree"
            run("git", "worktree", "add", "-q", "--detach", str(tree), "origin/main")
            try:
                promote(tree, args.dry_run)
            finally:
                run("git", "worktree", "remove", "--force", str(tree))
    except Failed as error:
        print(f"promote-images: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
