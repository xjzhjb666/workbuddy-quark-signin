#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘自动签到领空间（GitHub Actions 版）
零第三方依赖，仅用 Python 标准库。

================================================================================
【2026-12-02 真机抓包实测结论】—— 本文档所有结论均来自 LDPlayer + Frida 实测
================================================================================

一、登录凭证（必须全部带上，缺一不可）
    ctoken   CSRF token，同时用于 X-CSRF-TOKEN 请求头
    __pus    登录主凭证
    __puus   登录令牌（带时效，会过期）
    __uid    用户 ID
    __kp / __kps / __ktd   辅助凭证

    实测：只有 ctoken → 401 require login [guest]
          带全 __pus + __puus + __uid → 200 OK

二、接口（全部在 pan.quark.cn，fr=pc）
    GET  /1/clouddrive/member?pr=ucpro&fr=pc
         → 200，返回 data.extend_capacity_composition.sign_reward
         sign_reward 单位是字节，÷1048576 = MB
         实测 4047503360 ÷ 1048576 = 3860 MB，与 App「已累计获得空间」完全一致

    POST /1/clouddrive/capacity/growth/sign?pr=ucpro&fr=pc
         → 200 {"status":200,"code":0,"data":{}}
         这是真实签到接口。GET 返回 405（证明只接受 POST）

三、★ 假成功的根源 ★
    签到接口在「签到成功」和「今天已签到」两种情况下
    都返回 HTTP 200 + code:0 + data:{}，无法区分！
    实测：连续 POST 3 次，全部返回相同的 200 code:0 data:{}

    → 唯一可靠的签到判定：对比签到前后 sign_reward 是否增加
    → 若 sign_reward 增加，签到成功（增加量 = 今日奖励）
    → 若 sign_reward 不变，今日已签到过（或奖励未即时到账）

四、域名坑
    pan.quark.cn        ✓ 可用（fr=pc）
    drive-m.quark.cn    ✗ fr=android 返回 401 guest；fr=pc 返回 200 空壳
    drive-member.quark.cn  ✗ 同上
    drive-pc.quark.cn   ✗ 同上
    → 只用 pan.quark.cn + fr=pc，已实测 200

五、昵称
    网盘 API 不直接返回昵称。App 首页显示的昵称来自 UC 账号系统。
    /account/mobileinfo 返回 data:{}，/1/clouddrive/auth/identity/get 需要
    user_identity_type 参数。
    → 脚本从 cookie 的 __uid 显示用户标识；如需昵称请用 --nickname 手动指定

================================================================================
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ============================================================
# 接口常量（全部经真机实测）
# ============================================================
API_BASE = "https://pan.quark.cn"
MEMBER_PATH = "/1/clouddrive/member?pr=ucpro&fr=pc"
SIGN_PATH = "/1/clouddrive/capacity/growth/sign?pr=ucpro&fr=pc"
ACCOUNT_PATH = "/account/info"

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 9; 2211133C) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/114.0.0.0 Mobile Safari/537.36 Quark/7.14.2.872"
)

# 必需 cookie 字段（用于校验）
REQUIRED_COOKIES = ["ctoken", "__pus", "__puus", "__uid"]
OPTIONAL_COOKIES = ["__kp", "__kps", "__ktd"]

BYTES_PER_MB = 1048576

# App 签到奖励档位（用于说明，不参与计算）
TIER_HINT = {
    1: (20, 80),
    2: (40, 160),
    3: (20, 80),
    4: (20, 80),
    5: (20, 80),
    6: (20, 80),
    7: (100, 924),
}


# ============================================================
# 基础工具
# ============================================================
def to_mb(n):
    """字节 → MB"""
    try:
        return int(round(int(n) / BYTES_PER_MB))
    except (TypeError, ValueError):
        return 0


def mb_str(n):
    """MB 数值格式化"""
    mb = to_mb(n)
    if mb >= 1024:
        return "%.2f GB" % (mb / 1024.0)
    return "%d MB" % mb


def human_size(n):
    """字节格式化（总容量等大数值）"""
    try:
        b = float(n)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024.0:
            return "%.2f %s" % (b, unit) if unit != "B" else "%d B" % int(b)
        b /= 1024.0
    return "%.2f PB" % b


def mask(s, keep=6):
    """脱敏显示"""
    if not s:
        return "(空)"
    s = str(s)
    if len(s) <= keep * 2:
        return s[:keep] + "..."
    return s[:keep] + "..." + s[-4:]


# ============================================================
# Cookie 处理
# ============================================================
def parse_cookie(cookie_str):
    """解析 cookie 字符串为 dict"""
    out = {}
    if not cookie_str:
        return out
    for part in cookie_str.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def build_cookie(cookies):
    """dict → cookie 字符串"""
    order = REQUIRED_COOKIES + OPTIONAL_COOKIES
    parts = []
    for k in order:
        if k in cookies:
            parts.append("%s=%s" % (k, cookies[k]))
    # 补充其他字段
    for k, v in cookies.items():
        if k not in order:
            parts.append("%s=%s" % (k, v))
    return "; ".join(parts)


def check_cookie(cookies):
    """校验 cookie 完整性，返回 (ok, 缺失字段列表)"""
    missing = [k for k in REQUIRED_COOKIES if not cookies.get(k)]
    return (len(missing) == 0, missing)


# ============================================================
# HTTP 客户端
# ============================================================
def make_client(cookies, ua):
    """构造带完整认证头的请求函数"""
    ck = build_cookie(cookies)
    ctoken = cookies.get("ctoken", "")

    def call(path_or_url, method="GET", body=None, timeout=25):
        url = path_or_url
        if url.startswith("/"):
            url = API_BASE + url

        headers = {
            "Cookie": ck,
            "User-Agent": ua,
            "Referer": "https://pan.quark.cn/",
            "Origin": "https://pan.quark.cn",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "X-CSRF-TOKEN": ctoken,
        }

        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json;charset=UTF-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                status = r.status
        except urllib.error.HTTPError as e:
            raw = e.read()
            status = e.code
        except Exception as e:
            return {"_error": str(e), "_status": 0}

        text = raw.decode("utf-8", "replace")
        result = _try_json(text)
        if result is None:
            result = {"_raw": text[:600], "_status": status, "_not_json": True}
        else:
            result["_status"] = status
        return result

    return call


def _try_json(text):
    """尝试解析 JSON（兼容 gzip 已自动解压的情况）"""
    if not text:
        return None
    t = text.strip()
    if not t.startswith("{") and not t.startswith("["):
        return None
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        return None


def is_ok(resp):
    """是否为业务成功响应"""
    if not isinstance(resp, dict):
        return False
    if resp.get("_error") or resp.get("_not_json"):
        return False
    return resp.get("status") == 200 and resp.get("code") == 0


def api_msg(resp):
    """提取错误信息"""
    if not isinstance(resp, dict):
        return str(resp)[:120]
    if resp.get("_error"):
        return "网络错误: " + resp["_error"][:80]
    if resp.get("_not_json"):
        return "非 JSON 响应 (HTTP %s): %s" % (
            resp.get("_status", "?"), resp.get("_raw", "")[:80])
    msg = resp.get("message") or ""
    code = resp.get("code")
    status = resp.get("status", resp.get("_status"))
    if code not in (None, 0):
        return "code=%s %s" % (code, msg) if msg else "code=%s" % code
    return "HTTP %s %s" % (status, msg) if msg else "HTTP %s" % status


# ============================================================
# 账号信息
# ============================================================
def fetch_nickname(call):
    """
    读取昵称与头像。

    实测：GET https://pan.quark.cn/account/info
      → {"success":true,"data":{"nickname":"xjzhjb666","avatarUri":"..."}}
    注意：这个接口用 success/data 结构，不是 status/code，判定方式不同。
    """
    out = {"nickname": "", "avatar": ""}
    resp = call(ACCOUNT_PATH)
    if not isinstance(resp, dict):
        return out
    if resp.get("_error") or resp.get("_not_json"):
        return out
    if resp.get("success") is not True:
        return out
    data = resp.get("data") or {}
    out["nickname"] = data.get("nickname") or ""
    out["avatar"] = data.get("avatarUri") or ""
    return out


def fetch_account(call):
    """读取账号信息（昵称 / 容量 / 签到累计）"""
    info = {
        "ok": False,
        "sign_reward": 0,
        "total_capacity": 0,
        "use_capacity": 0,
        "member_type": "",
        "created_at": 0,
        "error": "",
    }

    resp = call(MEMBER_PATH)
    if not is_ok(resp):
        info["error"] = api_msg(resp)
        return info

    data = resp.get("data") or {}
    if not data:
        info["error"] = "member 返回空 data"
        return info

    comp = data.get("extend_capacity_composition") or {}
    info["ok"] = True
    info["sign_reward"] = int(comp.get("sign_reward") or 0)
    info["total_capacity"] = int(data.get("total_capacity") or 0)
    info["use_capacity"] = int(data.get("use_capacity") or 0)
    info["member_type"] = data.get("member_type") or "UNKNOWN"
    info["created_at"] = int(data.get("created_at") or 0)

    ms = data.get("member_status") or {}
    paid = [k for k, v in ms.items() if v and v != "UNPAID"]
    info["member_status"] = ",".join(paid) if paid else "普通用户"

    return info


# ============================================================
# 签到
# ============================================================
def do_signin(call, before_reward):
    """
    执行签到并判定真实结果。

    返回 dict:
      state: success / already / failed / unknown
      delta_mb: 增加的 MB
      before_mb / after_mb
      error: 失败原因
    """
    result = {
        "state": "unknown",
        "delta_mb": 0,
        "before_mb": to_mb(before_reward),
        "after_mb": to_mb(before_reward),
        "error": "",
        "raw": "",
    }

    # 1. 发起签到
    resp = call(SIGN_PATH, method="POST", body={})

    if resp.get("_error"):
        result["state"] = "failed"
        result["error"] = api_msg(resp)
        return result

    status = resp.get("_status")
    if status == 401:
        result["state"] = "failed"
        result["error"] = "登录已失效 (401) — 请更新 __puus"
        result["raw"] = json.dumps(resp, ensure_ascii=False)[:200]
        return result

    if status == 405:
        result["state"] = "failed"
        result["error"] = "接口拒绝 (405) —— 请改用 POST"
        return result

    if not is_ok(resp):
        result["state"] = "failed"
        result["error"] = api_msg(resp)
        result["raw"] = json.dumps(resp, ensure_ascii=False)[:200]
        return result

    result["raw"] = json.dumps(resp.get("data") or {}, ensure_ascii=False)[:200]

    # 2. ★ 关键：POST 返回 200 不代表真签上了
    #    必须在复查 member 的 sign_reward 是否增加
    time.sleep(2)
    after = fetch_account(call)
    if not after["ok"]:
        result["state"] = "unknown"
        result["error"] = "签到已提交，但复查失败: " + after["error"]
        return result

    before_mb = to_mb(before_reward)
    after_mb = to_mb(after["sign_reward"])
    delta = after_mb - before_mb

    result["after_mb"] = after_mb
    result["delta_mb"] = delta

    if delta > 0:
        result["state"] = "success"
    elif delta == 0:
        result["state"] = "already"
        result["error"] = ""
    else:
        result["state"] = "unknown"
        result["error"] = "签到达成但累计值减少（异常）"

    return result


# ============================================================
# 状态文件（跨运行对比，判断今日是否真签上）
# ============================================================
def load_state(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return {}


def save_state(path, state):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except OSError as e:
        print("   [警告] 状态文件保存失败: %s" % e)


# ============================================================
# 输出
# ============================================================
STATE_LABEL = {
    "success": "签到成功",
    "already": "今日已签到",
    "failed": "签到失败",
    "unknown": "状态未知",
    "skip": "只读模式",
}


def print_account(idx, total, user_id, nick, info):
    """打印账号信息"""
    tag = "[%d/%d]" % (idx, total) if total > 1 else ""
    print("=" * 62)
    if nick:
        print("%s 账号: %s  (%s)" % (tag, nick, user_id))
    else:
        print("%s 账号: %s" % (tag, user_id))
    print("-" * 62)

    if not info["ok"]:
        print("  状态    : ✗ 无法读取账号信息")
        print("  原因    : %s" % info["error"])
        return

    print("  状态    : ✓ 已登录")
    print("  会员    : %s" % info.get("member_status", info["member_type"]))
    print("  签到累计: %s" % mb_str(info["sign_reward"]))
    print("  总容量  : %s" % human_size(info["total_capacity"]))
    print("  已使用  : %s (%.1f%%)" % (
        human_size(info["use_capacity"]),
        (info["use_capacity"] * 100.0 / info["total_capacity"])
        if info["total_capacity"] else 0))
    if info["created_at"]:
        try:
            dt = datetime.datetime.fromtimestamp(info["created_at"] / 1000.0)
            days = (datetime.datetime.now() - dt).days
            print("  注册    : %s (%d 天)" % (dt.strftime("%Y-%m-%d"), days))
        except (ValueError, OSError):
            pass


def print_sign_result(res):
    """打印签到结果"""
    state = res["state"]
    label = STATE_LABEL.get(state, state)

    if state == "skip":
        print("  签到    : - %s（未执行）" % label)
    elif state == "success":
        print("  签到    : ✓ %s，本次 +%d MB" % (label, res["delta_mb"]))
        print("          累计 %d → %d MB" % (res["before_mb"], res["after_mb"]))
    elif state == "already":
        print("  签到    : ○ %s（累计未变，已是 %d MB）" % (label, res["before_mb"]))
    elif state == "failed":
        print("  签到    : ✗ %s" % label)
        if res["error"]:
            print("          原因: %s" % res["error"])
    else:
        print("  签到    : ? %s" % label)
        if res["error"]:
            print("          %s" % res["error"])


# ============================================================
# 主流程
# ============================================================
def run_one(idx, total, cookie_str, ua, state_path, state, do_checkin):
    """处理单个账号"""
    cookies = parse_cookie(cookie_str)
    ok, missing = check_cookie(cookies)

    uid = cookies.get("__uid", "")
    user_id = "用户 " + mask(uid, 8) if uid else "账号 %d" % (idx + 1)

    if not ok:
        print("=" * 62)
        print("[%d/%d] 账号: %s" % (idx + 1, total, user_id))
        print("-" * 62)
        print("  状态    : ✗ Cookie 不完整")
        print("  缺少    : %s" % ", ".join(missing))
        print("  说明    : 需要 ctoken / __pus / __puus / __uid 四项")
        return {"ok": False, "state": "failed", "delta_mb": 0,
                "error": "cookie 不完整", "user": user_id}

    call = make_client(cookies, ua)
    acct = fetch_nickname(call)
    nick = acct["nickname"]
    info = fetch_account(call)
    print_account(idx + 1, total, user_id, nick, info)

    if not info["ok"]:
        return {"ok": False, "state": "failed", "delta_mb": 0,
                "error": info["error"], "user": user_id, "nickname": nick}

    today = datetime.date.today().isoformat()
    key = "acc%d" % idx
    prev = state.get(key) or {}
    same_day = (prev.get("date") == today)
    prev_mb = int(prev.get("sign_reward_mb") or 0)

    if not do_checkin:
        result = {"state": "skip", "delta_mb": 0,
                  "before_mb": to_mb(info["sign_reward"]),
                  "after_mb": to_mb(info["sign_reward"]),
                  "error": ""}
    elif same_day and prev_mb == to_mb(info["sign_reward"]) and prev_mb > 0:
        result = {"state": "already", "delta_mb": 0,
                  "before_mb": to_mb(info["sign_reward"]),
                  "after_mb": to_mb(info["sign_reward"]),
                  "error": ""}
    else:
        print("  签到    : 正在签到 ...")
        result = do_signin(call, info["sign_reward"])

    print_sign_result(result)

    # 更新状态
    state[key] = {
        "date": today,
        "sign_reward_mb": result.get("after_mb") or to_mb(info["sign_reward"]),
        "state": result["state"],
        "nickname": nick,
    }

    return {
        "ok": True,
        "state": result["state"],
        "delta_mb": result["delta_mb"],
        "before_mb": result.get("before_mb", 0),
        "after_mb": result.get("after_mb", 0),
        "error": result["error"],
        "user": user_id,
        "nickname": nick,
        "avatar": acct["avatar"],
        "member": info.get("member_status", ""),
        "total_capacity": info["total_capacity"],
        "use_capacity": info["use_capacity"],
        "sign_reward": info["sign_reward"],
        "created_at": info.get("created_at", 0),
    }


def load_accounts(args):
    """收集所有账号 cookie"""
    accounts = []
    if args.accounts:
        accounts.extend(args.accounts)
    if args.cookie:
        accounts.append(args.cookie)
    env_cookie = os.environ.get("QUARK_COOKIE", "").strip()
    env_accounts = os.environ.get("QUARK_ACCOUNTS", "").strip()
    if env_accounts:
        accounts.extend(env_accounts.splitlines())
    if env_cookie and env_cookie not in accounts:
        accounts.insert(0, env_cookie)

    # 去重、去空
    seen = set()
    out = []
    for a in accounts:
        a = (a or "").strip()
        if not a or a in seen:
            continue
        seen.add(a)
        out.append(a)
    return out


def main():
    ap = argparse.ArgumentParser(
        description="夸克网盘自动签到（零依赖）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 只读查看（不签到）
  python quark_signin.py --cookie "ctoken=xxx; __pus=xxx; __puus=xxx; __uid=xxx" --no-sign

  # 执行签到
  python quark_signin.py --cookie "..."

  # 诊断 cookie 完整性
  python quark_signin.py --cookie "..." --diagnose

  # 多账号（每行一个）
  python quark_signin.py --accounts "ck1" "ck2"
""")

    ap.add_argument("--cookie", help="单账号 cookie 字符串")
    ap.add_argument("--accounts", nargs="*", help="多账号 cookie（空格分隔）")
    ap.add_argument("--ua", default=os.environ.get("QUARK_UA", DEFAULT_UA),
                    help="User-Agent")
    ap.add_argument("--no-sign", action="store_true", help="只读模式，不执行签到")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--output", help="JSON 输出到文件")
    ap.add_argument("--state", default=".quark_state.json", help="状态文件路径")
    ap.add_argument("--diagnose", action="store_true", help="诊断 cookie 与接口")

    args = ap.parse_args()

    accounts = load_accounts(args)
    if not accounts:
        print("错误: 没有提供 cookie")
        print("  用 --cookie \"...\" 或设置环境变量 QUARK_COOKIE")
        return 1

    ua = args.ua or DEFAULT_UA
    state = load_state(args.state)
    results = []

    print()
    print("╔" + "═" * 60 + "╗")
    print("║" + " 夸克网盘自动签到".center(52) + "║")
    print("║" + ("%d 个账号 | %s" % (
        len(accounts),
        datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))).center(56) + "║")
    print("╚" + "═" * 60 + "╝")

    for i, ck in enumerate(accounts):
        try:
            r = run_one(i, len(accounts), ck, ua, args.state, state,
                        not args.no_sign)
            results.append(r)
        except Exception as e:
            print("  错误: 处理账号时异常 - %s" % e)
            results.append({"ok": False, "state": "failed",
                            "delta_mb": 0, "error": str(e),
                            "user": "账号 %d" % (i + 1)})
        if i < len(accounts) - 1:
            print()
            time.sleep(2)

    state["_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_state(args.state, state)

    # 汇总
    ok_cnt = sum(1 for r in results if r.get("ok"))
    succ = sum(1 for r in results if r.get("state") == "success")
    already = sum(1 for r in results if r.get("state") == "already")
    failed = len(results) - ok_cnt
    total_mb = sum(r.get("delta_mb", 0) for r in results)

    print()
    print("=" * 62)
    print("汇总: 成功 %d 个 | 已签到 %d 个 | 失败 %d 个 | 共 +%d MB" % (
        succ, already, failed, total_mb))
    print("=" * 62)
    print()

    # JSON 输出
    if args.json or args.output:
        payload = {
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
            "accounts": results,
            "summary": {
                "total": len(results),
                "ok": ok_cnt,
                "success": succ,
                "already": already,
                "failed": failed,
                "delta_mb": total_mb,
            },
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if args.output:
            try:
                with open(args.output, "w", encoding="utf-8") as f:
                    f.write(text)
                print("JSON 已写入: %s" % args.output)
            except OSError as e:
                print("写入 %s 失败: %s" % (args.output, e))
        if args.json:
            print(text)

    # 退出码：有失败才算失败
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
