#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘签到接口探测器（零依赖，仅标准库）
用途：用真实 Cookie 在本机横向探测多个候选端点/参数/方法组合，
      打印每个组合的 HTTP 状态、Content-Type、响应体前若干字节，
      用于定位当前有效期签到接口。

用法：
  py -3 quark_probe.py --cookie "完整Cookie"
  py -3 quark_probe.py --cookie-file cookie.txt
  py -3 quark_probe.py --cookie "..." --full        # 打印完整响应体
  py -3 quark_probe.py --cookie "..." --mobile      # 用移动端 UA 再跑一遍
"""
import argparse
import json
import os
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

QS = "?pr=ucpro&fr=pc&uc_param_str="
QS_M = "?pr=ucpro&fr=android&uc_param_str="


def extract_csrf_token(cookie):
    m = re.search(r"(?:^|;\s*)ctoken=([^;\s]+)", cookie or "")
    return m.group(1) if m else ""


def build_headers(cookie, ua, referer="https://pan.quark.cn/", with_csrf=True):
    h = {
        "Cookie": cookie,
        "User-Agent": ua,
        "Origin": "https://pan.quark.cn",
        "Referer": referer,
        "Content-Type": "application/json",
    }
    tok = extract_csrf_token(cookie)
    if with_csrf and tok:
        h["X-CSRF-TOKEN"] = tok
    return h


# (名称, 方法, URL, body, 额外头覆盖)
CANDIDATES = [
    # ---- pan.quark.cn 经典端点 ----
    ("pan signin (原始青龙写法)", "POST", "https://pan.quark.cn/growth/signin", b"{}", {}),
    ("pan signin + qs", "POST", "https://pan.quark.cn/growth/signin" + QS, b"{}", {}),
    ("pan signin + sign_cyclic", "POST", "https://pan.quark.cn/growth/signin" + QS, b'{"sign_cyclic":true}', {}),
    ("pan signin GET", "GET", "https://pan.quark.cn/growth/signin" + QS, None, {}),
    ("pan bonus", "POST", "https://pan.quark.cn/growth/signin/bonus" + QS, b"{}", {}),
    ("pan growth info", "GET", "https://pan.quark.cn/growth/info" + QS, None, {}),
    ("pan growth task list", "GET", "https://pan.quark.cn/growth/task/list" + QS, None, {}),

    # ---- /1/clouddrive/capacity/growth 系列（多域名）----
    ("drive-m info pc", "GET", "https://drive-m.quark.cn/1/clouddrive/capacity/growth/info" + QS, None, {}),
    ("drive-m sign pc", "POST", "https://drive-m.quark.cn/1/clouddrive/capacity/growth/sign" + QS, b'{"sign_cyclic":true}', {}),
    ("drive-pc info pc", "GET", "https://drive-pc.quark.cn/1/clouddrive/capacity/growth/info" + QS, None, {}),
    ("drive-pc sign pc", "POST", "https://drive-pc.quark.cn/1/clouddrive/capacity/growth/sign" + QS, b'{"sign_cyclic":true}', {}),
    ("pan /1/ info pc", "GET", "https://pan.quark.cn/1/clouddrive/capacity/growth/info" + QS, None, {}),
    ("pan /1/ sign pc", "POST", "https://pan.quark.cn/1/clouddrive/capacity/growth/sign" + QS, b'{"sign_cyclic":true}', {}),
    ("drive info pc", "GET", "https://drive.quark.cn/1/clouddrive/capacity/growth/info" + QS, None, {}),

    # ---- 会员/成长相关 ----
    ("pan member info", "GET", "https://pan.quark.cn/account/info" + QS, None, {}),
    ("pan capacity", "GET", "https://pan.quark.cn/1/clouddrive/member/capacity" + QS, None, {}),
]


def do_request(method, url, body, headers, timeout=15):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw, time.time() - t0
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
        return "<HTML %d bytes> %s" % (len(raw), text[:120].replace("\n", " "))
    if full:
        return text
    return text[:limit] + ("..." if len(text) > limit else "")


def judge(status, raw):
    """粗略判断该端点是否可用"""
    if status in (-1,):
        return "网络失败"
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return "?"
    low = text.lstrip().lower()
    if low.startswith("<!doctype") or low.startswith("<html"):
        return "HTML/WAF"
    try:
        obj = json.loads(text)
    except Exception:
        return "非JSON"
    if not isinstance(obj, dict):
        return "JSON非对象"
    code = obj.get("code")
    msg = str(obj.get("message") or obj.get("msg") or "")
    data = obj.get("data")
    if code in (31001,) or "require login" in msg.lower():
        return "未登录(guest)"
    if code in (0, 200) and isinstance(data, dict) and len(data) > 0:
        return "★有数据★"
    if code in (0, 200) and isinstance(data, (list,)) and len(data) > 0:
        return "★有数据★"
    if code in (0, 200):
        return "空壳200"
    return "code=%s %s" % (code, msg[:40])


def main():
    ap = argparse.ArgumentParser(description="夸克签到接口探测器")
    ap.add_argument("--cookie", help="完整 Cookie 字符串")
    ap.add_argument("--cookie-file", help="从文件读取 Cookie（整行）")
    ap.add_argument("--full", action="store_true", help="打印完整响应体")
    ap.add_argument("--mobile", action="store_true", help="额外用移动端 UA 跑一轮")
    ap.add_argument("--only", help="只跑名称包含该关键字的端点")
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
    print("Cookie 长度: %d   ctoken: %s" % (len(cookie), tok[:8] + "..." if tok else "缺失!"))
    print("=" * 78)

    rounds = [("PC-UA", PC_UA)]
    if args.mobile:
        rounds.append(("Mobile-UA", MOBILE_UA))

    results = []
    for rname, ua in rounds:
        print("\n########## %s ##########" % rname)
        for name, method, url, body, extra in CANDIDATES:
            if args.only and args.only.lower() not in name.lower():
                continue
            headers = build_headers(cookie, ua)
            headers.update(extra)
            status, hdrs, raw, cost = do_request(method, url, body, headers)
            ct = hdrs.get("Content-Type") or hdrs.get("content-type") or ""
            verdict = judge(status, raw)
            print("\n--- %s" % name)
            print("    %s %s" % (method, url))
            print("    HTTP %s | %s | %.2fs | %s" % (status, ct.split(";")[0], cost, verdict))
            print("    %s" % preview(raw, full=args.full))
            results.append((rname, name, status, verdict))

    print("\n" + "=" * 78)
    print("汇总（★有数据★ 或 空壳200 值得重点看）")
    print("=" * 78)
    for rname, name, status, verdict in results:
        flag = ""
        if "★" in verdict:
            flag = "  <<< 可用候选"
        elif verdict == "空壳200":
            flag = "  << 需确认"
        print("[%-9s] HTTP %-4s %-30s %s%s" % (rname, status, name, verdict, flag))
    return 0


if __name__ == "__main__":
    sys.exit(main())
