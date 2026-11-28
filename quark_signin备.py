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

# User-Agent：夸克签到入口只存在于移动端，默认使用移动端 UA
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.220829.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36")
QUARK_APP_UA = MOBILE_UA + " quark/7.9.0.500"
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0")
DEFAULT_UA = MOBILE_UA
UA_ALIASES = {
    "mobile": MOBILE_UA, "android": MOBILE_UA, "m": MOBILE_UA,
    "app": QUARK_APP_UA, "quark": QUARK_APP_UA,
    "pc": PC_UA, "desktop": PC_UA, "windows": PC_UA,
}
MAX_RETRIES = 2
RETRY_DELAY = 1


def resolve_ua(ua):
    """支持 --ua pc / mobile / app 快捷写法，也接受完整 UA 字符串。"""
    if not ua:
        return DEFAULT_UA
    key = str(ua).strip().lower()
    return UA_ALIASES.get(key, ua)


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
    ua = resolve_ua(ua)

    def call_once(method, url, body=None):
        # 最小请求头：参考移动端真实协议，只带 Cookie / UA / Content-Type / CSRF。
        # 额外发 Origin / Referer 会触发服务端 CORS 校验（403 Invalid CORS request）。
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
            # info 端点单位为 bytes（÷1048576 = MB）
            res["reward_mb"] = round(already_reward / (1024 * 1024), 2) if isinstance(already_reward, (int, float)) and not isinstance(already_reward, bool) else 0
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

        # 单位换算（对齐 Go 参考实现）：
        #   info 端点的 sign_daily_reward 单位是 bytes -> ÷1048576 得 MB
        #   sign 端点返回的奖励单位是 1/2048 MB -> ÷2048 得 MB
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
        # 空壳 200：code=0/message空/data={} —— 不能确认真签到了
        else:
            res["status"] = "unknown"
            res["reason"] = "empty_success_response"
            res["hint"] = (
                "接口返回 HTTP 200 + code=0，但 data 为空、无奖励字段。"
                "这通常表示请求命中了接口但参数/端点不匹配当前夸克版本，不能确认已领到空间。"
                "请在浏览器打开 pan.quark.cn 登录后进入“签到领空间”，F12 Network 抓取实际签到请求"
                "（URL、Request Headers、Payload、Response），把抓包信息发我对齐端点。"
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


def format_human(result):
    """把结果转成人类可读文本，直接打印在 Actions 日志里。"""
    lines = []
    lines.append("=" * 56)
    lines.append("夸克网盘签到结果  %s" % (result.get("date", "")))
    lines.append("=" * 56)

    accounts = result.get("accounts") or []
    if not accounts:
        accounts = [result]
    for acc in accounts:
        idx = acc.get("account_index", 0)
        nick = acc.get("nickname") or ""
        lines.append("")
        lines.append("【账号 %s%s】" % (idx, ("（%s）" % nick) if nick else ""))
        status = acc.get("status")
        if status == "ok":
            lines.append("  状态：✅ 成功")
            if acc.get("message"):
                lines.append("  说明：%s" % acc["message"])
            if acc.get("reward_mb"):
                lines.append("  签到奖励：%s MB" % acc["reward_mb"])
            if acc.get("bonus_mb"):
                lines.append("  额外奖励：%s MB" % acc["bonus_mb"])
            if acc.get("continuous_days"):
                lines.append("  连续签到：%s 天" % acc["continuous_days"])
            if acc.get("total_space_gb"):
                lines.append("  当前空间：%s GB" % acc["total_space_gb"])
        elif status == "error":
            lines.append("  状态：❌ 失败")
            lines.append("  原因：%s" % (acc.get("hint") or acc.get("reason") or "未知"))
        else:
            lines.append("  状态：⚠️ %s" % (status or "未知"))
            if acc.get("reason"):
                lines.append("  原因：%s" % acc["reason"])
            if acc.get("hint"):
                lines.append("  说明：%s" % acc["hint"])

        # 关键诊断信息：出错时直接打印，避免翻日志
        if acc.get("sign_endpoint_used"):
            lines.append("  签到端点：%s" % acc["sign_endpoint_used"])
        if acc.get("sign_skipped"):
            lines.append("  已签到标记：sign_daily=true（跳过重复签到）")
        if acc.get("http_user"):
            lines.append("  用户信息 HTTP：%s" % acc["http_user"])
        if acc.get("http_sign"):
            lines.append("  签到接口 HTTP：%s" % acc["http_sign"])
        if acc.get("csrf_sent") is False and status == "error":
            lines.append("  CSRF：未提取到 ctoken，请重新抓取完整 Cookie")
        raw = acc.get("sign_raw")
        if status != "ok" and isinstance(raw, dict):
            lines.append("  原始响应：%s" % json.dumps(raw, ensure_ascii=False)[:600])

    lines.append("")
    lines.append("整体状态：%s" % result.get("status", "未知"))
    lines.append("=" * 56)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="夸克网盘自动签到领永久空间")
    parser.add_argument("--cookie", help="夸克网盘登录 Cookie（也可设环境变量 QUARK_COOKIE）")
    parser.add_argument("--ua", help="User-Agent：pc / mobile / app，或完整 UA 字符串（也可设 QUARK_UA）")
    parser.add_argument("--accounts", help="多账号 JSON 数组（也可设环境变量 QUARK_ACCOUNTS）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON（默认输出可读文本）")
    parser.add_argument("--output", help="把完整 JSON 结果写入指定文件")
    parser.add_argument("--quiet", action="store_true", help="不打印可读文本")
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
            err = {"status": "error", "reason": "no_cookie",
                   "hint": "缺少 Cookie。请通过 --cookie 传入，或设置环境变量 QUARK_COOKIE；"
                           "多账号请用 --accounts 或 QUARK_ACCOUNTS 传入 JSON 数组"}
            print(json.dumps(err, ensure_ascii=False))
            print("\n[错误] 缺少 Cookie —— 请在 GitHub 仓库 Secrets 中配置 QUARK_COOKIE。")
            return 2
        accounts = [{"cookie": single_cookie, "ua": single_ua}]

    results = []
    for idx, acc in enumerate(accounts):
        cookie = acc.get("cookie", "")
        ua = acc.get("ua") or args.ua or os.environ.get("QUARK_UA", "")
        call = make_client(cookie, ua)
        res = do_signin(call, cookie)
        res["account_index"] = idx
        res["ua_used"] = resolve_ua(ua)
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
    payload = json.dumps(output, ensure_ascii=False)

    out_path = args.output or os.environ.get("QUARK_OUTPUT", "")
    if out_path:
        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception as e:
            print("[警告] 写入结果文件失败：%s" % e)

    if args.json:
        print(payload)
    elif not args.quiet:
        print(format_human(output))
    return 0 if overall == "ok" else 5


if __name__ == "__main__":
    sys.exit(main())
