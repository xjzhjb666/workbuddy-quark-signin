#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘自动签到领空间（GitHub Actions 版）
零第三方依赖，仅用 Python 标准库。

【实测结论（2026-11 探测）】
  - Cookie 属于 pan.quark.cn 域：drive-m / drive-pc / drive 域一律 401 guest（跨域）
  - pan.quark.cn/growth/* 被 WAF 拦截，返回 HTML 首页
  - pan.quark.cn/1/clouddrive/capacity/growth/{info,sign} 返回空壳 200 + data:{}
    → 该端点不承载签到业务，签到不会生效
  - pan.quark.cn/1/clouddrive/member 返回完整空间数据，含
    extend_capacity_composition.sign_reward = 已累计的签到奖励空间（字节）

【签到策略】
  签到接口已不在公开 HTTP API 上（App 内私有签名），因此本脚本：
  1. 读取 member 接口，报告账号昵称、总空间、签到累计奖励空间
  2. 尝试调用签到端点
  3. 复查签到奖励空间是否变化 —— 这是判断签到是否真正生效的唯一可靠依据
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

QS = "?pr=ucpro&fr=pc&uc_param_str="

# pan 域接口（实测可用）
PAN_ACCOUNT_INFO = "https://pan.quark.cn/account/info"
PAN_MEMBER = "https://pan.quark.cn/1/clouddrive/member" + QS

# 签到端点候选（按历史版本可靠性排序）
SIGN_CANDIDATES = [
    ("pan growth/signin (青龙原版)", "POST", "https://pan.quark.cn/growth/signin", {}),
    ("pan growth/signin + cyclic", "POST", "https://pan.quark.cn/growth/signin" + QS,
     {"sign_cyclic": "True"}),
    ("pan /1/ capacity/growth/sign", "POST",
     "https://pan.quark.cn/1/clouddrive/capacity/growth/sign" + QS, {"sign_cyclic": "True"}),
    ("drive-m capacity/growth/sign", "POST",
     "https://drive-m.quark.cn/1/clouddrive/capacity/growth/sign" + QS, {"sign_cyclic": "True"}),
]

MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.220829.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36")
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")
DEFAULT_UA = PC_UA
MAX_RETRIES = 2
RETRY_DELAY = 1


def bj_now():
    return (datetime.datetime.now(datetime.timezone.utc) +
            datetime.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


def extract_csrf_token(cookie):
    m = re.search(r"(?:^|;\s*)ctoken=([^;\s]+)", cookie or "")
    return m.group(1) if m else ""


def _looks_like_html(text):
    if not isinstance(text, str):
        return False
    t = text.lstrip().lower()
    return t.startswith("<!doctype") or t.startswith("<html") or "<html" in t[:200]


def parse_accounts_arg(accounts_arg):
    if not accounts_arg or not str(accounts_arg).strip():
        return []
    try:
        data = json.loads(accounts_arg)
    except Exception as e:
        raise ValueError("QUARK_ACCOUNTS 不是合法的 JSON 数组：%s" % e)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("QUARK_ACCOUNTS 应为 JSON 数组")
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        out.append({"cookie": item.get("cookie") or "", "ua": item.get("ua") or "",
                    "name": item.get("name") or ""})
    return out


def make_client(cookie, ua):
    def call_once(method, url, body=None):
        headers = {
            "Cookie": cookie,
            "User-Agent": ua or DEFAULT_UA,
            "Content-Type": "application/json",
        }
        tok = extract_csrf_token(cookie)
        if tok:
            headers["X-CSRF-TOKEN"] = tok

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read().decode("utf-8", "replace")
                code = resp.getcode()
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace") if e.fp else ""
            code = e.code
        except Exception as e:
            return -1, {"error": "request_failed: %s" % e}

        try:
            return code, json.loads(raw)
        except Exception:
            if _looks_like_html(raw):
                return code, {"_error": "html_response", "_raw": raw[:200]}
            return code, {"_raw": raw[:400]}

    def call(method, url, body=None):
        code, resp = call_once(method, url, body)
        for _ in range(MAX_RETRIES):
            retryable = (code == -1) or (isinstance(code, int) and 500 <= code <= 599)
            if not retryable:
                break
            time.sleep(RETRY_DELAY)
            code, resp = call_once(method, url, body)
        return code, resp
    return call


def human_size(n):
    """字节转人类可读"""
    if not isinstance(n, (int, float)) or isinstance(n, bool) or n <= 0:
        return "0"
    units = [("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)]
    for name, base in units:
        if n >= base:
            return "%.2f %s" % (n / base, name)
    return "%d B" % n


def fetch_account(call):
    """读取账号信息：昵称 + 容量 + 签到奖励空间"""
    info = {}
    code, resp = call("GET", PAN_ACCOUNT_INFO, None)
    info["http_account"] = code
    if code == 200 and isinstance(resp, dict):
        d = resp.get("data") or {}
        if isinstance(d, dict):
            nick = d.get("nickname") or d.get("nick_name") or ""
            if nick:
                info["nickname"] = nick

    code, resp = call("GET", PAN_MEMBER, None)
    info["http_member"] = code
    if code == 200 and isinstance(resp, dict):
        d = resp.get("data") or {}
        if isinstance(d, dict) and d:
            info["member_data_ok"] = True
            total = d.get("total_capacity") or d.get("secret_total_capacity") or 0
            used = d.get("use_capacity") or d.get("secret_use_capacity") or 0
            info["total_bytes"] = total
            info["used_bytes"] = used
            info["total_human"] = human_size(total)
            info["used_human"] = human_size(used)
            ext = d.get("extend_capacity_composition")
            if isinstance(ext, dict):
                sr = ext.get("sign_reward")
                if isinstance(sr, (int, float)) and not isinstance(sr, bool):
                    info["sign_reward_bytes"] = sr
                    info["sign_reward_human"] = human_size(sr)
            info["member_type"] = d.get("member_type") or ""
    return info


def try_signin(call):
    """依次尝试签到端点，返回首个非 HTML 的响应"""
    attempts = []
    for name, method, url, body in SIGN_CANDIDATES:
        code, resp = call(method, url, body)
        entry = {"name": name, "method": method, "url": url, "http": code}
        if isinstance(resp, dict) and resp.get("_error") == "html_response":
            entry["result"] = "HTML/WAF拦截"
            attempts.append(entry)
            continue
        if isinstance(resp, dict):
            data = resp.get("data")
            if isinstance(data, dict) and data:
                entry["result"] = "有数据"
                entry["data_keys"] = list(data.keys())[:15]
            elif isinstance(resp.get("code"), int) and resp.get("code") not in (0, 200):
                entry["result"] = "code=%s %s" % (resp.get("code"),
                                                  str(resp.get("message") or "")[:50])
            else:
                entry["result"] = "空壳200"
        else:
            entry["result"] = "异常响应"
        attempts.append(entry)
        # 跳过 HTML 拦截的端点，继续试下一个
    return attempts


def do_signin(call, cookie):
    res = {"date": bj_now()}
    if not cookie:
        res.update(status="error", reason="no_cookie", hint="缺少 QUARK_COOKIE")
        return res

    # 1. 签到前：读取账号与空间基线
    before = fetch_account(call)
    res.update(before)
    if not before.get("member_data_ok") and before.get("http_account") in (401, 403):
        res.update(status="error", reason="auth_failed",
                   hint="Cookie 无效或已过期（account/info 返回 %s）。请重新登录 pan.quark.cn 抓取完整 Cookie。"
                        % before.get("http_account"))
        return res
    res["sign_reward_before_bytes"] = before.get("sign_reward_bytes", 0)
    res["sign_reward_before_human"] = before.get("sign_reward_human", "0")

    # 2. 尝试签到
    attempts = try_signin(call)
    res["sign_attempts"] = attempts
    usable = [a for a in attempts if a.get("result") != "HTML/WAF拦截"]
    res["sign_endpoint_used"] = usable[0]["url"] if usable else (attempts[0]["url"] if attempts else "")

    # 3. 签到后：复查签到奖励空间是否增加（唯一可靠的成功判据）
    time.sleep(2)
    after = fetch_account(call)
    res["verify_http"] = after.get("http_member")
    res["sign_reward_after_bytes"] = after.get("sign_reward_bytes", 0)
    res["sign_reward_after_human"] = after.get("sign_reward_human", "0")
    res["total_human"] = after.get("total_human") or before.get("total_human", "0")
    res["used_human"] = after.get("used_human") or before.get("used_human", "0")

    b = before.get("sign_reward_bytes", 0) or 0
    a = after.get("sign_reward_bytes", 0) or 0
    delta = a - b
    res["sign_delta_bytes"] = delta
    res["sign_delta_human"] = human_size(delta) if delta > 0 else "0"

    # 4. 判定
    if delta > 0:
        res["status"] = "ok"
        res["reward_mb"] = round(delta / (1024 * 1024), 2)
        res["message"] = "签到成功，获得 %s 空间" % human_size(delta)
        res["reason"] = None
    elif not usable:
        res["status"] = "unknown"
        res["reason"] = "signin_waf_blocked"
        res["hint"] = (
            "所有签到端点都被 WAF 拦截（返回 HTML 首页），签到请求没有到达业务层。"
            "说明签到接口已不在公开 HTTP API 上，只存在于 App 内的私有签名调用。"
        )
    else:
        # 端点返回 200 但奖励空间没变化
        any_data = any(a2.get("result") == "有数据" for a2 in attempts)
        if any_data:
            res["status"] = "unknown"
            res["reason"] = "sign_no_reward_change"
            res["hint"] = (
                "签到端点返回了业务数据，但签到奖励空间没有增加（%s → %s）。"
                "可能是今日已签到过，或该账号的签到奖励已停止发放。"
                % (human_size(b), human_size(a))
            )
        else:
            res["status"] = "unknown"
            res["reason"] = "signin_empty_response"
            res["hint"] = (
                "签到端点返回 HTTP 200 但 data 为空壳，且签到奖励空间没有变化（%s → %s）。"
                "签到请求命中了接口但未执行业务逻辑 —— 该端点不承载签到功能。"
                % (human_size(b), human_size(a))
            )
    return res


def main():
    parser = argparse.ArgumentParser(description="夸克网盘自动签到")
    parser.add_argument("--cookie", help="Cookie（也可用 QUARK_COOKIE）")
    parser.add_argument("--ua", help="pc / mobile，或完整 UA（也可用 QUARK_UA）")
    parser.add_argument("--accounts", help="多账号 JSON（也可用 QUARK_ACCOUNTS）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    parser.add_argument("--output", help="把 JSON 写入文件")
    args = parser.parse_args()

    ua_raw = args.ua or os.environ.get("QUARK_UA", "")
    if ua_raw and ua_raw.strip().lower() in ("pc", "desktop", "windows"):
        ua = PC_UA
    elif ua_raw and ua_raw.strip().lower() in ("mobile", "android", "m"):
        ua = MOBILE_UA
    else:
        ua = ua_raw or DEFAULT_UA

    accounts_arg = args.accounts or os.environ.get("QUARK_ACCOUNTS", "")
    try:
        accounts = parse_accounts_arg(accounts_arg)
    except ValueError as e:
        print(json.dumps({"status": "error", "reason": "accounts_parse_failed", "hint": str(e)},
                         ensure_ascii=False))
        return 2

    if not accounts:
        c = (args.cookie or os.environ.get("QUARK_COOKIE") or "").strip()
        if not c:
            err = {"status": "error", "reason": "no_cookie",
                   "hint": "缺少 Cookie：请设置 Secret QUARK_COOKIE"}
            print(json.dumps(err, ensure_ascii=False))
            print("\n[错误] 未配置 QUARK_COOKIE")
            return 2
        accounts = [{"cookie": c, "ua": ua, "name": ""}]

    results = []
    for idx, acc in enumerate(accounts):
        acc_ua = acc.get("ua") or ua
        call = make_client(acc["cookie"], acc_ua)
        r = do_signin(call, acc["cookie"])
        r["account_index"] = idx
        if acc.get("name"):
            r.setdefault("nickname", acc["name"])
        results.append(r)

    overall = "ok"
    for r in results:
        if r.get("status") == "error":
            overall = "error"
            break
    if overall == "ok":
        for r in results:
            if r.get("status") != "ok":
                overall = "partial"
                break

    output = {"date": bj_now(), "account_count": len(results),
              "accounts": results, "status": overall}
    payload = json.dumps(output, ensure_ascii=False)

    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception as e:
            print("[警告] 写结果文件失败：%s" % e)

    if args.json:
        print(payload)
    else:
        print(format_human(output))
    return 0 if overall == "ok" else 5


def format_human(result):
    """人类可读输出，直接打印到 Actions 日志"""
    L = []
    L.append("=" * 60)
    L.append("夸克网盘签到结果  %s" % result.get("date", ""))
    L.append("=" * 60)

    for acc in result.get("accounts", []):
        idx = acc.get("account_index", 0)
        nick = acc.get("nickname") or "（未获取）"
        L.append("")
        L.append("【账号 %s】%s" % (idx, nick))

        # 账号信息始终显示
        if acc.get("total_human") and acc.get("total_human") != "0":
            L.append("  总空间　　：%s" % acc["total_human"])
        if acc.get("used_human") and acc.get("used_human") != "0":
            L.append("  已用空间　：%s" % acc["used_human"])
        L.append("  签到奖励　：%s → %s" % (
            acc.get("sign_reward_before_human", "0"),
            acc.get("sign_reward_after_human", "0")))

        status = acc.get("status")
        if status == "ok":
            L.append("  状态　　　：✅ 签到成功")
            L.append("  本次获得　：%s" % acc.get("sign_delta_human", "0"))
            if acc.get("message"):
                L.append("  说明　　　：%s" % acc["message"])
        elif status == "error":
            L.append("  状态　　　：❌ 失败")
            L.append("  原因　　　：%s" % (acc.get("hint") or acc.get("reason")))
        else:
            L.append("  状态　　　：⚠️ 未确认")
            if acc.get("hint"):
                L.append("  说明　　　：%s" % acc["hint"])

        # 端点尝试情况
        attempts = acc.get("sign_attempts") or []
        if attempts:
            L.append("  端点尝试　：")
            for a in attempts:
                L.append("    - %-28s HTTP %-4s %s" % (
                    a.get("name", "")[:28], a.get("http"), a.get("result", "")))

    L.append("")
    L.append("整体状态：%s" % result.get("status", "未知"))
    L.append("=" * 60)
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())
