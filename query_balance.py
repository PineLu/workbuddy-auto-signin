#!/usr/bin/env python3
"""独立只读查询 WorkBuddy 积分；不执行签到、领奖、通知或账号轮转写入。"""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

import signin


RESOURCE_PATH = "/billing/meter/get-user-resource-summary"
EDITIONS = {
    "cn": ("WorkBuddy", signin.AUTH_BASENAME, signin.DEFAULT_ENDPOINT),
    "ai": ("WorkBuddy AI", signin.AI_AUTH_BASENAME, signin.AI_ENDPOINT),
}
ALLOWED_ENDPOINTS = frozenset(edition[2] for edition in EDITIONS.values())
MAX_RESPONSE_BYTES = 512 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """认证请求不能重定向到其他地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def query_resource(endpoint, headers):
    """仅发起一次指定的资源汇总查询，不接受重定向。"""
    if endpoint not in ALLOWED_ENDPOINTS:
        raise ValueError("unsupported endpoint")
    request = urllib.request.Request(
        endpoint + RESOURCE_PATH, data=b"{}", headers=headers, method="POST"
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return resp.status, None
            try:
                return resp.status, json.loads(raw)
            except (ValueError, UnicodeError):
                return resp.status, None
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, None
    except (OSError, urllib.error.URLError):
        return -1, None


def credential_for(edition):
    """按客户端类型查找其当前登录文件，不读取账号绑定清单。"""
    _, basename, _ = EDITIONS[edition]
    home = Path.home()
    candidates = (
        home / ".workbuddy" / "auth" / Path(basename).name,
        home / "Library" / "Application Support" / basename,
    )
    return next((path for path in candidates if path.is_file()), None)


def error(report, http=None):
    out = {"result": "ERROR", "report": report}
    if http is not None:
        out["http"] = http
    return 1, out


def parse_summary(code, body):
    if code in (401, 403):
        return error("服务端拒绝认证或权限，请检查登录状态", code)
    if not isinstance(body, dict) or not 200 <= code < 300:
        return error("积分查询失败", code)
    if type(body.get("code")) is not int or body["code"] != 0:
        return error("资源汇总接口业务返回失败或格式变化", code)
    raw = signin.dig(body, "TotalCredits")
    try:
        if isinstance(raw, bool):
            raise ValueError()
        remaining = float(raw)
        if not math.isfinite(remaining) or remaining < 0:
            raise ValueError()
    except (TypeError, ValueError, OverflowError):
        return error("接口未返回有效积分余额", code)
    remaining = round(remaining, 2)
    if remaining.is_integer():
        remaining = int(remaining)
    plan = signin.dig(body, "SubscriptionPackageName")
    paid = signin.dig(body, "IsPaidUser")
    return 0, {
        "result": "BALANCE",
        "remaining_credits": remaining,
        "plan": plan if isinstance(plan, str) and len(plan) <= 80 else None,
        "is_paid_user": paid if type(paid) is bool else None,
        "report": "剩余积分：%s" % remaining,
    }


def resolve_for_edition(edition, session):
    """兼容旧上游在 macOS 未识别 AI 版运行时的情况，仍复用原会话处理。"""
    try:
        return signin.resolve_session(session)
    except signin.AuthError as exc:
        if (exc.reason != "RUNTIME_NOT_FOUND" or edition != "ai"
                or sys.platform != "darwin" or os.environ.get("WORKBUDDY_EXE")):
            raise
        for root in (Path("/Applications"), Path.home() / "Applications"):
            runtime = signin._mac_runtime(str(root / "WorkBuddy AI.app"))
            if runtime and os.path.isfile(runtime) and os.access(runtime, os.X_OK):
                # 仅在当前查询进程中指定相同客户端，绝不写入环境配置。
                previous = os.environ.get("WORKBUDDY_EXE")
                os.environ["WORKBUDDY_EXE"] = runtime
                try:
                    return signin.resolve_session(session)
                finally:
                    if previous is None:
                        os.environ.pop("WORKBUDDY_EXE", None)
                    else:
                        os.environ["WORKBUDDY_EXE"] = previous
        raise


def run(edition):
    """独立查询单一客户端，一端异常不影响另一端。"""
    try:
        path = credential_for(edition)
        if not path:
            return error("未找到该客户端的登录凭据，请先登录对应客户端")
        session = signin.load_session_retry(os.fspath(path))
        signin._validate_session(session)
        endpoint = signin.session_endpoint(session)
        if endpoint != EDITIONS[edition][2]:
            return error("登录凭据与客户端版本不匹配，已拒绝查询")
        # 复用原脚本的登录会话处理，不修改凭据、不刷新、不写回。
        signin._start_budget()
        session = resolve_for_edition(edition, session)
        headers = signin.build_headers(session)
        return parse_summary(*query_resource(endpoint, headers))
    except signin.AuthError:
        return error("当前登录凭据不可用，请检查客户端登录状态")
    except Exception:
        # 原始异常可能含敏感请求内容，不输出。
        return error("查询异常，请检查本机登录状态和网络")


def run_all(edition=None):
    """默认分别查询两个客户端，保留独立结果，不计算虚假总余额。"""
    results = {}
    failed = 0
    for key in (edition,) if edition else EDITIONS:
        code, result = run(key)
        results[EDITIONS[key][0]] = result
        failed += int(code != 0)
    state = "BALANCE" if not failed else "ERROR" if failed == len(results) else "PARTIAL"
    return int(failed != 0), {"result": state, "accounts": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", choices=EDITIONS, help="仅查国内版 cn 或国际版 ai；默认两版均查")
    args = parser.parse_args(argv)
    code, result = run_all(args.edition)
    print(json.dumps(signin._redact_output(result), ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
