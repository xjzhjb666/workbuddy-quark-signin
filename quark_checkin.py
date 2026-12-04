#!/usr/bin/env python3
"""
夸克网盘每日签到 - 最终版
基于 traffic.jsonl 真实抓包验证
"""
import json
import urllib.parse
import urllib.request
import urllib.error
import ssl
import time
import sys

# ============ 今天抓的签名三元组（2026-12-04 21:22） ============
KPS = "AASC/jMjXRA56Z1ByUtk0xVTrq7DHyDWDxu77lyIVN9YSOWi8L4xJQX+ux+9LTF+MLOu7QAYicV48QDvZno5sCDHiXmtmIVP/Mt1n3DDs+7+9w=="
SIGN = "AAQIgYgwTA6MwOjXFBs9ZQYBRnQ04ouZ3cyT+d/Ens1ajUOMIGKYZsC4ugkIB4AQhPU="
VCODE = "1796390527010"
# ==============================================================

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; U; Android 9; zh-CN; 2211133C Build/PQ3A.190605.06171036) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/100.0.4896.58 Quark/7.14.2.872 Mobile Safari/537.36",
    "Accept": "*/*",
    "Content-Type": "application/json",
}

CTX = ssl._create_unverified_context()


def call_api(path, method="GET", body=None):
    """调用 drive-m.quark.cn API"""
    params = {
        "pr": "ucpro",
        "fr": "android",
        "kps": KPS,
        "sign": SIGN,
        "vcode": VCODE,
    }
    url = f"https://drive-m.quark.cn{path}?" + urllib.parse.urlencode(params)

    data = json.dumps(body).encode("utf-8") if body else None
    req = urllib.request.Request(url, data=data, headers=HEADERS, method=method)

    try:
        r = urllib.request.urlopen(req, context=CTX, timeout=15)
        return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"code": e.code, "message": raw[:200]}
    except Exception as e:
        return {"code": -1, "message": str(e)}


def fmt_bytes(b):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024:
            return f"{b:.2f} {u}"
        b /= 1024
    return f"{b:.2f} PB"


def main():
    print("=" * 55)
    print(f"📅 夸克签到 - {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 55)

    # 1. 先查成长信息
    print("\n[1/3] 查询签到状态 ...")
    info = call_api("/1/clouddrive/capacity/growth/info")

    if info.get("code") != 0:
        print(f"❌ 查询失败: code={info.get('code')} msg={info.get('message')}")
        print(f"   参数可能已过期！请重新抓包。")
        print(f"   当前 vcode = {VCODE} (抓包时间 2026-12-04 21:22)")
        sys.exit(1)

    data = info.get("data", {})
    cap_sign = data.get("cap_sign", {})

    print(f"   📦 总容量: {fmt_bytes(data.get('total_capacity', 0))}")
    print(f"   🔖 连签进度: {cap_sign.get('sign_progress')}/{cap_sign.get('sign_target')}")
    print(f"   ✅ 今日已签到: {cap_sign.get('sign_daily')}")
    print(f"   🎁 今日奖励: {fmt_bytes(cap_sign.get('sign_daily_reward', 0))}")

    if cap_sign.get("sign_daily"):
        print(f"\n🎉 今天已经签过了！明天再来~")
        print("=" * 55)
        return 0

    # 2. 执行签到
    print("\n[2/3] 执行签到 ...")
    sign_res = call_api("/1/clouddrive/capacity/growth/sign", method="POST", body={"sign_cyclic": True})

    if sign_res.get("code") == 0:
        reward = sign_res.get("data", {}).get("sign_daily_reward", 0)
        print(f"   ✅ 签到成功！+{fmt_bytes(reward)}")
    elif sign_res.get("code") == 400 and "repeat" in sign_res.get("message", ""):
        print(f"   ⚠️ 重复签到（服务端拒绝）")
    else:
        print(f"   ❌ 签到失败: code={sign_res.get('code')} msg={sign_res.get('message')}")

    # 3. 再次确认
    print("\n[3/3] 二次确认 ...")
    time.sleep(1)
    info2 = call_api("/1/clouddrive/capacity/growth/info")
    if info2.get("code") == 0:
        cap2 = info2.get("data", {}).get("cap_sign", {})
        print(f"   ✅ 最终状态: 今日已签={cap2.get('sign_daily')}, 进度={cap2.get('sign_progress')}/{cap2.get('sign_target')}")
    else:
        print(f"   ⚠️ 二次查询失败: {info2.get('message')}")

    print("\n" + "=" * 55)
    return 0


if __name__ == "__main__":
    sys.exit(main())
