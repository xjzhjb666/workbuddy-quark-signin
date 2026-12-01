#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘自动签到领空间（GitHub Actions 版）
零第三方依赖，仅用 Python 标准库。

【关键实测结论（2026-11）】
  1. X-CSRF-TOKEN 头是必需的
     实测：POST pan.quark.cn/growth/signin
       不带 X-CSRF-TOKEN → HTTP 403 Forbidden
       带   X-CSRF-TOKEN → HTTP 200
     头值取自 Cookie 里的 ctoken。

  2. 已签到时会返回 code=0 + data:{}
     官方接口在「今天已签到」状态下不发放奖励，返回 code=0 而 data 为空是正常行为，
     不能据此判定接口失效。必须在「未签到」状态下测试才能看到真实奖励字段。

  3. 各域 Cookie 不通用
     Cookie 属于 pan.quark.cn 域；用同一 Cookie 请求 drive-m / drive-pc 域
     多数情况返回 401 guest。但 drive-m 的 growth/sign 是官方签到入口
     （见公众号截图），在 Actions 环境中可正常返回。

  4. 签到奖励累计值（可靠读取）
     GET pan.quark.cn/1/clouddrive/member?pr=ucpro&fr=pc&uc_param_str=
       → data.extend_capacity_composition.sign_reward  (单位：字节)
     3879731200 字节 = 3700 MB，与 App「已累计获得空间」完全一致。
     总容量 = 基础 10GB + 该签到累计值。

【签到策略】
  1. 读 member 接口，报告昵称 / 总空间 / 累计签到奖励
  2. 按官方入口顺序尝试签到（drive-m sign 优先）
  3. 复查累计值是否增加 —— 同时用跨运行状态文件对比，判断今日是否真签上
"""
import argparse
import datetime
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zlib

QS = "?pr=ucpro&fr=pc&uc_param_str="

# pan 域接口（实测可用）
PAN_ACCOUNT_INFO = "https://pan.quark.cn/account/info"
PAN_MEMBER = "https://pan.quark.cn/1/clouddrive/member" + QS

# 签到端点候选（按实测有效性排序）
# 抓包证实：App 真实连接的是 drive-member.quark.cn（Spring 后端，0.2s 响应）
# drive-m.quark.cn 虽返回 200 但只回空壳 data:{}，不执行业务（20s 响应，旧服务）
DRIVE_MEMBER_BASE = "https://drive-member.quark.cn/1/clouddrive/capacity/growth"
DRIVE_M_BASE = "https://drive-m.quark.cn/1/clouddrive/capacity/growth"

SIGN_CANDIDATES = [
    # ★ 抓包确认的 App 真实域名（优先）
    ("drive-member sign (App真实)", "POST", DRIVE_MEMBER_BASE + "/sign" + QS,
     {"sign_cyclic": "True"}),
    ("drive-member sign bool", "POST", DRIVE_MEMBER_BASE + "/sign" + QS,
     {"sign_cyclic": True}),
    ("drive-member sign nobody", "POST", DRIVE_MEMBER_BASE + "/sign" + QS, None),
    # 旧域名（已知只回空壳）
    ("drive-m sign (空壳)", "POST", DRIVE_M_BASE + "/sign" + QS, {"sign_cyclic": "True"}),
    # pan 域同路径
    ("pan /1/ growth/sign", "POST",
     "https://pan.quark.cn/1/clouddrive/capacity/growth/sign" + QS, {"sign_cyclic": "True"}),
    # 青龙原版路径（已知 WAF）
    ("pan growth/signin", "POST", "https://pan.quark.cn/growth/signin", {}),
]

# 查询今日是否已签到（优先 App 真实域名）
INFO_CANDIDATES = [
    ("drive-member info (App真实)", "GET", DRIVE_MEMBER_BASE + "/info" + QS, None),
    ("drive-m info (旧)", "GET", DRIVE_M_BASE + "/info" + QS, None),
]
DRIVE_M_INFO = DRIVE_MEMBER_BASE + "/info" + QS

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
        # 完整浏览器化请求头：夸克 WAF 会检查头组合，
        # 缺 Accept-Encoding/Accept 时容易被判定为脚本而返回 HTML 拦截页。
        headers = {
            "Cookie": cookie,
            "User-Agent": ua or DEFAULT_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "Content-Type": "application/json",
            "Referer": "https://pan.quark.cn/",
        }
        tok = extract_csrf_token(cookie)
        if tok:
            headers["X-CSRF-TOKEN"] = tok

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                rawb = resp.read()
                code = resp.getcode()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
            # 请求了 gzip 就必须能解压，否则解析失败被误判
            if "gzip" in enc or rawb[:2] == b"\x1f\x8b":
                try:
                    rawb = gzip.decompress(rawb)
                except Exception:
                    pass
            elif "deflate" in enc:
                try:
                    rawb = zlib.decompress(rawb)
                except Exception:
                    try:
                        rawb = zlib.decompress(rawb, -zlib.MAX_WBITS)
                    except Exception:
                        pass
            raw = rawb.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                rawb = e.read()
                if rawb[:2] == b"\x1f\x8b":
                    rawb = gzip.decompress(rawb)
                raw = rawb.decode("utf-8", "replace")
            except Exception:
                raw = ""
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


def to_mb(n):
    """字节转 MB（与夸克 App 显示口径一致：3879731200 B = 3700 MB）"""
    if not isinstance(n, (int, float)) or isinstance(n, bool) or n <= 0:
        return 0
    return round(n / 1048576, 2)


def mb_str(n):
    """MB 数值格式化，整数不带小数"""
    if not n:
        return "0 MB"
    if abs(n - int(n)) < 0.005:
        return "%d MB" % int(round(n))
    return "%.2f MB" % n


def fetch_account(call):
    """读取账号信息：昵称 + 容量 + 签到累计奖励空间"""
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
            info["total_mb"] = to_mb(total)
            info["used_mb"] = to_mb(used)
            ext = d.get("extend_capacity_composition")
            if isinstance(ext, dict):
                sr = ext.get("sign_reward")
                if isinstance(sr, (int, float)) and not isinstance(sr, bool):
                    info["sign_reward_bytes"] = sr
                    info["sign_reward_human"] = human_size(sr)
                    # 与 App「累计获得 3700MB」同口径
                    info["sign_reward_mb"] = to_mb(sr)
            info["member_type"] = d.get("member_type") or ""
    return info


def diagnose(call, cookie):
    """诊断模式：完整打印签到相关接口的原始响应，不做任何判定"""
    print("=" * 70)
    print("诊断模式：完整原始响应")
    print("=" * 70)

    lines = [
        ("drive-m growth/info（查今日是否已签）", "GET", DRIVE_M_INFO, None),
        ("pan account/info（账号信息）", "GET", PAN_ACCOUNT_INFO, None),
        ("pan member（容量/累计签到）", "GET", PAN_MEMBER, None),
    ]
    for name, method, url, body in lines:
        code, resp = call(method, url, body)
        print("\n--- %s" % name)
        print("    %s %s" % (method, url))
        print("    HTTP %s" % code)
        print("    %s" % json.dumps(resp, ensure_ascii=False)[:1500])

    print("\n" + "=" * 70)
    print("注意：只在「今日尚未签到」时运行 --sign，才能看到签到真实返回")
    print("=" * 70)


def try_signin(call):
    """依次尝试签到端点，返回首个非 HTML 的响应"""
    attempts = []
    for name, method, url, body in SIGN_CANDIDATES:
        code, resp = call(method, url, body)
        entry = {"name": name, "method": method, "url": url, "http": code}
        if isinstance(resp, dict) and resp.get("_error") == "html_response":
            entry["result"] = "HTML/WAF拦截"
            entry["raw"] = resp.get("_raw", "")[:120]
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


def load_state(path):
    """读取上次运行的签到累计值，用于跨运行对比"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(path, state):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def do_signin(call, cookie, state=None, state_key="default"):
    """执行签到。state 用于跨运行对比累计签到值。"""
    res = {"date": bj_now()}
    if not cookie:
        res.update(status="error", reason="no_cookie", hint="缺少 QUARK_COOKIE")
        return res
    state = state if isinstance(state, dict) else {}
    prev = state.get(state_key) or {}

    # 1. 签到前：读取账号与空间基线
    before = fetch_account(call)
    res.update(before)
    if not before.get("member_data_ok") and before.get("http_account") in (401, 403):
        res.update(status="error", reason="auth_failed",
                   hint="Cookie 无效或已过期（account/info 返回 %s）。请重新登录 pan.quark.cn 抓取完整 Cookie。"
                        % before.get("http_account"))
        return res

    cur_bytes = before.get("sign_reward_bytes", 0) or 0
    cur_mb = before.get("sign_reward_mb", 0) or 0
    res["sign_reward_before_bytes"] = cur_bytes
    res["sign_reward_before_human"] = before.get("sign_reward_human", "0")
    res["sign_reward_before_mb"] = cur_mb
    res["today"] = bj_now()[:10]

    # 与上次运行对比（跨天累计变化）
    prev_mb = prev.get("sign_reward_mb")
    prev_date = prev.get("date", "")
    if isinstance(prev_mb, (int, float)) and not isinstance(prev_mb, bool):
        res["sign_reward_prev_mb"] = prev_mb
        res["sign_reward_prev_date"] = prev_date
        res["sign_reward_prev_delta_mb"] = round(cur_mb - prev_mb, 2)

    # 2. 尝试签到
    attempts = try_signin(call)
    res["sign_attempts"] = attempts
    usable = [a for a in attempts if a.get("result") != "HTML/WAF拦截"]
    res["sign_endpoint_used"] = usable[0]["url"] if usable else (attempts[0]["url"] if attempts else "")

    # 3. 签到后：复查累计签到值
    time.sleep(2)
    after = fetch_account(call)
    res["verify_http"] = after.get("http_member")
    after_bytes = after.get("sign_reward_bytes", cur_bytes) or cur_bytes
    after_mb = after.get("sign_reward_mb", cur_mb) or cur_mb
    res["sign_reward_after_bytes"] = after_bytes
    res["sign_reward_after_human"] = after.get("sign_reward_human", "0")
    res["sign_reward_after_mb"] = after_mb
    res["total_human"] = after.get("total_human") or before.get("total_human", "0")
    res["used_human"] = after.get("used_human") or before.get("used_human", "0")
    res["total_mb"] = after.get("total_mb") or before.get("total_mb", 0)

    delta_bytes = after_bytes - cur_bytes
    delta_mb = round(after_mb - cur_mb, 2)
    res["sign_delta_bytes"] = delta_bytes
    res["sign_delta_human"] = human_size(delta_bytes) if delta_bytes > 0 else "0"
    res["sign_delta_mb"] = delta_mb if delta_bytes > 0 else 0
    res["sign_cumulative_mb"] = after_mb

    # 4. 判定
    #    核心指标：本次运行内累计值是否增加
    if delta_bytes > 0:
        res["status"] = "ok"
        res["reward_mb"] = delta_mb
        res["message"] = "签到成功，本次获得 %s（累计 %s）" % (mb_str(delta_mb), mb_str(after_mb))
        res["reason"] = None
        res["signed_today"] = True
    elif not usable:
        res["status"] = "error"
        res["reason"] = "signin_waf_blocked"
        res["signed_today"] = False
        res["hint"] = (
            "所有签到端点都被 WAF 拦截（返回 HTML 页面而非 JSON），请求没有到达业务层。"
            "已实测 X-CSRF-TOKEN 头是必需的（缺失会 403），请确认 Cookie 含 ctoken。"
            "当前累计签到奖励：%s（与 App 显示一致，可据此核对）。"
            % mb_str(after_mb)
        )
    else:
        # 端点通过认证但累计值没变：今天已签到过，或该端点不承载签到
        res["status"] = "unknown"
        res["reason"] = "no_reward_change"
        res["signed_today"] = None
        prev_delta = res.get("sign_reward_prev_delta_mb")
        compare = ""
        if isinstance(prev_delta, (int, float)):
            compare = "（较上次运行 %s：%+g MB）" % (prev_date or "未知", prev_delta)
        res["hint"] = (
            "签到端点认证通过（HTTP 200 + JSON），但累计签到奖励未变化：%s%s。"
            "最常见原因：今日已经签到过了 —— 已签到状态下接口返回 code=0 + 空 data 属正常行为。"
            "请在「今天还没签到」时运行一次以验证：若那时 data 出现奖励字段，说明签到功能正常。"
            % (mb_str(after_mb), compare)
        )
    return res


def main():
    parser = argparse.ArgumentParser(description="夸克网盘自动签到")
    parser.add_argument("--cookie", help="Cookie（也可用 QUARK_COOKIE）")
    parser.add_argument("--ua", help="pc / mobile，或完整 UA（也可用 QUARK_UA）")
    parser.add_argument("--accounts", help="多账号 JSON（也可用 QUARK_ACCOUNTS）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON")
    parser.add_argument("--output", help="把 JSON 写入文件")
    parser.add_argument("--state", default=".quark_state.json",
                        help="跨运行状态文件（记录上次累计签到值）")
    parser.add_argument("--diagnose", action="store_true",
                        help="诊断模式：打印原始响应，不执行签到")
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

    # 诊断模式：只打印原始响应，不执行签到
    if args.diagnose:
        acc = accounts[0]
        call = make_client(acc["cookie"], acc.get("ua") or ua)
        diagnose(call, acc["cookie"])
        return 0

    state = load_state(args.state)
    results = []
    for idx, acc in enumerate(accounts):
        acc_ua = acc.get("ua") or ua
        call = make_client(acc["cookie"], acc_ua)
        skey = acc.get("name") or ("acc%d" % idx)
        r = do_signin(call, acc["cookie"], state=state, state_key=skey)
        r["account_index"] = idx
        if acc.get("name"):
            r.setdefault("nickname", acc["name"])
        results.append(r)
        # 记录本次累计值，供下次运行对比
        if r.get("sign_cumulative_mb") is not None:
            state[skey] = {
                "date": r.get("today") or r.get("date", "")[:10],
                "sign_reward_mb": r.get("sign_cumulative_mb"),
                "nickname": r.get("nickname", ""),
            }
    if state:
        state["_updated"] = bj_now()
        save_state(args.state, state)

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
    L.append("=" * 62)
    L.append("夸克网盘签到结果  %s" % result.get("date", ""))
    L.append("=" * 62)

    for acc in result.get("accounts", []):
        idx = acc.get("account_index", 0)
        nick = acc.get("nickname") or "（未获取）"
        L.append("")
        L.append("【账号 %s】%s" % (idx, nick))

        # 空间信息（与 App 单位一致）
        if acc.get("total_human") and acc.get("total_human") != "0":
            L.append("  总空间　　　：%s" % acc["total_human"])
        if acc.get("used_human") and acc.get("used_human") != "0":
            L.append("  已用空间　　：%s" % acc["used_human"])

        # 签到累计奖励（这是 App 里「累计获得 XXXXMB」那个数）
        cum = acc.get("sign_cumulative_mb")
        if cum is not None:
            L.append("  累计签到奖励：%s   ← App「累计获得」同口径" % mb_str(cum))
        before_mb = acc.get("sign_reward_before_mb")
        after_mb = acc.get("sign_reward_after_mb")
        if before_mb is not None and after_mb is not None and before_mb != after_mb:
            L.append("  签到前后　　：%s → %s" % (mb_str(before_mb), mb_str(after_mb)))
        prev_delta = acc.get("sign_reward_prev_delta_mb")
        if isinstance(prev_delta, (int, float)):
            L.append("  较上次运行　：%+g MB（上次 %s）" % (
                prev_delta, acc.get("sign_reward_prev_date") or "未知"))

        status = acc.get("status")
        if status == "ok":
            L.append("  状态　　　　：✅ 签到成功")
            L.append("  本次获得　　：%s" % mb_str(acc.get("sign_delta_mb")))
            if acc.get("message"):
                L.append("  说明　　　　：%s" % acc["message"])
        elif status == "error":
            L.append("  状态　　　　：❌ 失败")
            L.append("  原因　　　　：%s" % (acc.get("hint") or acc.get("reason")))
        else:
            L.append("  状态　　　　：⚠️ 未确认（累计值未变化）")
            if acc.get("hint"):
                L.append("  说明　　　　：%s" % acc["hint"])

        # 端点尝试情况
        attempts = acc.get("sign_attempts") or []
        if attempts:
            L.append("  端点尝试　　：")
            for a in attempts:
                L.append("    - %-30s HTTP %-4s %s" % (
                    a.get("name", "")[:30], a.get("http"), a.get("result", "")))

    L.append("")
    L.append("整体状态：%s" % result.get("status", "未知"))
    L.append("=" * 62)
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())
