#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy 加油站自动签到脚本
功能：自动打开加油站页面、签到领取100积分
支持：本地定时运行 / 云端 cron / GitHub Actions / 无头浏览器
"""

import os
import sys
import json
import time
import logging
from datetime import datetime
from pathlib import Path

# ---------- 依赖检查 ----------
try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    print("缺少 playwright，请先安装：pip install playwright && playwright install chromium")
    sys.exit(1)

# ---------- 配置 ----------
CONFIG = {
    "workbuddy_url": "https://workbuddy.tencent.com",   # WorkBuddy 主站
    "gas_station_url": "https://workbuddy.tencent.com/gas-station",  # 加油站入口（按实际调整）
    "signin_selector": "button:has-text('签到'), .signin-btn, [data-action='signin']",
    "login_wait_timeout": 30000,   # 登录等待超时 ms
    "page_load_timeout": 30000,
    "headless": True,              # 无头模式；调试时设为 False
    "cookie_file": "workbuddy_cookies.json",
    "log_file": "workbuddy_signin.log",
    "retry": 3,
    "retry_delay": 5,
}

# ---------- 日志 ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(CONFIG["log_file"], encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("workbuddy")


def load_cookies(context):
    """加载已保存的登录态 cookie"""
    cookie_path = Path(CONFIG["cookie_file"])
    if cookie_path.exists():
        try:
            cookies = json.loads(cookie_path.read_text(encoding="utf-8"))
            context.add_cookies(cookies)
            log.info("已加载保存的 cookie，共 %d 条", len(cookies))
            return True
        except Exception as e:
            log.warning("加载 cookie 失败: %s", e)
    return False


def save_cookies(context):
    """保存当前登录态 cookie，供下次免登录"""
    try:
        cookies = context.cookies()
        Path(CONFIG["cookie_file"]).write_text(
            json.dumps(cookies, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log.info("cookie 已保存，共 %d 条", len(cookies))
    except Exception as e:
        log.warning("保存 cookie 失败: %s", e)


def wait_for_login(page):
    """等待用户手动登录（首次运行时），或 cookie 失效时"""
    log.info("需要登录，请在浏览器窗口中完成登录（最多等待 %ds）...", CONFIG["login_wait_timeout"] // 1000)
    try:
        page.wait_for_url(lambda url: "login" not in url.lower() and "auth" not in url.lower(),
                          timeout=CONFIG["login_wait_timeout"])
        log.info("登录检测成功")
        return True
    except PWTimeout:
        log.error("登录超时")
        return False


def do_signin(page):
    """执行签到动作"""
    # 1. 打开加油站页面
    log.info("打开加油站页面: %s", CONFIG["gas_station_url"])
    page.goto(CONFIG["gas_station_url"], timeout=CONFIG["page_load_timeout"], wait_until="networkidle")
    time.sleep(2)

    # 2. 查找签到按钮
    signin_btn = None
    for sel in CONFIG["signin_selector"].split(","):
        sel = sel.strip()
        try:
            signin_btn = page.wait_for_selector(sel, timeout=5000)
            if signin_btn:
                break
        except PWTimeout:
            continue

    if not signin_btn:
        # 尝试通过文本模糊匹配
        try:
            signin_btn = page.get_by_text("签到", exact=False).first
        except Exception:
            pass

    if not signin_btn:
        log.warning("未找到签到按钮，可能已签到或页面结构变化")
        # 截图便于调试
        page.screenshot(path="workbuddy_debug.png")
        return False

    # 3. 点击签到
    try:
        signin_btn.click()
        log.info("已点击签到按钮")
        time.sleep(3)
        # 验证成功提示
        success = page.get_by_text("积分", exact=False).first
        if success:
            log.info("签到成功，积分已到账")
        return True
    except Exception as e:
        log.error("点击签到失败: %s", e)
        page.screenshot(path="workbuddy_debug.png")
        return False


def run_once():
    """执行一次签到流程"""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=CONFIG["headless"])
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        )
        page = context.new_page()

        try:
            load_cookies(context)

            # 先访问主站确认登录态
            page.goto(CONFIG["workbuddy_url"], timeout=CONFIG["page_load_timeout"], wait_until="domcontentloaded")
            time.sleep(2)

            # 检测是否需要登录
            if "login" in page.url.lower() or "auth" in page.url.lower():
                if not wait_for_login(page):
                    save_cookies(context)
                    browser.close()
                    return False
                save_cookies(context)

            # 执行签到（带重试）
            for attempt in range(1, CONFIG["retry"] + 1):
                log.info("第 %d/%d 次尝试签到", attempt, CONFIG["retry"])
                if do_signin(page):
                    save_cookies(context)
                    browser.close()
                    return True
                time.sleep(CONFIG["retry_delay"])

            log.error("所有重试均失败")
            save_cookies(context)
            browser.close()
            return False

        except Exception as e:
            log.exception("运行异常: %s", e)
            try:
                page.screenshot(path="workbuddy_error.png")
            except Exception:
                pass
            save_cookies(context)
            browser.close()
            return False


def main():
    log.info("=" * 50)
    log.info("WorkBuddy 加油站自动签到启动 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    ok = run_once()
    log.info("签到结果: %s", "成功" if ok else "失败")
    log.info("=" * 50)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
