"""balance：只读查询积分余量（单账号、多账号轮转、失败与认证错误）。"""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import signin


UID_A = "aaaa1111-1111-4111-8111-111111111111"
UID_B = "bbbb2222-2222-4222-8222-222222222222"


def credential(uid=UID_A, token="token-a", endpoint="https://example.com"):
    return {"auth": {"accessToken": token, "endpoint": endpoint, "domain": "www.workbuddy.ai"},
            "account": {"uid": uid, "enterpriseId": ""}}


def balance_body(total="471.61000031", plan="Free", paid=False):
    return {"code": 0, "msg": "OK",
            "data": {"TotalCredits": total, "SubscriptionPackageName": plan,
                     "IsPaidUser": paid}}


class BalanceTestCase(unittest.TestCase):
    def setUp(self):
        signin._start_budget()
        signin._sensitive_values.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client_file = self.root / "workbuddy-desktop-ai.info"
        self.accounts_root = self.root / "accounts"
        env = patch.dict(os.environ, {
            "WORKBUDDY_ACCOUNTS_DIR": str(self.accounts_root),
            "WORKBUDDY_AUTH_FILE": str(self.client_file),
            "WORKBUDDY_SIGNIN_LOG": str(self.root / "signin.log"),
            "WORKBUDDY_BUDGET_SECONDS": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.client_file.write_text(json.dumps(credential()), encoding="utf-8")

    def run_balance(self, account=None):
        emitted = []
        with patch.object(signin, "emit", side_effect=lambda out, step: emitted.append(out)):
            code = signin._run("balance", account)
        return code, emitted


class BalanceTests(BalanceTestCase):
    def test_balance_queries_resource_summary_and_parses_credits(self):
        with patch.object(signin, "post", return_value=(200, balance_body())) as post:
            code, emitted = self.run_balance()
        self.assertEqual(code, 0)
        call = post.call_args
        self.assertEqual(call.args[0], "https://example.com/billing/meter/get-user-resource-summary")
        self.assertEqual(call.args[2], {})
        self.assertTrue(call.kwargs.get("retry"))
        out = emitted[-1]
        self.assertEqual(out["result"], "BALANCE")
        self.assertEqual(out["remaining_credits"], 471.61)
        self.assertEqual(out["plan"], "Free")
        self.assertFalse(out["is_paid_user"])
        self.assertEqual(out["report"], "余额 471.61 积分（Free）")
        self.assertFalse(out["needs_attention"])

    def test_balance_accepts_integer_credits_and_missing_plan(self):
        body = {"code": 0, "data": {"TotalCredits": "7511"}}
        with patch.object(signin, "post", return_value=(200, body)):
            code, emitted = self.run_balance()
        self.assertEqual(code, 0)
        out = emitted[-1]
        self.assertEqual(out["remaining_credits"], 7511)
        self.assertIsNone(out["plan"])
        self.assertEqual(out["report"], "余额 7511 积分")

    def test_balance_auth_failure(self):
        for status, result in ((401, "AUTH_REJECTED"), (403, "FORBIDDEN")):
            with self.subTest(status=status), \
                    patch.object(signin, "post", return_value=(status, {})):
                code, emitted = self.run_balance()
            out = emitted[-1]
            self.assertEqual(code, 1)
            self.assertEqual(out["result"], result)
            self.assertEqual(out["step"], "balance")
            self.assertTrue(out["needs_attention"])

    def test_balance_business_failure_or_invalid_total(self):
        cases = [
            (200, {"code": 10001, "msg": "bad"}),
            (200, {"code": 0, "data": {"TotalCredits": "not-a-number"}}),
            (200, {"code": 0, "data": {"TotalCredits": "-1"}}),
            (500, {"code": 0, "data": {"TotalCredits": "1"}}),
            (signin.CODE_NO_NETWORK, {}),
        ]
        for status, body in cases:
            with self.subTest(status=status, body=body), \
                    patch.object(signin, "post", return_value=(status, body)):
                code, emitted = self.run_balance()
            out = emitted[-1]
            self.assertEqual(code, 1)
            self.assertEqual(out["result"], "ERROR")
            self.assertTrue(out["needs_attention"])
            self.assertNotIn("remaining_credits", out)

    def test_balance_rotates_bound_accounts(self):
        signin.bind_account("a")
        self.client_file.write_text(json.dumps(credential(uid=UID_B, token="token-b")), encoding="utf-8")
        signin.bind_account("b")

        def post(url, headers, payload=None, retry=False):
            token = headers["Authorization"].rsplit(" ", 1)[-1]
            total = "100" if token == "token-a" else "250.5"
            return 200, balance_body(total=total)

        with patch.object(signin, "post", side_effect=post):
            code, emitted = self.run_balance()
        self.assertEqual(code, 0)
        out = emitted[-1]
        self.assertEqual(out["result"], "ALL")
        rows = {row["account"]: row for row in out["accounts"]}
        self.assertEqual(rows["a"]["remaining_credits"], 100)
        self.assertEqual(rows["b"]["remaining_credits"], 250.5)
        self.assertEqual(rows["a"]["result"], "BALANCE")

    def test_balance_single_bound_account_uses_snapshot(self):
        signin.bind_account("a")
        with patch.object(signin, "post", return_value=(200, balance_body(total="12"))):
            code, emitted = self.run_balance(account="a")
        self.assertEqual(code, 0)
        self.assertEqual(emitted[-1]["result"], "BALANCE")
        self.assertEqual(emitted[-1]["remaining_credits"], 12)

    def test_balance_is_read_only_and_listed_in_help(self):
        self.assertIn("balance", signin.ROTATION_ACTIONS)
        self.assertNotIn("balance", signin.RUN_LOCK_ACTIONS)
        self.assertIn("balance", signin._help_output()["usage"][0])


class MacEditionDiscoveryTests(unittest.TestCase):
    def test_macos_finds_ai_and_cli_credentials(self):
        home = "/Users/someone"
        ai = os.path.join(home, "Library", "Application Support", signin.AI_AUTH_BASENAME)
        cli = os.path.join(home, "Library", "Application Support", signin.CLI_AUTH_BASENAME)
        with patch.dict(os.environ, {"WORKBUDDY_AUTH_FILE": "", "LOCALAPPDATA": ""}), \
                patch("os.path.expanduser", return_value=home):
            with patch("os.path.exists", side_effect=lambda path: path == ai):
                self.assertEqual(signin.find_auth_file()[0], ai)
            with patch("os.path.exists", side_effect=lambda path: path == cli):
                self.assertEqual(signin.find_auth_file()[0], cli)

    def test_macos_ai_runtime_uses_workbuddy_ai_bundle(self):
        runtime = "/Applications/WorkBuddy AI.app/Contents/MacOS/Electron"
        with patch.dict(os.environ, {"WORKBUDDY_EXE": ""}), \
                patch.object(sys, "platform", "darwin"), \
                patch("os.path.isfile", return_value=True), patch("os.access", return_value=True), \
                patch.object(signin, "_mac_runtime", return_value=runtime) as mac_runtime:
            self.assertEqual(signin.find_workbuddy_runtime(signin.EDITION_AI), runtime)
        self.assertTrue(mac_runtime.call_args_list[0].args[0].endswith("WorkBuddy AI.app"))
