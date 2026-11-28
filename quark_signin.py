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

# 默认 User-Agent：夸克签到入口只存在于移动端，默认使用移动端 UA（对齐 Go 参考实现）
# 如需 PC UA，设置环境变量 QUARK_UA 覆盖即可
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.220829.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36")
DEFAULT_UA = MOBILE_UA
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
        # 最小请求头（对齐 Go 参考实现）：只带 Cookie + UA + Content-Type + CSRF。
        # 不发 Origin / Referer —— 服务端 CORS 校验会拒绝（403 Invalid CORS request），
        # 或返回 HTTP 200 + data:{} 的空壳响应。
        headers = {
            "Cookie": cookie,
            "User-Agent": ua or DEFAULT_UA,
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

    # 1. 查询用户信息（按可靠性排序，逐个尝试直到拿到有效数据）
    #    growth/info 在部分账号/环境下返回 data:{}，所以要靠后面几个端点兜底拿昵称和容量。
    user_endpoints = [
        ("GET", PAN_USER_INFO_URL, None),
        ("GET", "https://pan.quark.cn/account/info", None),
        ("GET", "https://drive-pc.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc&uc_param_str=", None),
        ("GET", "https://drive-pc.quark.cn/1/clouddrive/config?pr=ucpro&fr=pc&uc_param_str=", None),
        ("GET", DRIVE_M_INFO_URL, None),
    ]
    user_ok = False
    for mth, u, b in user_endpoints:
        code, resp = call(mth, u, b)
        res["http_user"] = code
        if code == 200 and isinstance(resp, dict):
            data = resp.get("data", {}) or {}
            # 关键：HTTP 200 但 data 为空（如 growth/info 返回 data:{}）不算成功，
            # 必须继续尝试下一个端点，否则拿不到昵称/容量，也判断不出登录状态。
            if not isinstance(data, dict) or len(data) == 0:
                res.setdefault("user_empty_endpoints", []).append(u)
                continue
            nickname = (data.get("nickname", "") or data.get("nick_name", "")
                        or data.get("nick", "") or data.get("user_name", ""))
            if not nickname and isinstance(data.get("user"), dict):
                u2 = data["user"]
                nickname = u2.get("nickname", "") or u2.get("nick_name", "") or u2.get("nick", "")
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
            res["user_endpoint_used"] = u
            user_ok = True
            break
        if isinstance(resp, dict) and resp.get("_error") == "html_response":
            res["user_html_fallback"] = True
            continue
        if code in (401, 403):
            res["user_last_resp"] = resp if isinstance(resp, dict) else {"_raw": str(resp)[:300]}
            continue
        res.setdefault("user_errors", []).append({"url": u, "http": code})
    if not user_ok and res.get("http_user") in (401, 403):
        res.update(status="error", reason="auth_failed",
                   hint="Cookie 无效或已过期（user/info 返回 %s）。请重新登录 pan.quark.cn 抓取完整 Cookie（含 ctoken、__pus、__puus、__uid）。" % res.get("http_user"))
        return res

    # 2. 每日签到（先查 growth/info 判断是否已签，未签则 POST sign）
    #    参照夸克移动端真实协议：body 用字符串 "sign_cyclic":"True"，非布尔 true
    sign_body = {"sign_cyclic": "True"}
    code, resp = None, None
    sign_endpoint_used = None

    # 2.1 先查 info，看是否已签到（drive-m growth/info）
    ucode, uresp = call("GET", DRIVE_M_INFO_URL, None)
    if isinstance(uresp, dict):
        udata = uresp.get("data")
        if not isinstance(udata, dict):
            udata = {}
        cap_sign = udata.get("cap_sign")
        if isinstance(cap_sign, dict) and cap_sign.get("sign_daily") is True:
            # 已签过，直接读取奖励信息，不再 POST sign
            code = ucode
            resp = uresp
            res["sign_skipped"] = True
            res["http_sign"] = code
            res["sign_raw"] = resp
            already_reward = cap_sign.get("sign_daily_reward", 0)
            res["reward_mb"] = round(already_reward / (1024 * 1024), 2) if isinstance(already_reward, (int, float)) else 0
            res["continuous_days"] = cap_sign.get("sign_cyclic", 0) or cap_sign.get("progress", 0)
            res["status"] = "ok"
            res["message"] = "今日已签到（幂等跳过）"
            res["sign_endpoint_used"] = DRIVE_M_INFO_URL
    # 2.2 未签到或 info 不可用，则 POST sign
    if code != 200 or not res.get("sign_skipped"):
        for mth, u, b in [("POST", DRIVE_M_SIGN_URL, sign_body), ("POST", PAN_SIGN_URL, {})]:
            scode, sresp = call(mth, u, b)
            if isinstance(sresp, dict) and sresp.get("_error") == "html_response":
                res["sign_html_fallback_from"] = u
                continue
            code, resp = scode, sresp
            sign_endpoint_used = u
            break
    res["http_sign"] = code
    res["sign_raw"] = resp if isinstance(resp, dict) else {"_raw": str(resp)[:500]}
    if sign_endpoint_used:
        res["sign_endpoint_used"] = sign_endpoint_used

    # 解析签到结果（兼容 drive-m / pan 两种格式）
    if isinstance(resp, dict) and resp.get("_error") == "html_response":
        res.update(status="error", reason="signin_html",
                   hint="签到接口返回 HTML 页面（被 WAF/反爬拦截）。已自动尝试 drive-m 与 pan 端点均失败；"
                        "请确认 Cookie 为浏览器登录 pan.quark.cn 后抓取的完整值（含 ctoken/__pus/__puus/__uid），"
                        "并尝试使用 PC UA。")
        return res

    if code == 200 and isinstance(resp, dict):
        # pan: {"data":{"reward":N,"continuous":N}}
        # drive-m: {"data":{"cap_sign":{"sign_daily_reward":N(bytes),...},...}} or {"data":true}
        raw_data = resp.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        reward = data.get("reward", 0) or data.get("sign_daily_reward", 0)
        if isinstance(data.get("cap_sign"), dict):
            reward = reward or data.get("cap_sign", {}).get("sign_daily_reward", 0)
        continuous = data.get("continuous", 0) or data.get("sign_cyclic", 0) or data.get("progress", 0)

        # sign 端点返回的奖励单位是 1/2048 MB（对齐 Go 参考实现：reward/2048 = MB）
        if isinstance(data.get("cap_sign"), dict) and data.get("cap_sign", {}).get("sign_daily_reward"):
            reward = data["cap_sign"]["sign_daily_reward"]
        if isinstance(reward, (int, float)) and not isinstance(reward, bool):
            res["reward_mb"] = round(reward / 2048, 2)
        else:
            res["reward_mb"] = reward
        res["continuous_days"] = continuous
        msg = str(resp.get("message") or resp.get("msg") or "")

        # 明确的已签到/重复
        if any(k in msg for k in ["已签到", "already", "repeat", "REPEAT"]):
            res["status"] = "ok"
            res["message"] = "今日已签到（幂等跳过）"
        # 明确领到奖励
        elif res.get("reward_mb"):
            res["status"] = "ok"
            res["message"] = "签到成功，获得 %sMB 空间，连续签到 %s 天" % (res["reward_mb"], continuous)
        # data 有实质内容（有业务字段），视为成功
        elif isinstance(raw_data, dict) and len(raw_data) > 0:
            res["status"] = "ok"
            res["message"] = msg or "签到接口返回成功（请查看 sign_raw/post_sign_probe 确认奖励字段）"
        elif raw_data is True:
            res["status"] = "ok"
            res["message"] = "签到成功"
        # 空壳 200：code=0/message空/data={} —— 不能只看 sign 响应，多端点复查确认
        else:
            # 夸克 sign 接口成功时经常返回 data:{}，真实状态要靠 info 端点的 cap_sign 判断。
            # 注意 growth/info 在部分账号上同样返回 data:{}，所以要轮询多个参数组合。
            time.sleep(2)
            verify_urls = [
                DRIVE_M_INFO_URL,
                DRIVE_M_BASE + "/info?pr=ucpro&fr=android&uc_param_str=",
                DRIVE_M_BASE + "/info?pr=ucpro&fr=pc&uc_param_str=&device_id=&dfs=",
                "https://drive-pc.quark.cn/1/clouddrive/capacity/growth/info?pr=ucpro&fr=pc&uc_param_str=",
            ]
            vcap = {}
            vdata = {}
            for vu in verify_urls:
                vcode, vresp = call("GET", vu, None)
                res["verify_http"] = vcode
                if not isinstance(vresp, dict):
                    continue
                vd = vresp.get("data")
                if isinstance(vd, dict) and len(vd) > 0:
                    vdata = vd
                    res["verify_raw"] = vd
                    res["verify_endpoint"] = vu
                    if isinstance(vd.get("cap_sign"), dict):
                        vcap = vd["cap_sign"]
                        break
                if isinstance(vcap, dict) and vcap:
                    break

            if vcap.get("sign_daily") is True:
                # 复查确认今天已签上——sign 的空 data 只是接口不回显奖励
                v_reward = vcap.get("sign_daily_reward", 0)
                if isinstance(v_reward, (int, float)) and not isinstance(v_reward, bool) and v_reward:
                    res["reward_mb"] = round(v_reward / (1024 * 1024), 2)
                v_days = vcap.get("sign_cyclic", 0) or vcap.get("progress", 0) or vcap.get("count", 0)
                if v_days:
                    res["continuous_days"] = v_days
                res["status"] = "ok"
                res["message"] = "签到成功（sign 返回空 data，经 info 复查确认 sign_daily=true）"
                if res.get("reward_mb"):
                    res["message"] += "，获得 %sMB" % res["reward_mb"]
                if res.get("continuous_days"):
                    res["message"] += "，连续签到 %s 天" % res["continuous_days"]
            elif vcap.get("sign_daily") is False:
                # 复查明确显示今天还没签 —— 请求确实没生效
                res["status"] = "error"
                res["reason"] = "sign_not_effective"
                res["hint"] = (
                    "POST sign 返回 HTTP 200 + data 为空，复查 growth/info 显示 sign_daily=false，"
                    "说明签到请求没有真正生效（端点为 %s）。"
                    "需要抓取移动端 App 内实际签到请求的完整参数来对齐。"
                    % (sign_endpoint_used or DRIVE_M_SIGN_URL)
                )
            else:
                # info 也没给出明确状态：至少把账号信息带出来，并说明原因
                res["status"] = "unknown"
                res["reason"] = "sign_verified_no_data"
                tried = res.get("verify_endpoint") or DRIVE_M_INFO_URL
                res["hint"] = (
                    "sign 接口返回 HTTP 200 + code=0 但 data 为空（端点 %s）；"
                    "复查 info 也没有返回 cap_sign 字段，无法从接口确认今日签到状态。"
                    "这不是 Cookie 失效（账号信息已正常读取），而是该账号的 growth/info 接口不返回签到数据。"
                    "请到 App/网页「签到领空间」页面看今日是否显示已签到。"
                    % tried
                )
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
                if isinstance(bonus, (int, float)) and not isinstance(bonus, bool):
                    bonus = round(bonus / (1024 * 1024), 2)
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