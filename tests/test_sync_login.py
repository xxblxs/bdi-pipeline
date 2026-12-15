import contextlib
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

import sync_bdi as sync


def reply(code=200, status=200, **fields):
    response = Mock(status_code=status)
    response.json.return_value = {"code": code, **fields}
    return response


class SyncLoginTests(unittest.TestCase):
    username, password = "test-operator", " synthetic-password "
    first, second, old = "NAVGREEN_first-secret", "NAVGREEN_next-secret", "unused-static-secret"

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, NAVGREEN_USERNAME=self.username,
                                       NAVGREEN_PASSWORD=self.password))
        stack.enter_context(patch.multiple(sync, SYNC_URL=sync.DEFAULT_SYNC_URL, SYNC_TOKEN=self.old))
        self.post = stack.enter_context(patch.object(sync.requests, "post"))
        self.log = io.StringIO()
        stack.enter_context(contextlib.redirect_stdout(self.log))
        stack.enter_context(contextlib.redirect_stderr(self.log))

    def tearDown(self):
        for value in (self.username, self.password.strip(), self.first, self.second, self.old):
            self.assertNotIn(value, self.log.getvalue())

    def cli(self, *args, fail=False):
        files = []
        for date in ("2026-12-11", "2026-12-14"):
            path = Mock()
            path.open.return_value = io.StringIO(json.dumps({"date": date, "BDI": 3000}))
            files.append((date, path))
        with patch.object(sync, "list_json_files", return_value=files) as listing, \
                patch("sys.argv", ["sync_bdi.py", *args]):
            if fail:
                with self.assertRaises(SystemExit) as error:
                    sync.main()
                self.assertEqual(error.exception.code, 1)
            else:
                sync.main()
            if "--check-login" in args:
                listing.assert_not_called()

    def test_check_login_sends_only_credentials_to_official_login(self):
        self.post.return_value = reply(data={"token": self.first})
        self.cli("--check-login")
        self.post.assert_called_once()
        args, kwargs = self.post.call_args
        self.assertEqual(args[0], "https://miniapi.navgreen.cn/api/auth/login")
        self.assertEqual(kwargs["json"], {"username": self.username, "password": self.password})
        self.assertNotIn("token", kwargs["headers"])
        self.assertFalse(kwargs["allow_redirects"])
        self.assertGreater(kwargs["timeout"], 0)

    def test_missing_credentials_never_silently_use_static_token(self):
        for name, password, args in (("", self.password, []), (self.username, "", []),
                                     ("", "", ["--check-login"])):
            with patch.dict(os.environ, NAVGREEN_USERNAME=name, NAVGREEN_PASSWORD=password):
                self.cli(*args, fail=True)
        self.post.assert_not_called()

    @patch.object(sync.requests, "get")
    def test_verify_sync_replays_only_the_unchanged_latest_record(self, get):
        record = {"date": "2026-12-14", "BDI": 3239, "updated_at": "original", "C3": 33.818}
        get.return_value = reply(data=[record, {"date": "2026-12-11", "BDI": 3247}])
        self.post.side_effect = [reply(data={"token": self.first}), reply()]
        self.cli("--verify-sync", record["date"])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.post.call_args.args[0], sync.DEFAULT_SYNC_URL)
        self.assertEqual(self.post.call_args.kwargs["json"], record)
        self.assertEqual(self.post.call_args.kwargs["headers"]["token"], self.first)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertNotIn("headers", get.call_args.kwargs)

    @patch.object(sync.requests, "get")
    def test_verify_sync_stops_before_write_for_wrong_or_missing_data(self, get):
        self.post.return_value = reply(data={"token": self.first})
        self.cli("--verify-sync=", fail=True)
        self.post.assert_not_called()
        for response in (reply(status=302), reply(4002), reply(data=[]), requests.Timeout(),
                         reply(data=[{"date":"2026-12-11", "BDI":3247}]),
                         reply(data=[{"date":"2026-12-14", "BDI":None}])):
            self.post.reset_mock()
            get.side_effect = [response]
            self.cli("--verify-sync", "2026-12-14", fail=True)
            self.post.assert_called_once()
            self.assertEqual(self.post.call_args.args[0], sync.LOGIN_URL)

    def test_rejects_untrusted_destination_before_login(self):
        with patch.object(sync, "SYNC_URL", "https://miniapi.navgreen.cn.example.org/sync"):
            self.cli(fail=True)
        self.post.assert_not_called()

    def test_failed_login_does_not_leak_secrets_or_fall_back(self):
        malformed = Mock(status_code=200)
        malformed.json.side_effect = ValueError(self.password)
        for response in (malformed, requests.Timeout(self.username + self.password),
                         reply(status=302, data={"token": self.first}), reply(4002, msg=self.password),
                         reply(), reply(data={"token": "bad\nheader"}), reply(data={"token": 123})):
            with self.subTest(response=response):
                self.post.reset_mock()
                self.post.side_effect = [response]
                self.cli(fail=True)
                self.post.assert_called_once()

    def test_one_login_per_batch_and_one_renewal_replays_same_day(self):
        for expired in (reply(4007), reply(4002), reply(status=401)):
            with self.subTest(expired=expired):
                self.post.reset_mock()
                self.post.side_effect = [reply(data={"token": self.first}), expired,
                                         reply(data={"token": self.second}), reply(), reply()]
                self.cli("--all")
                sync_calls = [c.kwargs for c in self.post.call_args_list if c.args[0] == sync.SYNC_URL]
                self.assertEqual([c["headers"]["token"] for c in sync_calls],
                                 [self.first, self.second, self.second])
                self.assertEqual([c["json"]["date"] for c in sync_calls],
                                 ["2026-12-11", "2026-12-11", "2026-12-14"])
                self.assertTrue(all(c["allow_redirects"] is False for c in sync_calls))

    def test_second_expiry_stops_entire_batch(self):
        for attempts in ([reply(4007)], [reply(), reply(4007)]):
            self.post.reset_mock()
            responses = [reply(data={"token": self.first}), reply(4007),
                         reply(data={"token": self.second}), *attempts]
            self.post.side_effect = responses
            self.cli(fail=True)
            self.assertEqual(self.post.call_count, len(responses))

    def test_permission_denied_never_relogs_or_changes_identity(self):
        for denied in (reply(status=403), reply(4003), reply(4002, msg="权限不足 " + self.first)):
            self.post.reset_mock()
            self.post.side_effect = [reply(data={"token": self.first}), denied]
            self.cli(fail=True)
            self.assertEqual(self.post.call_count, 2)

    def test_untrusted_response_fields_and_transport_errors_are_not_logged(self):
        self.post.side_effect = [reply(data={"token": self.first}),
                                 reply(self.first, msg=self.password), requests.Timeout(self.first)]
        self.cli(fail=True)
        self.assertEqual(self.post.call_count, 3)
