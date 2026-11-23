#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy accessToken 过期检查（零依赖，仅本地解析 JWT，不发网络请求）

用法:
    python check_token_expiry.py                      # 默认预警阈值 7 天
    python check_token_expiry.py --warn-days 14       # 自定义阈值
    python check_token_expiry.py --token "eyJ..."

环境变量:
    WORKBUDDY_TOKEN     必填，accessToken（eyJ 开头的 JWT）
    WARN_DAYS           可选，提前预警天数，默认 7

退出码:
    0 = 正常（剩余天数 > 阈值）
    1 = 预警（剩余天数 <= 阈值，但未过期）
    2 = 已过期 / token 缺失 / token 格式非法
"""

import os
import sys
import json
import base64
import argparse
import datetime

DEFAULT_WARN_DAYS = 7


def mask(secret):
    """凭证脱敏：仅保留前 5 后 4 位。"""
    if not isinstance(secret, str) or len(secret) <= 10:
        return "<empty/short>"
    return secret[:5] + "..." + secret[-4:]


def parse_jwt(token):
    """解析 JWT 载荷（不校验签名，仅取字段），失败返回 None。"""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        seg = parts[1]
        seg += "=" * (-len(seg) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="WorkBuddy accessToken 过期检查")
    ap.add_argument("--token", help="accessToken，也可用环境变量 WORKBUDDY_TOKEN")
    ap.add_argument("--warn-days", type=float,
                    default=float(os.environ.get("WARN_DAYS", DEFAULT_WARN_DAYS)),
                    help="提前预警天数，默认 7")
    args = ap.parse_args()

    token = (args.token or os.environ.get("WORKBUDDY_TOKEN") or "").strip()
    warn_days = args.warn_days

    result = {
        "checked_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "warn_threshold_days": warn_days,
    }

    # ---- 1. token 缺失 ----
    if not token:
        result.update(status="error", reason="no_token",
                      hint="未提供 accessToken。设置环境变量 WORKBUDDY_TOKEN 或传 --token")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    result["token_masked"] = mask(token)

    # ---- 2. JWT 解析 ----
    payload = parse_jwt(token)
    if payload is None:
        result.update(status="error", reason="invalid_jwt",
                      hint="token 不是合法的 JWT 结构（应为三段式 xxx.yyy.zzz）")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        result.update(status="error", reason="no_exp_claim",
                      hint="JWT 载荷中缺少 exp 字段，无法判断有效期")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    # ---- 3. 计算剩余天数 ----
    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    days_left = (exp - now) / 86400.0
    exp_dt = datetime.datetime.fromtimestamp(exp, datetime.timezone.utc)
    exp_local = exp_dt.astimezone()

    result.update(
        exp_utc=exp_dt.strftime("%Y-%m-%d %H:%M:%S UTC"),
        exp_local=exp_local.strftime("%Y-%m-%d %H:%M:%S %Z"),
        days_left=round(days_left, 2),
    )

    uid = payload.get("sub")
    if uid:
        result["uid"] = uid

    # ---- 4. 判定 ----
    if days_left <= 0:
        result.update(status="error", reason="token_expired",
                      hint="accessToken 已过期。请在已登录的 WorkBuddy 客户端重新获取并更新 GitHub Secret WORKBUDDY_TOKEN")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    if days_left <= warn_days:
        result.update(status="warning", reason="expiring_soon",
                      hint="token 将在 %.1f 天后到期（阈值 %.0f 天）。请尽快更新 GitHub Secret WORKBUDDY_TOKEN"
                           % (days_left, warn_days))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1

    result.update(status="ok",
                  hint="token 有效期充足，剩余 %.1f 天" % days_left)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
