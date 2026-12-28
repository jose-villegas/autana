"""Check launcher/bakes.lock when a pushed range changes the tools or a scene.

    printf '%s\n' "<git's ref updates>" | python scripts/gates/check_bakes_push.py

A change to launcher/tools/ or a *.scene.toml can give a bake a new key, which
CI refuses until the lock has a row for it. Each pushed commit that makes one
is unpacked into a temporary folder and its own `bake.py check` runs there, so
the checkout and its uncommitted files have no say. It bakes nothing. A commit
without bake.py, as in a repository holding this one as a submodule, has no
lock to check. See pushed_ranges.py for the updates.

A stale lock refuses the push. A bake meant to change is made from the pushed
branch, so ACKNOWLEDGE, set to the commit's full SHA, lets that one commit's
stale lock through. Naming anything else refuses the push, and a check that
did not finish is never let through.
"""
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))
from git_env import env_without_repository
from pushed_ranges import UNREADABLE, git, pushed_changes
from tracked import repository, revision_contents

TOOLS = "launcher/tools/"
SCENE_SUFFIX = ".scene.toml"
BAKE = TOOLS + "bake/bake.py"
ACKNOWLEDGE = "AUTANA_BAKE_REKEY"
# What bake.py says of a lock its check finds stale, and of no other failure.
OUT_OF_DATE = "is out of date:"
CURRENT, STALE, BROKEN = "current", "stale", "broken"


def commits_to_check(root, updates):
    """{sha: [refs]} of the pushed commits whose range touches a bake's tools
    or scene, or None when a range cannot be read."""
    commits = {}
    for ref, local, changes in pushed_changes(root, updates):
        if changes is None:
            return None
        if any(path.startswith(TOOLS) or path.endswith(SCENE_SUFFIX) for _, path in changes):
            commits.setdefault(local, []).append(ref.removeprefix("refs/heads/"))
    return commits


def unpack(root, commit, folder):
    """Writes `commit`'s files as git stores them, an LFS file as its pointer,
    under an index of their own, which bake.py lists. False when the commit has
    no bake.py."""
    listing = git(root, "ls-tree", "-r", "-z", commit)
    listing.check_returncode()
    index, names = [], []
    for entry in listing.stdout.strip("\0").split("\0"):
        metadata, path = entry.split("\t", 1)
        mode, kind, sha = metadata.split()
        index.append(f"{mode} {sha} 0\t{path}\0")
        if kind == "blob":
            names.append(path)
    if BAKE not in names:
        return False
    for name, content in revision_contents(root, commit, names):
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    for command, entries in ((("init", "-q"), None), (("update-index", "-z", "--index-info"), "".join(index))):
        subprocess.run(["git", *command], cwd=folder, env=env_without_repository(), check=True,
                       input=entries and entries.encode("utf-8", "surrogateescape"))
    return True


def check_lock(root, commit):
    """CURRENT, STALE or BROKEN, after printing what `commit`'s bake.py says."""
    with tempfile.TemporaryDirectory(prefix="autana-pushed-") as temporary:
        folder = pathlib.Path(temporary)
        if not unpack(root, commit, folder):
            return CURRENT
        sys.stdout.flush()
        result = subprocess.run([sys.executable, BAKE, "check"], cwd=folder, env=env_without_repository(),
                                stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    sys.stderr.write(result.stderr)
    if result.returncode == 0:
        return CURRENT
    return STALE if OUT_OF_DATE in result.stderr else BROKEN


def main():
    root = pathlib.Path(repository())
    commits = commits_to_check(root, sys.stdin.read().splitlines())
    if commits is None:
        print(f"{UNREADABLE} Fetch the remote's branches, then push again.", file=sys.stderr)
        return 1
    acknowledged = os.environ.get(ACKNOWLEDGE)
    if acknowledged and acknowledged not in commits:
        print(f"{ACKNOWLEDGE}={acknowledged} is not the full SHA of a commit this push has checked for bakes. "
              "Correct or unset it.", file=sys.stderr)
        return 1
    status = 0
    for commit, refs in commits.items():
        state, where = check_lock(root, commit), f"{', '.join(refs)} at {commit}"
        if state == STALE and commit == acknowledged:
            print(f"Stale bake lock acknowledged for {where}. CI's lock check fails until the lock has these bakes.",
                  file=sys.stderr)
        elif state == STALE:
            status = 1
            print(f"Stale bake lock for {where}.\n"
                  "If no bake was meant to change, undo the edit that gave it a new key. If these were, acknowledge\n"
                  "this commit for one push, with the arguments that push needs; every other check still runs:\n"
                  f"  {ACKNOWLEDGE}={commit} git push", file=sys.stderr)
        elif state == BROKEN:
            status = 1
            print(f"bake.py check did not finish for {where}; its error is above.", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
