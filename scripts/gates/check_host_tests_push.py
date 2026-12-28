"""Run CI's marked host tests once when a pushed range changes C or C++ source.

    printf '%s\n' "<git's ref updates>" | python scripts/gates/check_host_tests_push.py

Git supplies every ref update on stdin (pushed_ranges.py). A moved submodule
and a CMake file count as changed source: the tests build them. The tests are
the workflow steps marked PUSH_TEST_GATE: "true" in the repository this runs
in, run from its top in the order the workflows list them; none marked runs
nothing. They run without the variables git sets for the hook's repository
(GIT_DIR, GIT_INDEX_FILE...), so their own git calls, a submodule's included,
find their own repository.
"""
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))
from git_env import env_without_repository
from c_comments import SOURCE_EXTENSIONS, is_cmake
from pushed_ranges import UNREADABLE, git, pushed_changes
from tracked import repository
from workflow_marks import is_workflow, marked_commands

GITLINK = "160000"
# Build input that is not a CMake script.
PRESETS = "CMakePresets.json"
SKIP = "To skip: git push --no-verify"


def changes_source(root, updates):
    """True when a pushed range changes a source file or a submodule pin, None
    when one cannot be read."""
    changed = False
    for _, _, changes in pushed_changes(root, updates):
        if changes is None:
            return None
        changed = changed or any(GITLINK in modes or path.endswith(SOURCE_EXTENSIONS) or is_cmake(path)
                                 or pathlib.PurePosixPath(path).name == PRESETS for modes, path in changes)
    return changed


def test_commands(root):
    # Only a push that changes source needs YAML.
    import yaml

    paths = git(root, "ls-files", "--", ".github/workflows").stdout.splitlines()
    workflows = [yaml.safe_load((root / path).read_text(encoding="utf-8")) for path in paths if is_workflow(path)]
    return [command for command, _ in marked_commands(workflows, "PUSH_TEST_GATE", ("true",), required=False)]


def main():
    root = pathlib.Path(repository())
    changed = changes_source(root, sys.stdin.read().splitlines())
    if changed is None:
        print(f"{UNREADABLE} {SKIP}", file=sys.stderr)
        return 1
    if not changed:
        return 0
    try:
        commands = test_commands(root)
    except ValueError as error:
        print(f"{error}. {SKIP}", file=sys.stderr)
        return 1
    env = env_without_repository()
    for command in commands:
        sys.stdout.flush()
        if subprocess.run(command, cwd=root, env=env).returncode != 0:
            print(f"Host tests failed ({' '.join(command[1:])}); fix them before pushing. {SKIP}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
