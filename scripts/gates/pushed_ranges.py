"""What a push changes, from the ref updates git gives a pre-push hook.

Git supplies one line per ref: <local ref> <local sha> <remote ref> <remote
sha>. A deleted ref changes nothing. A new branch counts from where it leaves
the remote's default branch (origin/HEAD); one sharing no history with it
counts every file it holds.
"""
import subprocess

ZERO = "0" * 40
UNREADABLE = "Cannot inspect pushed range."


def git(root, *args, stdin=None):
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True,
                          encoding="utf-8", errors="surrogateescape")


def pushed_changes(root, updates):
    """(local ref, local sha, [(modes, path), ...]) for each ref not deleted;
    the changes are None when the range cannot be read. `modes` are the
    file's before and after the push."""
    empty = git(root, "hash-object", "-t", "tree", "--stdin", stdin="").stdout.strip()
    for line in updates:
        fields = line.split()
        if len(fields) < 4 or fields[1] == ZERO:
            continue
        ref, local, _, remote = fields[:4]
        if remote == ZERO:
            base = git(root, "merge-base", "origin/HEAD", local)
            remote = base.stdout.strip() if base.returncode == 0 else empty
        # :<old mode> <new mode> <old sha> <new sha> <status>, NUL, the path, NUL:
        # without -z git quotes a path outside ASCII, which then matches nothing.
        diff = git(root, "diff", "--raw", "-z", "--no-renames", remote, local)
        if diff.returncode != 0:
            yield ref, local, None
            continue
        fields = diff.stdout.split("\0")
        yield ref, local, [(metadata.lstrip(":").split()[:2], path) for metadata, path in zip(fields[::2], fields[1::2])]
