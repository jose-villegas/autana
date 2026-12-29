#!/usr/bin/env python3
"""Open, update or close a doc refresh pull request through GitHub.

The doc-image workflows call this instead of the GitHub CLI, so no runner needs it. Reads GH_TOKEN,
GITHUB_REPOSITORY and REFRESH_BRANCH from the environment.
"""
from http.client import HTTPException
import os
import sys
import time
from urllib.error import HTTPError

from github_api import call

ENABLE = """mutation($id: ID!, $sha: GitObjectID!) {
  enablePullRequestAutoMerge(input: {pullRequestId: $id, expectedHeadOid: $sha, mergeMethod: MERGE}) {
    clientMutationId
  }
}"""
DISABLE = """mutation($id: ID!) {
  disablePullRequestAutoMerge(input: {pullRequestId: $id}) { clientMutationId }
}"""

# Right after a push GitHub may still answer with the pull request's old head, and refuses auto-merge for it.
STALE_HEAD = "expected head oid does not match"
HEAD_TRIES = 6
HEAD_WAIT_S = 5


def open_pull(branch, request=call):
    owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    found = request("GET", f"/pulls?state=open&head={owner}:{branch}")
    return found[0] if found else None


def set_auto_merge(pull, enable, request, tries=HEAD_TRIES):
    number = pull["number"]
    if bool(pull.get("auto_merge")) == enable:
        print(f"PR #{number} auto-merge already {'on' if enable else 'off'}")
        return True

    variables = {"id": pull["node_id"]}
    if enable:
        variables["sha"] = pull["head"]["sha"]
    try:
        result = request("POST", "/graphql", {"query": ENABLE if enable else DISABLE, "variables": variables})
        errors = result.get("errors")
        if not errors:
            print(f"PR #{number} auto-merge {'enabled' if enable else 'disabled'}")
            return True
        reason = " / ".join(error["message"] for error in errors)
        if enable and STALE_HEAD in reason.lower() and tries > 1:
            time.sleep(HEAD_WAIT_S)
            return set_auto_merge(request("GET", f"/pulls/{number}"), True, request, tries - 1)
        if enable and len(errors) == 1 and "in clean status" in reason.lower():
            merged = request("PUT", f"/pulls/{number}/merge", {"sha": variables["sha"], "merge_method": "merge"})
            if merged["merged"]:
                print(f"Merged clean PR #{number}")
                return True
            reason = merged["message"]
    except HTTPError as error:
        reason = f"{error} {error.read().decode(errors='replace')}"
    except (OSError, HTTPException, ValueError) as error:
        reason = str(error)
    print(f"::warning::PR #{number} auto-merge request failed: {reason}")
    return False


def disable_auto_merge(branch, request=call):
    pull = open_pull(branch, request)
    return pull is None or set_auto_merge(pull, False, request)


def sync(branch, title, body, request=call, labels=(), *, auto_merge=False):
    pull = open_pull(branch, request)
    if pull is None:
        pull = request("POST", "/pulls", {"title": title, "head": branch, "base": "main", "body": body})
        number = pull["number"]
    else:
        number = pull["number"]
        pull = request("PATCH", f"/pulls/{number}", {"body": body})
    if labels:
        request("POST", f"/issues/{number}/labels", {"labels": list(labels)})
    if auto_merge:
        set_auto_merge(pull, True, request)


def close(branch, comment, request=call):
    pull = open_pull(branch, request)
    if pull is not None:
        number = pull["number"]
        request("POST", f"/issues/{number}/comments", {"body": comment})
        request("PATCH", f"/pulls/{number}", {"state": "closed"})
        request("DELETE", f"/git/refs/heads/{branch}")


def main(argv):
    branch = os.environ["REFRESH_BRANCH"]
    if argv[1:] == ["disable-auto-merge"]:
        return 0 if disable_auto_merge(branch) else 1
    auto_merge = argv[2:3] == ["--auto-merge"]
    args = argv[3:] if auto_merge else argv[2:]
    if len(args) >= 2 and argv[1] == "sync":
        with open(args[1]) as body:
            sync(branch, args[0], body.read(), labels=args[2:], auto_merge=auto_merge)
        return 0
    if len(argv) == 3 and argv[1] == "close":
        close(branch, argv[2])
        return 0
    print("usage: refresh_pr.py sync [--auto-merge] TITLE BODY_FILE [LABEL ...] | "
          "disable-auto-merge | close COMMENT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
