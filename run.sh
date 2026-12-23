#!/bin/bash
# WorkBuddy 签到 + 飞书推送包装脚本（供 launchd 调用）
# 成功/失败都推飞书，签到原文同时追加进 signin.log 留痕
cd "$(dirname "$0")" || exit 2
export PYTHONIOENCODING=utf-8
# 由本包装脚本统一发一条飞书通知；临时禁止签到子进程自己的推送。
OUTPUT=$(WORKBUDDY_FEISHU_WEBHOOK= WORKBUDDY_SERVERCHAN_SENDKEY= /usr/bin/python3 signin.py auto 2>&1)
EXIT_CODE=$?

# 余额查询独立执行：即使签到或某一版查询失败，也保留另一版的结果。
BALANCE_OUTPUT=$(/usr/bin/python3 query_balance.py 2>&1)
BALANCE_SUMMARY=$(/usr/bin/python3 - "$BALANCE_OUTPUT" <<'PYTHON'
import json
import math
import sys

try:
    data = json.loads(sys.argv[1])
    accounts = data.get("accounts", {}) if isinstance(data, dict) else {}
except (ValueError, TypeError):
    accounts = {}

for key, label in (("WorkBuddy", "国内版 WorkBuddy"), ("WorkBuddy AI", "国际版 WorkBuddy AI")):
    result = accounts.get(key, {}) if isinstance(accounts, dict) else {}
    balance = result.get("remaining_credits") if isinstance(result, dict) and result.get("result") == "BALANCE" else None
    if type(balance) in (int, float) and math.isfinite(balance) and balance >= 0:
        print("%s：%s 积分" % (label, balance))
    else:
        print("%s：余额查询失败（请检查登录态或网络）" % label)
PYTHON
)
if [ -z "$BALANCE_SUMMARY" ]; then
    BALANCE_SUMMARY="国内版 / 国际版：余额查询失败"
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] $OUTPUT" >> signin.log
printf '[%s] [balance] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$BALANCE_SUMMARY" >> signin.log

if [ $EXIT_CODE -eq 0 ] && [[ "$OUTPUT" != *"401"* ]] && [[ "$OUTPUT" != *"Expired"* ]]; then
    /usr/bin/python3 feishu_notify.py success "$OUTPUT" "$BALANCE_SUMMARY"
else
    /usr/bin/python3 feishu_notify.py error "$OUTPUT" "$BALANCE_SUMMARY"
fi
