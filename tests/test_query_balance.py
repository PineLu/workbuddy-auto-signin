import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import query_balance as q
import signin


class QueryBalanceTests(unittest.TestCase):
    def test_parse_valid_balance_only(self):
        code, out = q.parse_summary(200, {"code": 0, "data": {
            "TotalCredits": "493.6800001", "SubscriptionPackageName": "Free",
            "IsPaidUser": False, "Packages": [{"PrivateField": "must-not-output"}],
        }})
        self.assertEqual(code, 0)
        self.assertEqual(out["remaining_credits"], 493.68)
        self.assertEqual(out["plan"], "Free")
        self.assertIs(out["is_paid_user"], False)
        self.assertNotIn("must-not-output", json.dumps(out))

    def test_zero_is_valid_unknown_is_not_zero(self):
        self.assertEqual(q.parse_summary(200, {"code": 0, "data": {"TotalCredits": 0}})[1]["remaining_credits"], 0)
        for raw in (None, True, "", "nan", "inf", -1, {}, "nonsense"):
            with self.subTest(raw=raw):
                code, out = q.parse_summary(200, {"code": 0, "data": {"TotalCredits": raw}})
                self.assertEqual(code, 1)
                self.assertNotIn("remaining_credits", out)

    def test_failures_do_not_emit_raw_body(self):
        for code, body in ((401, {"token": "private"}), (403, {}), (302, {}),
                           (200, {"code": 9, "data": {"TotalCredits": 10}}),
                           (200, {"data": {"TotalCredits": 10}}), (-1, None)):
            status, out = q.parse_summary(code, body)
            self.assertEqual(status, 1)
            self.assertNotIn("body", out)

    def test_unknown_paid_status(self):
        _, out = q.parse_summary(200, {"code": 0, "data": {"TotalCredits": 1, "IsPaidUser": "false"}})
        self.assertIsNone(out["is_paid_user"])

    def test_redirect_cannot_follow(self):
        self.assertIsNone(q.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com"))

    def test_untrusted_endpoint_never_calls_transport(self):
        with patch.object(q, "credential_for", return_value="fixture"), \
             patch.object(signin, "load_session_retry", return_value={
                 "auth": {"accessToken": "synthetic", "endpoint": "https://example.com"},
                 "account": {"uid": "fake"},
             }), patch.object(signin, "resolve_session") as resolve, \
             patch.object(q, "query_resource") as request:
            code, _ = q.run("ai")
        self.assertEqual(code, 1)
        resolve.assert_not_called()
        request.assert_not_called()

    def test_run_uses_single_query_without_signin_side_effects(self):
        session = {"auth": {"accessToken": "synthetic", "endpoint": signin.AI_ENDPOINT},
                   "account": {"uid": "fake"}}
        with patch.object(q, "credential_for", return_value="fixture"), \
             patch.object(signin, "load_session_retry", return_value=session), \
             patch.object(signin, "resolve_session", return_value=session), \
             patch.object(q, "query_resource", return_value=(200, {"code": 0, "data": {"TotalCredits": 200}})) as request, \
             patch.object(signin, "_record_account_run") as record, \
             patch.object(signin, "run_daily") as daily, patch.object(signin, "emit") as emit:
            code, out = q.run("ai")
        self.assertEqual(code, 0)
        self.assertEqual(out["remaining_credits"], 200)
        request.assert_called_once()
        record.assert_not_called()
        daily.assert_not_called()
        emit.assert_not_called()

    def test_auth_exception_no_sensitive_details(self):
        with patch.object(q, "credential_for", side_effect=RuntimeError("private token")):
            code, out = q.run("ai")
        self.assertEqual(code, 1)
        self.assertNotIn("private token", str(out))

    def test_discover_two_distinct_client_credentials(self):
        with tempfile.TemporaryDirectory() as root, patch.object(q.Path, "home", return_value=Path(root)):
            for edition, (_, basename, _) in q.EDITIONS.items():
                path = Path(root) / "Library" / "Application Support" / basename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                self.assertEqual(q.credential_for(edition), path)
            self.assertNotEqual(q.credential_for("cn"), q.credential_for("ai"))

    def test_known_but_wrong_edition_never_calls_transport(self):
        with patch.object(q, "credential_for", return_value="fixture"), \
             patch.object(signin, "load_session_retry", return_value={
                 "auth": {"accessToken": "synthetic", "endpoint": signin.AI_ENDPOINT},
                 "account": {"uid": "fake"},
             }), patch.object(signin, "resolve_session") as resolve, \
             patch.object(q, "query_resource") as request:
            code, _ = q.run("cn")
        self.assertEqual(code, 1)
        resolve.assert_not_called()
        request.assert_not_called()

    def test_default_queries_both_without_account_registry(self):
        with patch.object(q, "run", side_effect=[
            (0, {"result": "BALANCE", "remaining_credits": 23}),
            (0, {"result": "BALANCE", "remaining_credits": 12}),
        ]) as run, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(q.main([]), 0)
        self.assertEqual([c.args for c in run.call_args_list], [("cn",), ("ai",)])
        accounts = json.loads(stdout.getvalue())["accounts"]
        self.assertEqual(accounts["WorkBuddy"]["remaining_credits"], 23)
        self.assertEqual(accounts["WorkBuddy AI"]["remaining_credits"], 12)

    def test_short_secrets_do_not_corrupt_balance_json(self):
        for secret in ("1", "false"):
            with self.subTest(secret=secret), \
                    patch.dict(os.environ, {"WORKBUDDY_FEISHU_SECRET": secret}), \
                    patch.object(signin, "_sensitive_values", set()), \
                    patch.object(q, "run", return_value=(0, {
                        "result": "BALANCE", "remaining_credits": 100,
                        "is_paid_user": False, "plan": "plan-" + secret,
                    })), patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertEqual(q.main(["--edition", "ai"]), 0)
                account = json.loads(stdout.getvalue())["accounts"]["WorkBuddy AI"]
                self.assertEqual(account["remaining_credits"], 100)
                self.assertIs(account["is_paid_user"], False)
                self.assertEqual(account["plan"], "plan-[REDACTED]")

    def test_missing_one_still_queries_other(self):
        with patch.object(q, "run", side_effect=[
            (1, {"result": "ERROR", "report": "missing"}),
            (0, {"result": "BALANCE", "remaining_credits": 12}),
        ]) as run:
            code, out = q.run_all()
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "PARTIAL")
        self.assertEqual(out["accounts"]["WorkBuddy AI"]["remaining_credits"], 12)
        self.assertNotIn("remaining_credits", out["accounts"]["WorkBuddy"])
        self.assertEqual(run.call_count, 2)

    def test_mac_ai_runtime_fallback_uses_existing_helper_only(self):
        session = {"auth": {}, "account": {}}
        with patch.object(q.sys, "platform", "darwin"), \
             patch.dict(os.environ, {"WORKBUDDY_EXE": ""}), \
             patch.object(signin, "_mac_runtime", return_value="/Applications/WorkBuddy AI.app/Contents/MacOS/Electron"), \
             patch.object(q.os.path, "isfile", return_value=True), \
             patch.object(q.os, "access", return_value=True), \
             patch.object(signin, "resolve_session", side_effect=[signin.AuthError("RUNTIME_NOT_FOUND"), session]) as resolve:
            self.assertIs(q.resolve_for_edition("ai", session), session)
            self.assertEqual(resolve.call_count, 2)
            self.assertFalse(os.environ.get("WORKBUDDY_EXE"))

    def test_explicit_edition_only_queries_selected_one(self):
        with patch.object(q, "run", return_value=(0, {"result": "BALANCE", "remaining_credits": 12})) as run, \
             patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(q.main(["--edition", "ai"]), 0)
        run.assert_called_once_with("ai")
        self.assertEqual(set(json.loads(stdout.getvalue())["accounts"]), {"WorkBuddy AI"})


if __name__ == "__main__":
    unittest.main()
