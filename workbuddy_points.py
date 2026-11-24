#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy 积分助手 —— 签到 + 派猫猫旅行（通用云端版，支持多账号）

特性：
  - 零第三方依赖，仅用 Python 标准库，可运行于任意有 Python 3 的环境（含云端定时调度）。
  - 不依赖本机 WorkBuddy 客户端，不读取任何本地文件，不写任何本地日志。
  - 不含任何账号凭证：accessToken / uid / domain 全部由使用者在运行时提供。
  - 幂等安全：今日已签 / 今日已派 / 旅行中 均自动跳过，不重复操作。
  - 输出脱敏：token 仅以 eyJ...xxxx 形态出现，不打印明文。
  - 有限重试：网络错误 / 5xx 自动重试 2 次；状态查询失败时幂等兜底并标记 uncertain。
  - 多账号：--accounts 传 JSON 数组（或环境变量 WORKBUDDY_ACCOUNTS），逐账号签到并汇总。

凭证提供方式（优先级从高到低）：
  1. 命令行参数：--token <accessToken> [--uid <uid>] [--domain <domain>]
  2. 环境变量：WORKBUDDY_TOKEN [--uid 时可用 WORKBUDDY_UID]
  3. 多账号：--accounts '[{"token":"...","uid":"...","domain":"..."}, ...]' 或 WORKBUDDY_ACCOUNTS
  4. uid / domain 若未提供，会尝试从 accessToken 的 JWT 载荷中自动解析（sub / iss）。

用法示例：
  export WORKBUDDY_TOKEN="eyJ..."
  python workbuddy_points.py                       # 签到 + 派猫（默认 all，单账号）

  export WORKBUDDY_ACCOUNTS='[{"token":"eyJ...","uid":"xxx"},{"token":"eyJ...2","uid":"yyy","location_id":2}]'
  python workbuddy_points.py                       # 多账号签到

  python workbuddy_points.py --accounts '[{"token":"eyJ..."}]' --mode checkin  # 只签到

如何获取 accessToken：
  在你自己已登录的 WorkBuddy 客户端登录态中取得（形如 eyJ 开头的 JWT）。
  获取方式请自行参考客户端机制，本工具不内置任何解密或抓取逻辑，也不代你保存凭证。
"""
import argparse
import base64
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

# 官方接口（WorkBuddy 成长体系公开 HTTP 接口）
ENDPOINT = "https://copilot.tencent.com"
CHECKIN_STATUS_PATH = "/v2/billing/meter/checkin-activity-status"
CHECKIN_CLAIM_PATH = "/v2/billing/meter/daily-checkin"
TRAVEL_STATUS_PATH = "/activity/growth/buddy/travel/status"
TRAVEL_CONFIG_PATH = "/activity/growth/buddy/travel/config"
TRAVEL_DEPART_PATH = "/activity/growth/buddy/travel/depart"
TRAVEL_CLAIM_PATH = "/activity/growth/buddy/travel/claim"

DEFAULT_DOMAIN = "www.workbuddy.cn"
MAX_RETRIES = 2   # 网络错误 / 5xx 最多重试次数
RETRY_DELAY = 1   # 重试间隔（秒）


def bj_now():
    """北京时间字符串。"""
    return (datetime.datetime.now(datetime.timezone.utc) +
            datetime.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


def mask(secret):
    """凭证脱敏：仅保留前 5 后 4 位。"""
    if not isinstance(secret, str) or len(secret) <= 10:
        return "<empty/short>"
    return secret[:5] + "..." + secret[-4:]


def parse_jwt(token):
    """解析 JWT 载荷（不校验签名，仅取字段），失败返回 {}。"""
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg))
    except Exception:
        return {}


def clean_token(token):
    """清洗 token：去掉引号/换行/空白/误粘的 Bearer 前缀。"""
    if not isinstance(token, str):
        return ""
    t = token.strip().strip('"').strip("'").strip()
    t = t.replace("\r", "").replace("\n", "").replace(" ", "")
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t


def resolve_identity(token, uid_arg, domain_arg):
    """从 token 解析 uid / domain / 过期时间，命令行/环境变量优先。"""
    payload = parse_jwt(token)
    uid = (uid_arg or os.environ.get("WORKBUDDY_UID") or payload.get("sub") or "")
    domain = (domain_arg or os.environ.get("WORKBUDDY_DOMAIN") or "")
    if not domain:
        iss = payload.get("iss") or ""  # e.g. https://www.workbuddy.cn/auth/realms/copilot
        if "://" in iss:
            domain = iss.split("://", 1)[1].split("/", 1)[0]
        domain = domain or DEFAULT_DOMAIN
    exp = payload.get("exp")
    days_left = None
    if isinstance(exp, (int, float)):
        days_left = (exp - datetime.datetime.now().timestamp()) / 86400.0
    return uid, domain, days_left


def is_ok(code, resp):
    """统一判断响应是否成功：HTTP 200 且 code 为 0（兼容字符串 "0" 与缺失）。"""
    if code != 200 or not isinstance(resp, dict):
        return False
    if "code" not in resp:
        return True
    return resp.get("code") == 0 or resp.get("code") == "0"


def make_client(token, uid, domain, endpoint):
    """构造一个带鉴权头的 HTTP POST/GET 请求器（网络错误/5xx 自动有限重试）。"""
    def call_once(method, path, body=None):
        headers = {
            "Accept": "application/json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "X-User-Id": uid or "",
            "X-Domain": domain or "",
            "User-Agent": "Mozilla/5.0 WorkBuddy/5.3",
            "Referer": "https://www.workbuddy.cn/",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(endpoint + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.getcode(), json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace") if e.fp else ""
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"_raw": raw}
        except Exception as e:
            return -1, {"error": "request_failed: %s" % e}

    def call(method, path, body=None):
        code, resp = call_once(method, path, body)
        for _ in range(MAX_RETRIES):
            retryable = (code == -1) or (isinstance(code, int) and 500 <= code <= 599)
            if not retryable:
                break
            time.sleep(RETRY_DELAY)
            code, resp = call_once(method, path, body)
        return code, resp
    return call


def do_checkin(call):
    """每日签到：先查状态，未签才领取；状态查询失败时领取接口幂等兜底。"""
    code, resp = call("POST", CHECKIN_STATUS_PATH, {})
    if not is_ok(code, resp):
        cc, cr = call("POST", CHECKIN_CLAIM_PATH, {})
        if is_ok(cc, cr):
            d = cr.get("data", {}) or {}
            return {"status": "success", "uncertain": True, "reason": "status_query_failed",
                    "message": "状态查询失败，已直接领取成功（请核对）",
                    "credit": d.get("credit"),
                    "streak_days": d.get("streak_days"),
                    "total_credits": d.get("total_credits"),
                    "is_streak_day": cr.get("is_streak_day")}, d
        return {"status": "error", "uncertain": True, "phase": "status", "http": code,
                "reason": "status_query_failed",
                "hint": "状态查询与兜底领取均未成功，请稍后重跑确认（幂等，不会重复领取）",
                "body": resp, "claim_body": cr}, {}
    data = resp.get("data", {}) or {}
    streak = data.get("streak_days")
    total = data.get("total_credits")
    if data.get("today_checked_in"):
        return {"status": "already_signed", "message": "今日已签到, 安全跳过 (幂等)",
                "streak_days": streak, "total_credits": total}, data
    code, resp = call("POST", CHECKIN_CLAIM_PATH, {})
    if not is_ok(code, resp):
        return {"status": "error", "phase": "claim", "http": code, "body": resp}, data
    d = resp.get("data", {}) or {}
    return {"status": "success", "message": "领取成功",
            "credit": d.get("credit"),
            "streak_days": d.get("streak_days", streak),
            "total_credits": d.get("total_credits", total),
            "is_streak_day": resp.get("is_streak_day")}, d


def do_travel(call, location_id):
    """派猫猫旅行：先领已到家的奖励，再派空闲的猫出去；状态查询失败时幂等兜底。"""
    code, resp = call("GET", TRAVEL_STATUS_PATH)
    if not is_ok(code, resp):
        cc, cr = call("POST", TRAVEL_CLAIM_PATH, {})
        return {"state_before": "unknown", "uncertain": True, "reason": "status_query_failed",
                "claim": "success" if is_ok(cc, cr) else "failed:http=%s" % cc,
                "hint": "状态查询失败，已尝试幂等领取；派出未执行，请重跑确认（幂等，不会重复领取）"}
    data = resp.get("data", {}) or {}
    state = data.get("state")  # idle | traveling | arrived
    limit = bool(data.get("daily_limit_reached"))
    out = {"state_before": state}

    if state == "arrived":
        cc, cr = call("POST", TRAVEL_CLAIM_PATH, {})
        out["claim"] = "success" if is_ok(cc, cr) else "failed:http=%s" % cc
        c2, r2 = call("GET", TRAVEL_STATUS_PATH)
        if is_ok(c2, r2):
            d2 = r2.get("data", {}) or {}
            state, limit = d2.get("state"), bool(d2.get("daily_limit_reached"))

    if state == "idle" and not limit:
        loc = location_id
        if not loc:
            lc, lr = call("GET", TRAVEL_CONFIG_PATH)
            if is_ok(lc, lr):
                locs = ((lr.get("data", {}) or {}).get("locations") or [])
                if locs:
                    loc = locs[0].get("id", 1)
        dc, dr = call("POST", TRAVEL_DEPART_PATH, {"location_id": loc})
        out["depart"] = "success" if is_ok(dc, dr) else "failed:http=%s" % dc
        out["location_id"] = loc
    elif state == "traveling":
        out["skip"] = "traveling"
    elif limit:
        out["skip"] = "daily_limit_reached"
    return out


def run_account(token_arg, uid_arg, domain_arg, location_id, mode, show_token):
    """对单个账号执行签到+旅行，返回结果字典。"""
    token = clean_token(token_arg)
    res = {"date": bj_now(), "mode": mode, "token_diag": {}}

    raw_len = len(token_arg or "")
    res["token_diag"] = {
        "raw_length": raw_len,
        "clean_length": len(token),
        "segments": token.count(".") + 1 if token else 0,
        "starts_with_eyJ": token.startswith("eyJ"),
    }
    _payload = parse_jwt(token)
    res["token_diag"]["jwt_parsed"] = bool(_payload)
    if _payload:
        res["token_diag"]["has_exp"] = isinstance(_payload.get("exp"), (int, float))
        res["token_diag"]["has_sub"] = bool(_payload.get("sub"))
        res["token_diag"]["iss"] = _payload.get("iss")
    if show_token:
        res["token"] = mask(token)

    if not token:
        res.update(status="error", reason="no_token", hint="缺少 accessToken")
        return res

    uid, domain, days_left = resolve_identity(token, uid_arg, domain_arg)
    if uid:
        res["uid"] = uid
    if domain:
        res["domain"] = domain
    if days_left is not None:
        res["token_days_left"] = round(days_left, 1)
        if days_left <= 0:
            res.update(status="error", reason="token_expired",
                       hint="accessToken 已过期。请在已登录的 WorkBuddy 客户端重新获取 token 并更新配置后重跑")
            return res
        if days_left <= 7:
            res["warning"] = "token 将在 %.1f 天内到期，请尽快更新" % days_left

    call = make_client(token, uid, domain, ENDPOINT)

    if mode in ("all", "checkin"):
        ck_res, _ = do_checkin(call)
        res["checkin"] = ck_res
    if mode in ("all", "travel"):
        res["travel"] = do_travel(call, location_id)

    res["status"] = res.get("status", "ok")
    ck = res.get("checkin") or {}
    tv = res.get("travel") or {}
    ck_status = ck.get("status")

    if ck_status == "error":
        res["status"] = "error"
        h = ck.get("http")
        if h == 401:
            res["reason"] = "unauthorized_401"
            res["hint"] = (
                "网关返回 401，token 未被接受。常见原因：token 已失效/被顶下线，"
                "或 Secret 中夹带引号/换行导致值被污染。建议：重新获取 accessToken，"
                "并用 --mode diagnose 核对 token_diag（starts_with_eyJ 应为 true、segments 应为 3）"
            )
        elif h == 403:
            res["reason"] = "forbidden_403"
            res["hint"] = "网关返回 403，账号可能无权限或触发风控，请人工核对"
    elif ck_status in (None, "success", "already_signed") and "failed" not in str(tv.get("claim")):
        res["status"] = "ok"
    else:
        res["status"] = "partial"
    return res


def parse_accounts_arg(accounts_arg):
    """解析 --accounts / WORKBUDDY_ACCOUNTS，返回账号列表（可能为空）。"""
    if not accounts_arg or not str(accounts_arg).strip():
        return []
    try:
        data = json.loads(accounts_arg)
    except Exception as e:
        raise ValueError("WORKBUDDY_ACCOUNTS 不是合法的 JSON 数组：%s" % e)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("WORKBUDDY_ACCOUNTS 应为 JSON 数组")
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        out.append({
            "token": item.get("token") or item.get("accessToken") or "",
            "uid": item.get("uid") or "",
            "domain": item.get("domain") or "",
            "location_id": item.get("location_id", 1),
        })
    return out


def main():
    parser = argparse.ArgumentParser(description="WorkBuddy 积分助手（签到 + 派猫猫旅行，支持多账号）")
    parser.add_argument("--token", help="accessToken（也可设环境变量 WORKBUDDY_TOKEN）")
    parser.add_argument("--uid", help="用户 UID（可选，默认从 token 的 sub 解析）")
    parser.add_argument("--domain", help="X-Domain（可选，默认从 token 的 iss 解析或 www.workbuddy.cn）")
    parser.add_argument("--endpoint", default=ENDPOINT, help="API 基址（默认 %s）" % ENDPOINT)
    parser.add_argument("--mode", choices=["all", "checkin", "travel", "diagnose"], default="all",
                        help="执行范围：all=签到+派猫（默认）/ checkin / travel / diagnose=仅诊断token不发请求")
    parser.add_argument("--location-id", type=int, default=1,
                        help="派猫地点 ID（默认 1；积分由系统随机，与地点无关）")
    parser.add_argument("--show-token", action="store_true", help="是否在输出中显示脱敏后的 token")
    parser.add_argument("--accounts", help="多账号 JSON 数组字符串（也可设环境变量 WORKBUDDY_ACCOUNTS）")
    args = parser.parse_args()

    # ---- diagnose：单账号 token 体检，不发请求 ----
    single_token = (args.token or os.environ.get("WORKBUDDY_TOKEN") or "").strip()
    if args.mode == "diagnose":
        if not single_token:
            print(json.dumps({
                "status": "error", "reason": "no_token",
                "hint": "缺少 accessToken。请通过 --token 传入，或设置环境变量 WORKBUDDY_TOKEN",
            }, ensure_ascii=False))
            return 2
        token = clean_token(single_token)
        diag = {
            "raw_length": len(single_token),
            "clean_length": len(token),
            "segments": token.count(".") + 1 if token else 0,
            "starts_with_eyJ": token.startswith("eyJ"),
        }
        _payload = parse_jwt(token)
        diag["jwt_parsed"] = bool(_payload)
        if _payload:
            diag["has_exp"] = isinstance(_payload.get("exp"), (int, float))
            diag["has_sub"] = bool(_payload.get("sub"))
            diag["iss"] = _payload.get("iss")
        print(json.dumps({"diagnose": diag, "status": "ok"}, ensure_ascii=False, indent=2))
        return 0 if (diag["jwt_parsed"] and diag["starts_with_eyJ"]) else 3

    # ---- 解析账号列表（多账号优先，回退单账号） ----
    accounts_arg = args.accounts or os.environ.get("WORKBUDDY_ACCOUNTS", "")
    try:
        accounts = parse_accounts_arg(accounts_arg)
    except ValueError as e:
        print(json.dumps({"status": "error", "reason": "accounts_parse_failed", "hint": str(e)},
                         ensure_ascii=False))
        return 2

    if not accounts:
        if not single_token:
            print(json.dumps({
                "status": "error", "reason": "no_token",
                "hint": "缺少 accessToken。请通过 --token 传入，或设置环境变量 WORKBUDDY_TOKEN；"
                        "多账号请用 --accounts 或 WORKBUDDY_ACCOUNTS 传入 JSON 数组",
            }, ensure_ascii=False))
            return 2
        accounts = [{
            "token": single_token,
            "uid": args.uid or "",
            "domain": args.domain or "",
            "location_id": args.location_id,
        }]

    # ---- 逐账号执行 ----
    results = []
    for idx, acc in enumerate(accounts):
        res = run_account(
            token_arg=acc.get("token", ""),
            uid_arg=acc.get("uid") or args.uid or os.environ.get("WORKBUDDY_UID", ""),
            domain_arg=acc.get("domain") or args.domain or os.environ.get("WORKBUDDY_DOMAIN", ""),
            location_id=acc.get("location_id", args.location_id),
            mode=args.mode,
            show_token=args.show_token,
        )
        res["account_index"] = idx
        if acc.get("uid"):
            res.setdefault("uid", acc["uid"])
        if acc.get("domain"):
            res.setdefault("domain", acc["domain"])
        results.append(res)

    # ---- 整体状态判定 ----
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
        "mode": args.mode,
        "account_count": len(results),
        "accounts": results,
        "status": overall,
    }
    print(json.dumps(output, ensure_ascii=False))
    return 0 if overall == "ok" else 5


if __name__ == "__main__":
    sys.exit(main())