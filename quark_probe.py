#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘签到接口探测器 v3（零依赖，仅标准库）

基于实测结论：
  - pan.quark.cn/account/info  → 200 + 昵称，证明 Cookie 属于 pan 域且有效
  - drive-m / drive-pc / drive → 48 组合全部 401 guest（跨域 Cookie 不被认可）
  - 仅 fr=pc 能拿到 200，但返回 data:{} 空壳

所以本版本重点探测 pan.quark.cn 域下的 growth 接口（青龙原版脚本用的域），
并让「空壳200」也完整显示，不再静默过滤。

用法：
  py -3 quark_probe.py --cookie "完整Cookie"
  py -3 quark_probe.py --cookie "..." --full     # 打印完整响应体
  py -3 quark_probe.py --cookie "..." --sign     # 额外实际 POST 签到
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request

PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; M2102K1AC Build/UKQ1.240624.001) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.7049.79 "
             "Mobile Safari/537.36")

QS_PC = "?pr=ucpro&fr=pc&uc_param_str="
QS_AND = "?pr=ucpro&fr=android&uc_param_str="

# pan 域候选：(名称, 方法, URL, body, 是否可能是签到动作)
PAN_CANDIDATES = [
    ("growth/signin  POST(青龙原版)", "POST", "https://pan.quark.cn/growth/signin", {}, True),
    ("growth/signin  POST+qs+cyclic", "POST", "https://pan.quark.cn/growth/signin" + QS_PC,
     {"sign_cyclic": "True"}, True),
    ("growth/signin  GET", "GET", "https://pan.quark.cn/growth/signin" + QS_PC, None, True),
    ("growth/info    GET", "GET", "https://pan.quark.cn/growth/info" + QS_PC, None, False),
    ("growth/signin/info GET", "GET", "https://pan.quark.cn/growth/signin/info" + QS_PC, None, False),
    ("growth/task/list GET", "GET", "https://pan.quark.cn/growth/task/list?tab=2", None, False),
    ("growth/signin/bonus POST", "POST", "https://pan.quark.cn/growth/signin/bonus" + QS_PC, {}, True),
    ("pan /1/ growth/info GET", "GET",
     "https://pan.quark.cn/1/clouddrive/capacity/growth/info" + QS_PC, None, False),
    ("pan /1/ growth/sign POST", "POST",
     "https://pan.quark.cn/1/clouddrive/capacity/growth/sign" + QS_PC,
     {"sign_cyclic": "True"}, True),
    ("pan /1/ member GET", "GET", "https://pan.quark.cn/1/clouddrive/member" + QS_PC, None, False),
    ("pan account/info GET(基线)", "GET", "https://pan.quark.cn/account/info", None, False),
]


def extract_csrf_token(cookie):
    m = re.search(r"(?:^|;\s*)ctoken=([^;\s]+)", cookie or "")
    return m.group(1) if m else ""


def build_headers(cookie, ua, with_origin=False):
    h = {"Cookie": cookie, "User-Agent": ua, "Content-Type": "application/json"}
    if with_origin:
        h["Origin"] = "https://pan.quark.cn"
        h["Referer"] = "https://pan.quark.cn/"
    tok = extract_csrf_token(cookie)
    if tok:
        h["X-CSRF-TOKEN"] = tok
    return h


def do_request(method, url, body, headers, timeout=20):
    payload = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(), time.time() - t0
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        return e.code, dict(e.headers or {}), raw, time.time() - t0
    except Exception as e:
        return -1, {}, ("request_failed: %s" % e).encode("utf-8"), time.time() - t0


def preview(raw, full=False, limit=400):
    if not raw:
        return "<empty>"
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return "<binary %d bytes>" % len(raw)
    low = text.lstrip().lower()
    if low.startswith("<!doctype") or low.startswith("<html"):
        return "<HTML %d bytes>" % len(raw)
    if full:
        return text
    return text[:limit] + ("..." if len(text) > limit else "")


def judge(status, raw):
    """返回 (判定, 解析后的obj)"""
    if status == -1:
        return "网络失败", None
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return "?", None
    low = text.lstrip().lower()
    if low.startswith("<!doctype") or low.startswith("<html"):
        return "HTML/WAF", None
    try:
        obj = json.loads(text)
    except Exception:
        return "非JSON", None
    if not isinstance(obj, dict):
        return "JSON非对象", obj

    code = obj.get("code")
    msg = str(obj.get("message") or obj.get("msg") or "")
    data = obj.get("data")
    low_msg = msg.lower()

    if code in (31001,) or "require login" in low_msg:
        return "未登录(guest)", obj
    if isinstance(obj.get("success"), bool) and obj["success"] is False:
        return "失败: %s" % (msg[:40] or "success=false"), obj

    has_body = (isinstance(data, dict) and len(data) > 0) or (isinstance(data, list) and len(data) > 0)
    if has_body:
        keys = list(data.keys())[:8] if isinstance(data, dict) else ["<list %d>" % len(data)]
        joined = " ".join(keys).lower()
        if "cap_sign" in joined or "sign_daily" in joined or "reward" in joined or "cyclic" in joined:
            return "★★含签到数据★★ keys=%s" % keys, obj
        return "★有数据★ keys=%s" % keys, obj

    if code in (0, 200, "OK"):
        return "空壳200 data={}", obj
    return "code=%s %s" % (code, msg[:40]), obj


def run_suite(cookie, ua, ua_name, with_origin, full):
    print("\n" + "=" * 78)
    print("pan.quark.cn 域探测 | %s | %s" % (ua_name, "带Origin+Referer" if with_origin else "不带Origin"))
    print("=" * 78)
    hits = []
    for name, method, url, body, is_sign in PAN_CANDIDATES:
        status, hdrs, raw, cost = do_request(
            method, url, body, build_headers(cookie, ua, with_origin))
        verdict, obj = judge(status, raw)
        mark = ""
        if "★" in verdict:
            mark = "  <<< 可用候选"
            hits.append((name, method, url, body, obj))
        print("\n--- %s%s" % (name, mark))
        print("    %s %s" % (method, url))
        print("    HTTP %s | %.2fs | %s" % (status, cost, verdict))
        print("    %s" % preview(raw, full=full or "★" in verdict, limit=700))
        time.sleep(0.4)
    return hits


def main():
    ap = argparse.ArgumentParser(description="夸克签到接口探测器 v3（pan 域优先）")
    ap.add_argument("--cookie", help="完整 Cookie 字符串")
    ap.add_argument("--cookie-file", help="从文件读取 Cookie")
    ap.add_argument("--full", action="store_true", help="打印完整响应体")
    ap.add_argument("--sign", action="store_true", help="对命中组合再补一次签到确认")
    args = ap.parse_args()

    cookie = (args.cookie or "").strip()
    if not cookie and args.cookie_file:
        with open(args.cookie_file, "r", encoding="utf-8", errors="replace") as f:
            cookie = f.read().strip()
    if not cookie:
        print("缺少 Cookie。用法：py -3 quark_probe.py --cookie \"...\"")
        return 2

    tok = extract_csrf_token(cookie)
    print("=" * 78)
    print("Cookie 长度: %d   ctoken: %s" % (len(cookie), (tok[:8] + "...") if tok else "缺失!"))
    print("说明：drive-* 域用此 Cookie 一律 401（跨域），故本版聚焦 pan.quark.cn")
    print("=" * 78)

    all_hits = []
    # pan 域可能偏好 PC UA；Origin 头部分接口必需，故两种都测
    all_hits += run_suite(cookie, PC_UA, "PC-UA", with_origin=True, full=args.full)
    all_hits += run_suite(cookie, PC_UA, "PC-UA", with_origin=False, full=args.full)
    all_hits += run_suite(cookie, MOBILE_UA, "Mobile-UA", with_origin=True, full=args.full)

    print("\n" + "=" * 78)
    print("结论")
    print("=" * 78)
    if all_hits:
        seen = set()
        print("找到能返回业务数据的端点：")
        for name, method, url, body, obj in all_hits:
            key = (method, url)
            if key in seen:
                continue
            seen.add(key)
            print("  ★ %s %s" % (method, url))
            print("    (%s)" % name)
    else:
        print("pan 域 growth 候选全部为空壳或失败。")
        print("说明签到入口已不在公开 HTTP API，可能只在 App 内以私有签名参数调用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
