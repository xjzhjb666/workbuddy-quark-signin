#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克签到接口探测 v4 —— 聚焦 App 发现的域名与版本号

已知结论（前几轮实测）：
  ✓ drive-member.quark.cn 用真 Cookie 认证通过（200）
  ✗ /1/clouddrive/capacity/growth/{info,sign} 全部返回空壳 data:{}
     —— 试过 5 种 body 变体、2 个域名，无一例外，判定为废弃接口
  ✓ /1/clouddrive/member 有完整数据（总容量、签到累计 sign_reward）

新线索（来自 App 抓包）：
  - member-club.quark.cn        （App 实际连接，路径未知）
  - dw-data-channel.quark.cn    （数据通道）
  - App 版本 ver=9.6.1.3110
  - flag=67108864

本脚本测试这些新域名的各种路径，并加入真实 App UA。
"""
import argparse
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.request

APP_VER = "9.6.1.3110"

# 真实夸克 App UA（带版本号，用于绕过 WAF）
APP_UA = ("Mozilla/5.0 (Linux; Android 13; M2101K6G Build/TKQ1.220829.002; wv) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 "
          "Mobile Safari/537.36 quark/%s" % APP_VER)

QS = "?pr=ucpro&fr=pc&uc_param_str="
QS_APP = "?pr=ucpro&fr=android&uc_param_str="

# 候选：(域名, 路径, 方法, body)
CANDIDATES = [
    # ---- member-club（抓包新发现）----
    ("member-club", "https://member-club.quark.cn/", "GET", None),
    ("member-club", "https://member-club.quark.cn/growth/sign" + QS, "POST", {"sign_cyclic": "True"}),
    ("member-club", "https://member-club.quark.cn/growth/signin" + QS, "POST", {"sign_cyclic": "True"}),
    ("member-club", "https://member-club.quark.cn/1/clouddrive/capacity/growth/sign" + QS,
     "POST", {"sign_cyclic": "True"}),
    ("member-club", "https://member-club.quark.cn/api/growth/signin", "POST", {"sign_cyclic": "True"}),
    ("member-club", "https://member-club.quark.cn/sign/signin", "POST", {"sign_cyclic": "True"}),

    # ---- act 域名 /api/ 路径（H5 活动页常用）----
    ("act", "https://act.quark.cn/api/growth/signin", "POST", {"sign_cyclic": "True"}),
    ("act", "https://act.quark.cn/api/signin", "POST", {}),
    ("act", "https://act.quark.cn/api/activity/sign", "POST", {}),

    # ---- pan /api/ 路径 ----
    ("pan", "https://pan.quark.cn/api/growth/signin", "POST", {"sign_cyclic": "True"}),
    ("pan", "https://pan.quark.cn/api/growth/info", "GET", None),

    # ---- drive-member /growth 短路径（不带 /1/clouddrive）----
    ("drive-member", "https://drive-member.quark.cn/growth/signin" + QS, "POST",
     {"sign_cyclic": "True"}),
    ("drive-member", "https://drive-member.quark.cn/growth/info" + QS, "GET", None),
    ("drive-member", "https://drive-member.quark.cn/capacity/growth/sign" + QS, "POST",
     {"sign_cyclic": "True"}),

    # ---- drive-member App 渠道参数 ----
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/capacity/growth/sign" + QS_APP,
     "POST", {"sign_cyclic": "True"}),
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/capacity/growth/info" + QS_APP,
     "GET", None),

    # ---- 签到记录/明细（换个思路：读历史记录）----
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/capacity/growth/award/list" + QS,
     "GET", None),
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/capacity/growth/sign/history" + QS,
     "GET", None),
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/reward/growth/list" + QS,
     "GET", None),
    ("drive-member", "https://drive-member.quark.cn/1/clouddrive/growth/sign" + QS,
     "POST", {"sign_cyclic": "True"}),
]


def extract_csrf(cookie):
    m = re.search(r"(?:^|;\s*)ctoken=([^;\s]+)", cookie or "")
    return m.group(1) if m else ""


def build_headers(cookie, ua):
    h = {
        "Cookie": cookie,
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
        "Content-Type": "application/json",
        "Referer": "https://pan.quark.cn/",
        "Origin": "https://pan.quark.cn",
    }
    tok = extract_csrf(cookie)
    if tok:
        h["X-CSRF-TOKEN"] = tok
    return h


def do(method, url, cookie, body=None, ua=APP_UA, timeout=25):
    headers = build_headers(cookie, ua)
    data = json.dumps(body).encode() if body is not None else None
    t0 = time.time()
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        code = e.code
    except Exception as e:
        return -1, "EXC:%s" % type(e).__name__, time.time() - t0
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    try:
        return code, json.loads(raw.decode("utf-8", "replace")), time.time() - t0
    except Exception:
        return code, raw.decode("utf-8", "replace")[:200], time.time() - t0


def verdict(code, obj):
    if code == -1:
        return "NET_FAIL"
    if code == 401:
        return "401未登录"
    if code == 404:
        return "404不存在"
    if code == 405:
        return "405方法不对"
    if code == 403:
        return "403拒绝"
    if not isinstance(obj, dict):
        t = str(obj)
        if t.lstrip().lower().startswith(("<", "<!")):
            return "HTML拦截"
        return "非JSON: " + t[:60]
    msg = str(obj.get("message") or obj.get("msg") or "")
    d = obj.get("data")
    if "require login" in msg.lower():
        return "401未登录"
    if isinstance(d, dict) and d:
        return "★有数据★ " + str(list(d.keys())[:8])
    if isinstance(d, list) and d:
        return "★列表★ %d条" % len(d)
    if obj.get("code") in (0, 200):
        return "空壳200"
    return "code=%s %s" % (obj.get("code"), msg[:40])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cookie", required=True)
    ap.add_argument("--sign", action="store_true",
                    help="兼容参数：本版本已内置签到变体探测，此开关不影响结果")
    args = ap.parse_args()
    cookie = args.cookie.strip()

    print("=" * 80)
    print("夸克签到接口探测 v4    ctoken=%s   AppVer=%s" % (
        extract_csrf(cookie)[:8] or "缺失!", APP_VER))
    print("=" * 80)

    hits = []
    for name, url, method, body in CANDIDATES:
        code, obj, cost = do(method, url, cookie, body)
        v = verdict(code, obj)
        flag = "  <<<<" if "★" in v else ""
        short = url.replace("https://", "")[:62]
        print("\n[%s] %s %s" % (name, method, short))
        print("    %-4s %.2fs %s%s" % (code, cost, v, flag))
        if "★" in v or (isinstance(obj, dict) and obj.get("code") not in (0, 200, None)):
            print("    %s" % json.dumps(obj, ensure_ascii=False)[:300])
        if "★" in v:
            hits.append((name, method, url, obj))

    print("\n" + "=" * 80)
    print("结论")
    print("=" * 80)
    if hits:
        print("找到 %d 个有数据的接口：" % len(hits))
        for n, m, u, o in hits:
            print("  ★ %s %s" % (m, u))
            print("    %s" % json.dumps(o, ensure_ascii=False)[:400])
    else:
        print("无新接口返回业务数据。")
        print("结合前几轮结论：growth/* 系列已废弃，签到接口需 App 私有签名。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
