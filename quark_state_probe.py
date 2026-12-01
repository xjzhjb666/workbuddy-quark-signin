#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克签到状态接口探测器（零依赖）

背景：
  - drive-member.quark.cn 用真 Cookie 返回 HTTP 200（认证通过）
  - 但 /capacity/growth/sign 返回 code=0 + data:{}
  - 需要找出能查询「今日是否已签到 / 签到记录」的接口

用法：
  py -3 quark_state_probe.py --cookie "完整Cookie"
  py -3 quark_state_probe.py --cookie "..." --sign   # 额外尝试签到变体
"""
import argparse
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zlib

QS = "?pr=ucpro&fr=pc&uc_param_str="
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")

# 候选查询接口：找签到状态 / 记录 / 任务
QUERY_PATHS = [
    # growth 相关
    "/1/clouddrive/capacity/growth/info",
    "/1/clouddrive/capacity/growth/sign/info",
    "/1/clouddrive/capacity/growth/sign/record",
    "/1/clouddrive/capacity/growth/sign/list",
    "/1/clouddrive/capacity/growth/record",
    "/1/clouddrive/capacity/growth/list",
    "/1/clouddrive/capacity/growth/task",
    "/1/clouddrive/capacity/growth/config",
    "/1/clouddrive/capacity/growth/status",
    # member 相关
    "/1/clouddrive/member",
    "/1/clouddrive/member/info",
    "/1/clouddrive/member/capacity",
    "/1/clouddrive/member/sign",
    # 活动相关
    "/1/clouddrive/activity/growth/info",
    "/1/clouddrive/activity/sign",
    "/1/clouddrive/reward/list",
]

HOSTS = ["drive-member.quark.cn", "drive-m.quark.cn"]


def extract_csrf(cookie):
    m = re.search(r"(?:^|;\s*)ctoken=([^;\s]+)", cookie or "")
    return m.group(1) if m else ""


def do(method, url, cookie, body=None, timeout=20):
    headers = {
        "Cookie": cookie,
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
        "Content-Type": "application/json",
        "Referer": "https://pan.quark.cn/",
    }
    tok = extract_csrf(cookie)
    if tok:
        headers["X-CSRF-TOKEN"] = tok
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
        obj = json.loads(raw.decode("utf-8", "replace"))
        return code, obj, time.time() - t0
    except Exception:
        return code, raw.decode("utf-8", "replace")[:150], time.time() - t0


def verdict(code, obj):
    if code == -1:
        return "NET_FAIL"
    if code == 401:
        return "401未登录"
    if code == 404:
        return "404不存在"
    if code == 405:
        return "405方法不对"
    if not isinstance(obj, dict):
        t = str(obj)
        if t.lstrip().lower().startswith(("<", "<!")):
            return "HTML拦截"
        return "非JSON"
    msg = str(obj.get("message") or obj.get("msg") or "")
    d = obj.get("data")
    if "require login" in msg.lower():
        return "401未登录"
    if isinstance(d, dict) and d:
        return "★有数据★ keys=%s" % list(d.keys())[:10]
    if isinstance(d, list) and d:
        return "★列表★ %d 条" % len(d)
    if obj.get("code") in (0, 200):
        return "空壳200"
    return "code=%s %s" % (obj.get("code"), msg[:30])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cookie", required=True)
    ap.add_argument("--sign", action="store_true", help="额外测试签到变体")
    args = ap.parse_args()
    cookie = args.cookie.strip()

    print("=" * 78)
    print("夸克签到状态接口探测   ctoken=%s" % (extract_csrf(cookie)[:8] or "缺失!"))
    print("=" * 78)

    hits = []
    for host in HOSTS:
        print("\n########## %s ##########" % host)
        for path in QUERY_PATHS:
            url = "https://%s%s%s" % (host, path, QS)
            code, obj, cost = do("GET", url, cookie)
            v = verdict(code, obj)
            flag = "  <<<" if "★" in v else ""
            print("  %-52s %-4s %.1fs %s%s" % (path, code, cost, v, flag))
            if "★" in v:
                hits.append((host, path, obj))

    # 签到变体测试
    if args.sign:
        print("\n########## 签到变体 ##########")
        sign_path = "/1/clouddrive/capacity/growth/sign"
        variants = [
            ("sign_cyclic=True 字符串", {"sign_cyclic": "True"}),
            ("sign_cyclic=true 布尔", {"sign_cyclic": True}),
            ("sign_cyclic=1", {"sign_cyclic": 1}),
            ("空对象 {}", {}),
            ("带 activity_id", {"sign_cyclic": "True", "activity_id": ""}),
        ]
        for host in HOSTS:
            for name, body in variants:
                url = "https://%s%s%s" % (host, sign_path, QS)
                code, obj, cost = do("POST", url, cookie, body)
                v = verdict(code, obj)
                print("  %-14s %-24s %-4s %.1fs %s" % (host.split(".")[0], name, code, cost, v))
                if "★" in v:
                    print("        %s" % json.dumps(obj, ensure_ascii=False)[:400])

    print("\n" + "=" * 78)
    print("结论：")
    if hits:
        print("找到 %d 个有数据的接口：" % len(hits))
        for h, p, o in hits:
            print("  ★ %s%s" % (h, p))
            print("    %s" % json.dumps(o, ensure_ascii=False)[:300])
    else:
        print("没有接口返回业务数据。")
        print("说明：签到状态需要未签到状态下才能获取，或接口需要 App 私有签名参数。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
