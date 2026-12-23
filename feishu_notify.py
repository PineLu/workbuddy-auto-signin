import os, sys, time, hmac, hashlib, base64, requests, json
from urllib.parse import urlsplit

import signin

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signin.log")


def notify_log(msg):
    """推送结果留痕到 signin.log，便于回溯推送是否真正发出。"""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] [feishu-notify] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception as e:
        print("推送日志写入失败:", e)

def gen_sign(timestamp, secret):
    string_to_sign = '{}\n{}'.format(timestamp, secret)
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode('utf-8')

def format_json_block(output):
    """原文 JSON 格式化后套 markdown 代码块；非 JSON 则按纯文本代码块回落。"""
    try:
        data = json.loads(output[output.find("{"):output.rfind("}") + 1])
        pretty = json.dumps(data, ensure_ascii=False, indent=2)
        return "```json\n%s\n```" % pretty
    except Exception:
        return "```\n%s\n```" % output

RETRY_DELAYS = [10, 30]      # 失败后依次等待秒数，即最多重试 2 次
RETRYABLE_CODES = {11232}    # 飞书频率限制，属瞬时限流，可重试


def send_feishu(title, text, is_error=False, service="WorkBuddy", balance_summary=""):
    """发送签到通知；可选余额摘要，原 JSON 代码块保持不变。成功返回 True。"""
    # 运行时读取既有 .env；不要将通知密钥放进源码或日志。
    signin._load_dotenv()
    webhook = (os.environ.get("WORKBUDDY_FEISHU_WEBHOOK") or "").strip()
    secret = (os.environ.get("WORKBUDDY_FEISHU_SECRET") or "").strip()
    try:
        target = urlsplit(webhook)
        if (target.scheme != "https" or target.hostname not in ("open.feishu.cn", "open.larksuite.com")
                or target.username or target.password or target.port not in (None, 443)
                or target.query or target.fragment
                or not target.path.startswith("/open-apis/bot/v2/hook/")
                or not target.path.removeprefix("/open-apis/bot/v2/hook/").strip("/")):
            raise ValueError()
    except ValueError:
        notify_log("飞书 Webhook 缺失或格式无效")
        return False
    content = format_json_block(text)
    if balance_summary:
        content = balance_summary.strip() + "\n" + content
    if is_error:
        if service == "WorkBuddy":
            markdown = ("❌ WorkBuddy 自动签到失败或 Token 已过期！\n"
                        "%s\n⚠️ 请重新打开 WorkBuddy 客户端登录以刷新 Token！" % content)
        else:
            markdown = ("❌ %s 每日自动签到失败！\n%s\n⚠️ 请检查客户端登录态和签到日志。"
                        % (service, content))
        template = "red"
    else:
        markdown = "✅ %s 每日自动签到成功！\n%s" % (service, content)
        template = "green"

    total = len(RETRY_DELAYS) + 1
    for attempt in range(total):
        ts = str(int(time.time()))
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": template,
                },
                "elements": [
                    {"tag": "markdown", "content": markdown},
                ],
            },
        }
        if secret:
            payload.update(timestamp=ts, sign=gen_sign(ts, secret))
        try:
            resp = requests.post(webhook, json=payload, headers={"Content-Type": "application/json"},
                                 timeout=10, allow_redirects=False)
            try:
                code = resp.json().get("code")
            except Exception:
                code = None
            if resp.status_code == 200 and code == 0:
                notify_log("推送成功 (HTTP %s%s)" % (
                    resp.status_code, "" if attempt == 0 else "，第 %d 次重试" % attempt))
                return True
            detail = "HTTP %s code=%s" % (resp.status_code, code if type(code) is int else "unknown")
            retryable = code in RETRYABLE_CODES
        except Exception as e:
            detail = "网络请求异常（%s）" % type(e).__name__
            retryable = True   # 网络异常通常瞬时，重试

        if not retryable or attempt == total - 1:
            notify_log("推送失败%s: %s" % ("" if attempt == 0 else "（重试 %d 次后）" % attempt, detail))
            print("飞书推送失败:", detail)
            return False
        notify_log("推送失败将重试(%d/%d): %s" % (attempt + 1, len(RETRY_DELAYS), detail))
        print("飞书推送失败，%d 秒后重试: %s" % (RETRY_DELAYS[attempt], detail))
        time.sleep(RETRY_DELAYS[attempt])

if __name__ == "__main__":
    status = sys.argv[1] if len(sys.argv) > 1 else "success"
    msg = sys.argv[2] if len(sys.argv) > 2 else "签到完成"
    summary = sys.argv[3] if len(sys.argv) > 3 else ""
    sys.exit(0 if send_feishu("WorkBuddy 签到通知", msg, is_error=(status != "success"), balance_summary=summary) else 1)
