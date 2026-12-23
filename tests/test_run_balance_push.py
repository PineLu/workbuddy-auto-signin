"""签到包装脚本与旧飞书富卡片的离线回归，不发实际通知。"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
SIGNIN = {"result": "ALREADY", "report": "今日已签过", "today_credit": 100, "remaining_credits": 10.5}


class RunBalancePushTests(unittest.TestCase):
    def execute_run(self, signin_code=0, balance=None, balance_code=0, invalid_balance=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copyfile(ROOT / "run.sh", root / "run.sh")
            (root / "signin.py").write_text(
                "import json, os, sys\n"
                "assert os.environ.get('WORKBUDDY_FEISHU_WEBHOOK') == ''\n"
                "assert os.environ.get('WORKBUDDY_SERVERCHAN_SENDKEY') == ''\n"
                f"print(json.dumps({SIGNIN!r}, ensure_ascii=False))\n"
                f"sys.exit({signin_code})\n", encoding="utf-8")
            payload = balance if balance is not None else {
                "result": "BALANCE", "accounts": {
                    "WorkBuddy": {"result": "BALANCE", "remaining_credits": 7510.75},
                    "WorkBuddy AI": {"result": "BALANCE", "remaining_credits": 460.69},
                },
            }
            output = "unexpected secret-shaped debug" if invalid_balance else json.dumps(payload)
            (root / "query_balance.py").write_text(
                f"import sys\nprint({output!r})\nsys.exit({balance_code})\n", encoding="utf-8")
            (root / "feishu_notify.py").write_text(
                "import json, sys\n"
                "with open('pushes.jsonl','a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')\n",
                encoding="utf-8")
            result = subprocess.run(["/bin/bash", str(root / "run.sh")], text=True,
                                    cwd=root, capture_output=True, timeout=10,
                                    env=dict(os.environ, WORKBUDDY_FEISHU_WEBHOOK="mock",
                                             WORKBUDDY_SERVERCHAN_SENDKEY="mock"))
            self.assertEqual(result.returncode, 0)
            pushes = (root / "pushes.jsonl").read_text().splitlines()
            self.assertEqual(len(pushes), 1)
            status, raw, summary = json.loads(pushes[0])
            self.assertEqual(json.loads(raw), SIGNIN)
            self.assertIn(summary, (root / "signin.log").read_text())
            return status, summary

    def test_success_one_combined_notification(self):
        status, summary = self.execute_run()
        self.assertEqual(status, "success")
        self.assertIn("国内版 WorkBuddy：7510.75 积分", summary)
        self.assertIn("国际版 WorkBuddy AI：460.69 积分", summary)

    def test_partial_balance_does_not_change_signin(self):
        status, summary = self.execute_run(balance_code=1, balance={
            "result": "PARTIAL", "accounts": {
                "WorkBuddy": {"result": "BALANCE", "remaining_credits": 0},
                "WorkBuddy AI": {"result": "ERROR"},
            },
        })
        self.assertEqual(status, "success")
        self.assertIn("国内版 WorkBuddy：0 积分", summary)
        self.assertIn("国际版 WorkBuddy AI：余额查询失败", summary)

    def test_signin_failure_still_includes_balances(self):
        status, summary = self.execute_run(signin_code=1)
        self.assertEqual(status, "error")
        self.assertIn("7510.75", summary)

    def test_malformed_balance_response_is_not_forwarded(self):
        status, summary = self.execute_run(balance_code=1, invalid_balance=True)
        self.assertEqual(status, "success")
        self.assertNotIn("unexpected", summary)
        self.assertEqual(summary.count("余额查询失败"), 2)


class CardFormatTests(unittest.TestCase):
    def test_summary_before_original_json_preserves_existing_callers(self):
        fake_requests = Mock()
        response = fake_requests.post.return_value
        response.status_code = 200
        response.json.return_value = {"code": 0}
        response.text = '{"code": 0}'
        spec = importlib.util.spec_from_file_location("legacy_card", ROOT / "feishu_notify.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"requests": fake_requests}):
            spec.loader.exec_module(module)
        with patch.object(module, "notify_log"), patch.object(module.signin, "_load_dotenv"), \
             patch.dict(os.environ, {"WORKBUDDY_FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/mock",
                                     "WORKBUDDY_FEISHU_SECRET": "synthetic-only"}):
            self.assertTrue(module.send_feishu("签到", json.dumps(SIGNIN), balance_summary="余额：12 积分"))
            markdown = fake_requests.post.call_args.kwargs["json"]["card"]["elements"][0]["content"]
            self.assertLess(markdown.index("余额：12 积分"), markdown.index("```json"))
            self.assertEqual(json.loads(markdown.split("```json\n")[1].split("\n```")[0]), SIGNIN)
            self.assertTrue(module.send_feishu("其他", json.dumps(SIGNIN), service="豆包"))
            old_markdown = fake_requests.post.call_args.kwargs["json"]["card"]["elements"][0]["content"]
            self.assertNotIn("余额：12 积分", old_markdown)
            self.assertIn("豆包", old_markdown)
            self.assertFalse(fake_requests.post.call_args.kwargs["allow_redirects"])
            calls = fake_requests.post.call_count
            with patch.dict(os.environ, {"WORKBUDDY_FEISHU_WEBHOOK": "https://example.com/other"}):
                self.assertFalse(module.send_feishu("不合法", json.dumps(SIGNIN)))
            self.assertEqual(fake_requests.post.call_count, calls)


if __name__ == "__main__":
    unittest.main()
