#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
夸克网盘签到接口矩阵探测器（零依赖，仅标准库）

目的：当前账号用 fr=pc 调 drive-m 签到只拿到 HTTP 200 + data:{}（空壳），
     需要系统性地找出「域名 × 渠道参数 × UA」中真正能返回签到数据的组合。

探测矩阵：
  域名   : drive-m / drive-pc / drive / pan
  渠道   : fr=pc / fr=android / fr=ios / pr=ucpro&fr=pc
  UA     : PC / Mobile / Quark App
  接口   : growth/info（查状态）、growth/sign（签到）

用法：
  py -3 quark_probe.py --cookie "完整Cookie"
  py -3 quark_probe.py --cookie "..." --matrix      # 完整矩阵（请求较多）
  py -3 quark_probe.py --cookie "..." --full        # 打印完整响应体
  py -3 quark_probe.py --cookie "..." --sign        # 实际 POST 签到（会真的签到！）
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
APP_UA = MOBILE_UA + " quark/7.9.0.500"

# 域名 × 渠道参数 组合
HOSTS = ["drive-m.quark.cn", "drive-pc.quark.cn", "drive.quark.cn", "pan.quark.cn"]
CHANNELS = [
    ("fr=pc", "?pr=ucpro&fr=pc&uc_param_str="),
    ("fr=android", "?pr=ucpro&fr=android&uc_param_str="),
    ("fr=ios", "?pr=ucpro&fr=ios&uc_param_str="),
    ("no-qs", ""),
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


def preview(raw, full=False, limit=300):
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
    """判断该组合是否返回了真实业务数据"""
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
    if code in (31001,) or "require login" in msg.lower():
        return "未登录(guest)", obj
    if code in (0, 200) and isinstance(data, dict) and len(data) > 0:
        # 关键：data 里有 cap_sign 才是真正的签到数据结构
        if "cap_sign" in data or "sign_daily" in data:
            return "★★含签到数据★★", obj
        return "★有数据★", obj
    if code in (0, 200) and isinstance(data, list) and len(data) > 0:
        return "★有数据(list)★", obj
    if code in (0, 200):
        return "空壳200", obj
    return "code=%s %s" % (code, msg[:40]), obj


def probe_user_info(cookie, ua, full=False):
    """先用最可能返回账号信息的端点确认 Cookie 有效"""
    print("\n" + "=" * 78)
    print("步骤 0：确认 Cookie 与账号")
    print("=" * 78)
    for name, url in [
        ("pan account/info", "https://pan.quark.cn/account/info"),
        ("pan user/info", "https://pan.quark.cn/user/info"),
    ]:
        status, hdrs, raw, cost = do_request("GET", url, None, build_headers(cookie, ua))
        verdict, obj = judge(status, raw)
        nick = ""
        if isinstance(obj, dict) and isinstance(obj.get("data"), dict):
            d = obj["data"]
            nick = d.get("nickname") or d.get("nick_name") or d.get("nick") or ""
        print("\n--- %s" % name)
        print("    HTTP %s | %.2fs | %s%s" % (status, cost, verdict, (" | 昵称: " + nick) if nick else ""))
        print("    %s" % preview(raw, full=full))


def probe_matrix(cookie, full=False, do_sign=False):
    """矩阵探测 growth/info（和可选 growth/sign）"""
    uas = [("PC-UA", PC_UA), ("Mobile-UA", MOBILE_UA), ("App-UA", APP_UA)]

    print("\n" + "=" * 78)
    print("步骤 1：growth/info 矩阵探测（找能返回 cap_sign 的组合）")
    print("=" * 78)

    hits = []
    tested = 0
    for host in HOSTS:
        for ch_name, ch_qs in CHANNELS:
            url = "https://%s/1/clouddrive/capacity/growth/info%s" % (host, ch_qs)
            for ua_name, ua in uas:
                tested += 1
                status, hdrs, raw, cost = do_request("GET", url, None, build_headers(cookie, ua))
                verdict, obj = judge(status, raw)
                tag = "%s | %s | %s" % (host.split(".")[0], ch_name, ua_name)
                if "★" in verdict:
                    print("\n[命中] %s" % tag)
                    print("    HTTP %s | %.2fs | %s" % (status, cost, verdict))
                    print("    %s" % preview(raw, full=True, limit=600))
                    hits.append((tag, url, ua, obj))
                elif verdict not in ("空壳200",):
                    print("  %-42s HTTP %-4s %s" % (tag, status, verdict))

    print("\n  共测试 %d 个组合，命中 %d 个" % (tested, len(hits)))

    # ---- 步骤 2：在命中组合上尝试签到 ----
    if do_sign and hits:
        print("\n" + "=" * 78)
        print("步骤 2：在命中组合上 POST 签到")
        print("=" * 78)
        for tag, url, ua, before in hits:
            sign_url = url.replace("/info", "/sign")
            body = json.dumps({"sign_cyclic": "True"}).encode("utf-8")
            print("\n--- %s" % tag)
            print("    POST %s" % sign_url)
            status, hdrs, raw, cost = do_request("POST", sign_url, body, build_headers(cookie, ua))
            verdict, obj = judge(status, raw)
            print("    HTTP %s | %.2fs | %s" % (status, cost, verdict))
            print("    %s" % preview(raw, full=True, limit=600))
            time.sleep(1)
            # 复查 info 看 sign_daily 是否变化
            s2, h2, r2, c2 = do_request("GET", url, None, build_headers(cookie, ua))
            v2, o2 = judge(s2, r2)
            print("    复查 info: HTTP %s | %s" % (s2, v2))
            print("    %s" % preview(r2, full=True, limit=600))
    elif do_sign and not hits:
        print("\n  没有命中组合，跳过签到。")

    return hits


def main():
    ap = argparse.ArgumentParser(description="夸克签到接口矩阵探测器")
    ap.add_argument("--cookie", help="完整 Cookie 字符串")
    ap.add_argument("--cookie-file", help="从文件读取 Cookie")
    ap.add_argument("--full", action="store_true", help="打印完整响应体")
    ap.add_argument("--sign", action="store_true", help="在命中组合上实际 POST 签到（会真签到！）")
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
    print("Cookie 长度: %d   ctoken: %s" % (
        len(cookie), (tok[:8] + "...") if tok else "缺失!"))
    print("=" * 78)

    probe_user_info(cookie, MOBILE_UA, full=args.full)
    hits = probe_matrix(cookie, full=args.full, do_sign=args.sign)

    print("\n" + "=" * 78)
    print("结论")
    print("=" * 78)
    if hits:
        print("找到 %d 个能返回签到数据的组合：" % len(hits))
        for tag, url, ua, obj in hits:
            print("  ★ %s" % tag)
            print("    %s" % url)
    else:
        print("所有 48 个组合都没返回 cap_sign 数据。")
        print("这意味着该账号的签到数据结构已变化，或签到入口不在 HTTP API 上")
        print("（可能只在 App 内通过私有签名参数调用）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
