#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘自动签到领永久空间（GitHub Actions 版）
零第三方依赖，仅用 Python 标准库。

签到策略：
  - 优先使用 drive-m.quark.cn/1/clouddrive/capacity/growth/sign（纯 API，实测不返回 HTML）
  - 回退 pan.quark.cn/growth/signin（部分环境会被 WAF 返回 HTML 首页）
  - 自动从 Cookie 提取 ctoken 并注入 X-CSRF-TOKEN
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
# 夸克网盘接口：优先 drive-m（纯 API，实测不返回 HTML），pan.quark.cn 作为回退
DRIVE_M_BASE = "https://drive-m.quark.cn/1/clouddrive/capacity/growth"
DRIVE_M_QS = "?pr=ucpro&fr=pc&uc_param_str="
DRIVE_M_SIGN_URL = DRIVE_M_BASE + "/sign" + DRIVE_M_QS
DRIVE_M_INFO_URL = DRIVE_M_BASE + "/info" + DRIVE_M_QS

PAN_SIGN_URL = "https://pan.quark.cn/growth/signin"
PAN_USER_INFO_URL = "https://pan.quark.cn/user/info"
PAN_BONUS_URL = "https://pan.quark.cn/growth/signin/bonus"

# 向后兼容
SIGN_URL = DRIVE_M_SIGN_URL
USER_INFO_URL = DRIVE_M_INFO_URL
BONUS_URL = PAN_BONUS_URL

# 默认 User-Agent 建议与 Cookie 来源一致：PC 端 Cookie 用 PC UA，手机端 Cookie 用手机 UA
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
MAX_RETRIES = 2
RETRY_DELAY = 1


def bj_now():
    return (datetime.datetime.now(datetime.timezone.utc) +
            datetime.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


def parse_accounts_arg(accounts_arg):
    """解析 --accounts / QUARK_ACCOUNTS，返回账号列表。"""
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
        out.append({
            "cookie": item.get("cookie") or "",
            "ua": item.get("ua") or "",
        })
    return out


def extract_csrf_token(cookie):
    """从 Cookie 中提取 ctoken，作为 X-CSRF-TOKEN 请求头（签到接口强制校验）。"""
    if not cookie:
        return ""
    m = re.search(r"ctoken=([^;\s]+)", cookie)
    if m:
        return m.group(1)
    return ""


def _looks_like_html(text):
    if not isinstance(text, str):
        return False
    t = text.lstrip().lower()
    return t.startswith("<!doctype") or t.startswith("<html") or "<html" in t[:200]


def make_client(cookie, ua):
    csrf = extract_csrf_token(cookie)

    def call_once(method, url, body=None):
        # 最小请求头：多余的 Accept/Accept-Language 会触发 WAF 返回 HTML 首页(HTTP 200)
        headers = {
            "Cookie": cookie,
            "User-Agent": ua or DEFAULT_UA,
            "Origin": "https://pan.quark.cn",
            "Referer": "https://pan.quark.cn/",
            "Content-Type": "application/json",
        }
        csrf = extract_csrf_token(cookie)
        if csrf:
            headers["X-CSRF-TOKEN"] = csrf

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                body_raw = resp.read().decode("utf-8", "replace")
                code = resp.getcode()
        except urllib.error.HTTPError as e:
            body_raw = e.read().decode("utf-8", "replace") if e.fp else ""
            code = e.code
        except Exception as e:
            return -1, {"error": "request_failed: %s" % e}

        try:
            return code, json.loads(body_raw)
        except Exception:
            if _looks_like_html(body_raw):
                return code, {"_raw_html": body_raw[:500], "_error": "html_response",
                              "_hint": "接口返回 HTML，通常是请求头触发反爬或 Cookie/UA 不匹配"}
            return code, {"_raw": body_raw[:500]}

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


def do_signin(call, cookie):
    """执行签到流程：查询用户 -> 签到 -> 领奖励 -> 查空间信息。"""
    res = {"date": bj_now()}
    if not cookie:
        res.update(status="error", reason="no_cookie", hint="缺少 QUARK_COOKIE")
        return res

    # 1. 查询用户信息（优先 drive-m growth/info，回退 pan user/info）
    user_endpoints = [("GET", DRIVE_M_INFO_URL, None), ("GET", PAN_USER_INFO_URL, None)]
    user_ok = False
    for mth, u, b in user_endpoints:
        code, resp = call(mth, u, b)
        res["http_user"] = code
        if code == 200 and isinstance(resp, dict):
            data = resp.get("data", {}) or {}
            nickname = data.get("nickname", "") or data.get("nick_name", "")
            if nickname:
                res["nickname"] = nickname
            total_space = data.get("total_space", 0) or data.get("total_capacity", 0)
            used_space = data.get("used_space", 0) or data.get("used_capacity", 0)
            if total_space:
                res["total_space_gb"] = round(total_space / (1024 ** 3), 2)
            if used_space:
                res["used_space_gb"] = round(used_space / (1024 ** 3), 2)
            cap_sign = data.get("cap_sign") or data.get("sign_daily_reward")
            if cap_sign:
                res["cap_sign"] = cap_sign
            user_ok = True
            break
        if isinstance(resp, dict) and resp.get("_error") == "html_response":
            res["user_html_fallback"] = True
            continue
        if code in (401, 403):
            res["user_last_resp"] = resp if isinstance(resp, dict) else {"_raw": str(resp)[:300]}
            continue
        res["user_error"] = "HTTP %d" % code
    if not user_ok and res.get("http_user") in (401, 403):
        res.update(status="error", reason="auth_failed",
                   hint="Cookie 无效或已过期（user/info 返回 %s）。请重新登录 pan.quark.cn 抓取完整 Cookie（含 ctoken、__pus、__puus、__uid）。" % res.get("http_user"))
        return res

    # 2. 每日签到（优先 drive-m，回退 pan）
    sign_endpoints = [
        ("POST", DRIVE_M_SIGN_URL, {"sign_cyclic": True}),
        ("POST", PAN_SIGN_URL, {}),
    ]
    code, resp = None, None
    for mth, u, b in sign_endpoints:
        code, resp = call(mth, u, b)
        if isinstance(resp, dict) and resp.get("_error") == "html_response":
            res["sign_html_fallback_from"] = u
            continue
        break
    res["http_sign"] = code
    res["sign_raw"] = resp if isinstance(resp, dict) else {"_raw": str(resp)[:500]}

    # 解析签到结果（兼容 drive-m / pan 两种格式）
    if isinstance(resp, dict) and resp.get("_error") == "html_response":
        res.update(status="error", reason="signin_html",
                   hint="签到接口返回 HTML 页面（被 WAF/反爬拦截）。已自动尝试 drive-m 与 pan 端点均失败；"
                        "请确认 Cookie 为浏览器登录 pan.quark.cn 后抓取的完整值（含 ctoken/__pus/__puus/__uid），"
                        "并尝试使用 PC UA。")
        return res

    if code == 200 and isinstance(resp, dict):
        # pan: {"data":{"reward":N,"continuous":N}}  drive-m: {"data":{"sign_daily_reward":N,...}} or {"data":true}
        data = resp.get("data", {}) if isinstance(resp.get("data"), dict) else {}
        reward = data.get("reward", 0) or data.get("sign_daily_reward", 0) or data.get("cap_sign", {}).get("sign_daily_reward", 0) if isinstance(data.get("cap_sign"), dict) else (data.get("reward", 0) or data.get("sign_daily_reward", 0))
        # normalize reward
        if isinstance(data.get("cap_sign"), dict):
            reward = reward or data.get("cap_sign", {}).get("sign_daily_reward", 0)
        continuous = data.get("continuous", 0) or data.get("sign_cyclic", 0) or data.get("progress", 0)
        res["reward_mb"] = reward
        res["continuous_days"] = continuous
        sign_ok = resp.get("status") in (200, "ok", "OK") or resp.get("code") in (0, 200) or resp.get("success") is True or data is not None
        msg = resp.get("message") or resp.get("msg") or ""
        if any(k in str(msg) for k in ["已签到", "already", "repeat", "REPEAT"]):
            res["status"] = "ok"
            res["message"] = "今日已签到（幂等跳过）"
        elif reward:
            res["status"] = "ok"
            res["message"] = "签到成功，获得 %sMB 空间，连续签到 %s 天" % (reward, continuous)
        elif sign_ok and code == 200:
            res["status"] = "ok"
            res["message"] = msg or "签到成功（无额外奖励或已签）"
        else:
            res["status"] = "error"
            res["reason"] = "signin_failed"
            res["hint"] = "HTTP 200 但响应未识别为成功: %s" % str(resp)[:300]
            return res
    elif code == 400 or (isinstance(resp, dict) and resp.get("code") in (4001, 44210, -1)):
        msg = resp.get("message") or resp.get("msg") or "" if isinstance(resp, dict) else ""
        res["status"] = "ok"
        res["message"] = "今日已签到（幂等跳过）" if not msg else str(msg)
    elif code in (401, 403):
        csrf_hint = ("未从 Cookie 中提取到 ctoken；签到接口需要 X-CSRF-TOKEN。请重新抓取包含 ctoken 的完整 Cookie。"
                     if not extract_csrf_token(cookie) else
                     "已带 CSRF Token 仍被拒绝，可能 Cookie 过期、UA 与 Cookie 来源不匹配、或接口风控。")
        raw_hint = resp if isinstance(resp, dict) else str(resp)[:200]
        res.update(status="error", reason="auth_failed",
                   hint="签到鉴权失败（HTTP %d）。%s 原始响应：%s" % (code, csrf_hint, raw_hint),
                   csrf_sent=bool(extract_csrf_token(cookie)),
                   raw=resp)
        return res
    else:
        res.update(status="error", reason="signin_failed",
                   hint="HTTP %s，详情见 sign_raw" % code,
                   raw=resp)
        return res

    # 3. 领取签到奖励（pan bonus 端点）
    for mth, u, b in [("POST", PAN_BONUS_URL, {})]:
        code_b, resp_b = call(mth, u, b)
        res["http_bonus"] = code_b
        if code_b == 200 and isinstance(resp_b, dict):
            bdata = resp_b.get("data", {}) or {}
            bonus = bdata.get("reward", 0) or bdata.get("sign_daily_reward", 0)
            if bonus:
                res["bonus_mb"] = bonus
                res["message"] = res.get("message", "") + "，额外奖励 %sMB" % bonus

    # 4. 字段探测：签到后多端点探测，原样带回关键字段，便于确认是否领到空间
    probe_endpoints = [
        ("GET", DRIVE_M_INFO_URL, None),
        ("GET", DRIVE_M_BASE + "/info?pr=ucpro&fr=android&uc_param_str=", None),
        ("GET", PAN_USER_INFO_URL, None),
        ("GET", "https://pan.quark.cn/account/info", None),
        ("GET", "https://drive-pc.quark.cn/1/clouddrive/capacity/growth/info?pr=ucpro&fr=pc&uc_param_str=", None),
    ]
    probes = []
    for mth, u, b in probe_endpoints:
        pc, pr = call(mth, u, b)
        entry = {"url": u, "http": pc}
        if isinstance(pr, dict):
            # 有些接口 data 在顶层或嵌套
            d = pr.get("data")
            if not isinstance(d, dict):
                # 尝试常见嵌套
                d = pr.get("response", {}).get("data") if isinstance(pr.get("response"), dict) else {}
            if not isinstance(d, dict):
                d = {}
            keys = [
                "total_capacity", "used_capacity", "total_space", "used_space",
                "cap_sign", "cap_composition", "sign_daily_reward", "sign_reward", "reward",
                "continuous", "sign_cyclic", "progress", "is_sign", "is_sign_today",
                "vip_type", "member_type", "nickname", "nick_name",
            ]
            picked = {k: d.get(k) for k in keys if k in d}
            if isinstance(d.get("cap_sign"), dict):
                inner = d["cap_sign"]
                for k in ["sign_daily_reward", "reward", "is_sign", "sign_progress", "progress"]:
                    if k in inner:
                        picked.setdefault("cap_sign." + k, inner.get(k))
            entry["data_keys"] = list(d.keys())[:60]
            entry["picked"] = picked
            # 只保留原始 data，避免过大；空也保留
            entry["raw_data"] = d
            # 如果顶层有 status/code/message 也带上
            for k in ["status","code","message","msg"]:
                if k in pr:
                    entry[k] = pr[k]
        else:
            entry["raw"] = str(pr)[:300]
        probes.append(entry)
    res["post_sign_probe"] = probes

    return res


def main():
    parser = argparse.ArgumentParser(description="夸克网盘自动签到领永久空间")
    parser.add_argument("--cookie", help="夸克网盘登录 Cookie（也可设环境变量 QUARK_COOKIE）")
    parser.add_argument("--ua", help="User-Agent（也可设环境变量 QUARK_UA）")
    parser.add_argument("--accounts", help="多账号 JSON 数组（也可设环境变量 QUARK_ACCOUNTS）")
    args = parser.parse_args()

    accounts_arg = args.accounts or os.environ.get("QUARK_ACCOUNTS", "")
    try:
        accounts = parse_accounts_arg(accounts_arg)
    except ValueError as e:
        print(json.dumps({"status": "error", "reason": "accounts_parse_failed", "hint": str(e)},
                         ensure_ascii=False))
        return 2

    if not accounts:
        single_cookie = (args.cookie or os.environ.get("QUARK_COOKIE") or "").strip()
        single_ua = args.ua or os.environ.get("QUARK_UA", "")
        if not single_cookie:
            print(json.dumps({"status": "error", "reason": "no_cookie",
                              "hint": "缺少 Cookie。请通过 --cookie 传入，或设置环境变量 QUARK_COOKIE；"
                                      "多账号请用 --accounts 或 QUARK_ACCOUNTS 传入 JSON 数组"},
                             ensure_ascii=False))
            return 2
        accounts = [{"cookie": single_cookie, "ua": single_ua}]

    results = []
    for idx, acc in enumerate(accounts):
        cookie = acc.get("cookie", "")
        ua = acc.get("ua") or args.ua or os.environ.get("QUARK_UA", "")
        call = make_client(cookie, ua)
        res = do_signin(call, cookie)
        res["account_index"] = idx
        results.append(res)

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

    output = {
        "date": bj_now(),
        "account_count": len(results),
        "accounts": results,
        "status": overall,
    }
    print(json.dumps(output, ensure_ascii=False))
    return 0 if overall == "ok" else 5


if __name__ == "__main__":
    sys.exit(main())