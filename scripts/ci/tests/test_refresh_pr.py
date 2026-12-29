"""refresh_pr opens, updates, labels and closes the refresh pull request."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github_api
import refresh_pr


class Recorder:
    def __init__(self, open_pulls):
        self.open_pulls = open_pulls
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        return self.open_pulls if method == "GET" else {"number": 9}


class RefreshPrTests(unittest.TestCase):
    def setUp(self):
        os.environ["GITHUB_REPOSITORY"] = "owner/repo"

    def test_sync_opens_a_pull_request_when_none_is_open(self):
        request = Recorder([])
        refresh_pr.sync("refresh", "title", "text", request)
        self.assertEqual(request.calls[0], ("GET", "/pulls?state=open&head=owner:refresh", None))
        self.assertEqual(request.calls[1][:2], ("POST", "/pulls"))
        self.assertEqual(request.calls[1][2]["head"], "refresh")
        self.assertEqual(request.calls[1][2]["body"], "text")
        self.assertEqual(request.calls[1][2]["title"], "title")

    def test_sync_updates_the_body_of_the_open_pull_request(self):
        request = Recorder([{"number": 7}])
        refresh_pr.sync("refresh", "title", "text", request)
        self.assertEqual(request.calls[1], ("PATCH", "/pulls/7", {"body": "text"}))
        self.assertEqual(len(request.calls), 2)

    def test_sync_labels_the_pull_request_it_opened_or_updated(self):
        for open_pulls, number in (([], 9), ([{"number": 7}], 7)):
            request = Recorder(open_pulls)
            refresh_pr.sync("refresh", "title", "text", request, labels=["needs-board-perf"])
            self.assertEqual(request.calls[-1], ("POST", f"/issues/{number}/labels", {"labels": ["needs-board-perf"]}))

    def test_auto_merge_on_create_and_update(self):
        for found in ([], [{"number": 7}]):
            pull = {"number": 7, "node_id": "PR_node", "auto_merge": None, "head": {"sha": "checked"}}
            request = mock.Mock(side_effect=[found, pull, {"data": {}}])
            refresh_pr.sync("refresh", "title", "text", request, auto_merge=True)
            method, path, body = request.call_args.args
            self.assertEqual((method, path), ("POST", "/graphql"))
            self.assertIn("enablePullRequestAutoMerge", body["query"])
            self.assertIn("mergeMethod: MERGE", body["query"])
            self.assertEqual(body["variables"]["id"], pull["node_id"])

    def test_already_enabled_needs_no_mutation(self):
        pull = {"number": 7, "auto_merge": {"merge_method": "merge"}}
        request = mock.Mock(side_effect=[[pull], pull])
        refresh_pr.sync("refresh", "title", "text", request, auto_merge=True)
        self.assertEqual(request.call_count, 2)

    def test_failed_render_disables_only_pending_auto_merge(self):
        pull = {"number": 7, "node_id": "PR_node", "auto_merge": {"merge_method": "merge"}}
        for found in ([], [dict(pull, auto_merge=None)], [pull]):
            request = mock.Mock(side_effect=[found, {"data": {}}])
            refresh_pr.disable_auto_merge("refresh", request)
            if found == [pull]:
                method, path, body = request.call_args.args
                self.assertEqual((method, path), ("POST", "/graphql"))
                self.assertIn("disablePullRequestAutoMerge", body["query"])
                self.assertEqual(body["variables"]["id"], pull["node_id"])
            else:
                self.assertEqual(request.call_count, 1)

    def test_clean_pull_merges_only_the_checked_head(self):
        pull = {"number": 7, "node_id": "PR_node", "head": {"sha": "checked"}}
        clean = {"errors": [{"message": "Pull request is in clean status"}]}
        request = mock.Mock(side_effect=[[], pull, clean, {"merged": True}])
        refresh_pr.sync("refresh", "title", "text", request, auto_merge=True)
        request.assert_called_with("PUT", "/pulls/7/merge", {"sha": "checked", "merge_method": "merge"})

    def test_merge_refusal_reports_reason_and_leaves_pull_open(self):
        pull = {"number": 7, "node_id": "PR_node", "head": {"sha": "checked"}}
        clean = {"errors": [{"message": "Pull request is in clean status"}]}
        for replies, reason in (([{"errors": [{"message": "Access denied"}]}], "Access denied"),
                                ([clean, {"merged": False, "message": "Blocked"}], "Blocked"),
                                ([clean, urllib.error.HTTPError("", 409, "Conflict", {}, None)], "Conflict")):
            request = mock.Mock(side_effect=[[], pull, *replies])
            with mock.patch("sys.stdout", new_callable=io.StringIO) as log:
                refresh_pr.sync("refresh", "title", "text", request, auto_merge=True)
            self.assertIn(reason, log.getvalue())
            self.assertEqual(request.call_count, 2 + len(replies))

    def test_a_head_github_still_reports_from_before_the_push_is_read_again(self):
        old, new = ({"number": 7, "node_id": "PR_node", "head": {"sha": sha}} for sha in ("before", "pushed"))
        refused = {"errors": [{"message": "expected head oid does not match the current head oid"}]}
        request = mock.Mock(side_effect=[[old], old, refused, new, {"data": {}}])
        with mock.patch("time.sleep"):
            refresh_pr.sync("refresh", "title", "text", request, auto_merge=True)
        self.assertEqual(request.call_args.args[2]["variables"]["sha"], "pushed")

    def test_a_head_that_never_matches_is_given_up_with_the_reason(self):
        pull = {"number": 7, "node_id": "PR_node", "head": {"sha": "before"}}
        refused = {"errors": [{"message": "expected head oid does not match the current head oid"}]}
        request = mock.Mock(side_effect=lambda method, path, body=None: refused if path == "/graphql" else pull)
        with mock.patch("time.sleep") as sleep, mock.patch("sys.stdout", new_callable=io.StringIO) as log:
            self.assertFalse(refresh_pr.set_auto_merge(pull, True, request))
        self.assertEqual(sleep.call_count, refresh_pr.HEAD_TRIES - 1)
        self.assertEqual(log.getvalue().count("expected head oid"), 1)

    def test_auto_merge_cli_uses_global_graphql_endpoint(self):
        with mock.patch.dict(os.environ, GH_TOKEN="token", REFRESH_BRANCH="refresh"), \
                tempfile.TemporaryDirectory() as directory:
            body = Path(directory) / "body.txt"
            body.write_text("body")
            replies = [[], {"number": 9, "node_id": "PR_node", "head": {"sha": "checked"}}, {"data": {}}]
            with mock.patch.object(github_api.urllib.request, "urlopen",
                                   side_effect=[io.BytesIO(json.dumps(r).encode()) for r in replies]) as http:
                self.assertEqual(refresh_pr.main(["refresh_pr.py", "sync", "--auto-merge", "title", str(body)]), 0)
            self.assertEqual(http.call_args.args[0].full_url, "https://api.github.com/graphql")

    def test_close_comments_closes_and_deletes_the_branch(self):
        request = Recorder([{"number": 7}])
        refresh_pr.close("refresh", "clean", request)
        self.assertEqual([call[:2] for call in request.calls[1:]],
                         [("POST", "/issues/7/comments"), ("PATCH", "/pulls/7"),
                          ("DELETE", "/git/refs/heads/refresh")])

    def test_close_without_an_open_pull_request_does_nothing(self):
        request = Recorder([])
        refresh_pr.close("refresh", "clean", request)
        self.assertEqual(len(request.calls), 1)

    def test_main_close_and_sync_reach_http_layer(self):
        for action in ('close', 'sync'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.dict(os.environ, GH_TOKEN='token', GITHUB_REPOSITORY='owner/repo',
                                    REFRESH_BRANCH='refresh'):
                body = Path(directory) / 'body.txt'
                body.write_text('body')
                responses = ([[], {'number': 9}] if action == 'sync' else [[{'number': 7}], {}, {}, {}])
                with mock.patch.object(github_api.urllib.request, 'urlopen',
                        side_effect=[io.BytesIO(json.dumps(value).encode()) for value in responses]) as http:
                    argv = ['refresh_pr.py', 'sync', 'title', str(body)] if action == 'sync' else [
                        'refresh_pr.py', 'close', 'clean']
                    self.assertEqual(refresh_pr.main(argv), 0)
                self.assertEqual([item.args[0].get_method() for item in http.call_args_list],
                                 ['GET', 'POST'] if action == 'sync' else ['GET', 'POST', 'PATCH', 'DELETE'])
                self.assertTrue(all(item.args[0].full_url.startswith(
                    'https://api.github.com/repos/owner/repo/') for item in http.call_args_list))

if __name__ == "__main__":
    unittest.main()
