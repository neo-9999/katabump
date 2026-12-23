import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import unquote, urlparse

import requests
from camoufox.sync_api import Camoufox

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID")
HTTP_PROXY = os.environ.get("HTTP_PROXY")


def send_telegram_message(message: str, image_path: str = None):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return

    try:
        url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
        requests.post(
            url,
            json={"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "Markdown"},
            timeout=15,
        )
        print("[Telegram] Message sent.")
    except Exception as e:
        print(f"[Telegram] Failed to send message: {e}")

    if image_path and os.path.exists(image_path):
        try:
            cmd = [
                "curl", "-s", "-X", "POST",
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto",
                "-F", f"chat_id={TG_CHAT_ID}",
                "-F", f"photo=@{image_path}",
            ]
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL)
            print("[Telegram] Photo sent.")
        except Exception as e:
            print(f"[Telegram] Failed to send photo: {e}")


def get_users():
    raw = os.environ.get("USERS_JSON")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        users = parsed if isinstance(parsed, list) else parsed.get("users", [])
        for u in users:
            if u.get("username") and len(u["username"]) > 2:
                print(f"::add-mask::{u['username']}")
            if u.get("password") and len(u["password"]) > 2:
                print(f"::add-mask::{u['password']}")
        return users
    except Exception as e:
        print(f"❌ 解析 USERS_JSON 失败: {e}")
        return []


def parse_proxy():
    if not HTTP_PROXY:
        return None
    try:
        u = urlparse(HTTP_PROXY)
        proxy_cfg = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
        if u.username:
            proxy_cfg["username"] = unquote(u.username)
        if u.password:
            proxy_cfg["password"] = unquote(u.password)
        print(f"[代理] 检测到配置: {proxy_cfg['server']} (认证={'是' if u.username else '否'})")
        return proxy_cfg
    except Exception as e:
        print(f"❌ HTTP_PROXY 格式无效: {e}")
        sys.exit(1)


def wait_for_turnstile_token(page, timeout=15, selector_prefix=""):
    """轮询检查 Turnstile 是否已经生成有效 token"""
    deadline = time.time() + timeout
    css = f'{selector_prefix} input[name="cf-turnstile-response"]'.strip()
    while time.time() < deadline:
        try:
            token = page.evaluate(
                """(sel) => {
                    const el = document.querySelector(sel);
                    return el ? el.value : '';
                }""",
                css,
            )
            if token and len(token) > 10:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def click_turnstile(page, scope=None):
    """通过坐标点击 Turnstile 左侧复选框"""
    root = scope if scope else page
    target = root.locator('iframe[src*="challenges.cloudflare.com"]').first
    try:
        visible = target.is_visible(timeout=5000)
    except Exception:
        visible = False

    if not visible:
        target = root.locator('input[name="cf-turnstile-response"]').locator("..").first

    try:
        box = target.bounding_box()
    except Exception:
        box = None

    if not box:
        print("⚠️ 未能获取 Turnstile 容器坐标")
        return False

    x = box["x"] + 32
    y = box["y"] + box["height"] / 2
    print(f"🖱️ 点击 Turnstile 坐标: ({x:.1f}, {y:.1f})")
    page.mouse.move(x, y)
    time.sleep(0.3)
    page.mouse.click(x, y)
    return True


def solve_turnstile(page, scope=None, selector_prefix="", max_attempts=3):
    for attempt in range(1, max_attempts + 1):
        if wait_for_turnstile_token(page, timeout=3, selector_prefix=selector_prefix):
            return True
        print(f"🔄 第 {attempt}/{max_attempts} 次尝试点击 Turnstile...")
        if click_turnstile(page, scope=scope):
            if wait_for_turnstile_token(page, timeout=12, selector_prefix=selector_prefix):
                return True
    return False


def main():
    users = get_users()
    if not users:
        print("❌ 未在 USERS_JSON 中找到用户")
        sys.exit(1)

    proxy_cfg = parse_proxy()
    photo_dir = os.path.join(os.getcwd(), "screenshots")
    os.makedirs(photo_dir, exist_ok=True)

    camoufox_kwargs = {
        "headless": "virtual",
        "humanize": True,
        "os": "linux",
        "canvas_noise": False,
        "geoip": True,
    }
    if proxy_cfg:
        camoufox_kwargs["proxy"] = proxy_cfg

    has_failed = False

    print("🚀 启动 Camoufox 浏览器...")
    with Camoufox(**camoufox_kwargs) as browser:
        page = browser.new_page()
        page.set_default_timeout(30000)

        for i, user in enumerate(users):
            username = user["username"]
            password = user["password"]
            safe_user = re.sub(r"[^a-zA-Z0-9]", "_", username)
            print(f"\n=== 正在处理用户 {i + 1}/{len(users)} ===")

            try:
                if "dashboard" in page.url:
                    page.goto("https://dashboard.katabump.com/auth/logout", wait_until="domcontentloaded")
                    time.sleep(2)

                # --- 登录流程 (最多重试 3 次) ---
                login_success = False
                for login_attempt in range(1, 4):
                    print(f"\n[登录尝试 {login_attempt}/3] 打开登录页...")
                    page.goto("https://dashboard.katabump.com/auth/login", wait_until="networkidle")
                    time.sleep(2)

                    if "dashboard" in page.url and "/auth/login" not in page.url:
                        login_success = True
                        break

                    print("✍️ 填写账号密码...")
                    page.get_by_role("textbox", name="Email").fill(username)
                    page.get_by_role("textbox", name="Password").fill(password)

                    print("🛡️ 等待 Cloudflare Turnstile 加载...")
                    time.sleep(4)

                    if not solve_turnstile(page, max_attempts=3):
                        print("⚠️ 登录页 Turnstile 未通过，准备刷新重试...")
                        continue

                    print("✅ Turnstile 验证已通过，点击登录...")
                    page.get_by_role("button", name="Login", exact=True).click()
                    time.sleep(3)

                    if page.get_by_text("Incorrect password or no account").is_visible():
                        print("❌ 登录失败: 账号或密码错误")
                        fail_shot = os.path.join(photo_dir, f"{safe_user}_login_fail.png")
                        page.screenshot(path=fail_shot, full_page=True)
                        send_telegram_message(f"❌ *登录失败*\n用户: {username}\n原因: 账号或密码错误", fail_shot)
                        has_failed = True
                        break

                    if "/auth/login" not in page.url:
                        login_success = True
                        print("🎉 登录成功！")
                        break

                if not login_success:
                    print("❌ 多次尝试登录均失败，跳过该用户。")
                    has_failed = True
                else:
                    # --- 寻找 "See" 链接 ---
                    print('🔍 正在寻找 "See" 链接...')
                    see_link = page.get_by_role("link", name="See").first
                    see_link.wait_for(state="visible", timeout=15000)
                    time.sleep(1)
                    see_link.click()

                    # --- Renew 逻辑 ---
                    renew_success = False
                    for attempt in range(1, 11):
                        print(f"\n[Renew 尝试 {attempt}/10] 正在寻找 Renew 按钮...")
                        renew_btn = page.get_by_role("button", name="Renew", exact=True).first
                        try:
                            renew_btn.wait_for(state="visible", timeout=5000)
                        except Exception:
                            print("未找到 Renew 按钮。")
                            break

                        renew_btn.click()
                        modal = page.locator("#renew-modal")
                        try:
                            modal.wait_for(state="visible", timeout=5000)
                        except Exception:
                            print("模态框未出现，重试...")
                            continue

                        # 如果模态框内自带 Turnstile，先过盾
                        time.sleep(2)
                        if modal.locator('input[name="cf-turnstile-response"]').count() > 0:
                            print("🛡️ 检测到模态框内 Turnstile，尝试过盾...")
                            solve_turnstile(page, scope=modal, selector_prefix="#renew-modal", max_attempts=3)

                        confirm_btn = modal.get_by_role("button", name="Renew")
                        confirm_btn.wait_for(state="visible", timeout=3000)
                        print("🖱️ 点击模态框中的确认 Renew 按钮...")
                        confirm_btn.click()

                        # 检查结果
                        start_t = time.time()
                        has_captcha_err = False
                        while time.time() - start_t < 6:
                            cur_url = page.url
                            not_time_loc = page.get_by_text("You can't renew your server yet")
                            if "renew-error" in cur_url or not_time_loc.is_visible():
                                date_str = "Unknown Date"
                                try:
                                    if not_time_loc.first.is_visible():
                                        m = re.search(r"as of\s+([^\(\n\r]+)", not_time_loc.first.inner_text(), re.I)
                                        if m:
                                            date_str = m.group(1).strip()
                                except Exception:
                                    pass
                                if date_str == "Unknown Date" and "renew-error" in cur_url:
                                    decoded = unquote(cur_url.replace("+", " "))
                                    m = re.search(r"as of\s+([^\(\n\r&]+)", decoded, re.I)
                                    if m:
                                        date_str = m.group(1).strip()

                                print(f"⏳ 暂无法续期。下次可用时间: {date_str}")
                                skip_shot = os.path.join(photo_dir, f"{safe_user}_skip.png")
                                page.screenshot(path=skip_shot, full_page=True)
                                send_telegram_message(
                                    f"⏳ *暂无法续期 (跳过)*\n用户: {username}\n原因: 还没到时间\n下次可用: {date_str}",
                                    skip_shot,
                                )
                                renew_success = True
                                break

                            if page.get_by_text("Please complete the captcha to continue").is_visible():
                                print("⚠️ 提示需要完成验证码，重新触发过盾...")
                                has_captcha_err = True
                                break

                            time.sleep(0.3)

                        if renew_success:
                            break

                        if has_captcha_err:
                            page.reload(wait_until="networkidle")
                            time.sleep(2)
                            continue

                        time.sleep(2)
                        if not modal.is_visible():
                            print("✅ Modal closed. 续期成功！")
                            ok_shot = os.path.join(photo_dir, f"{safe_user}_success.png")
                            page.screenshot(path=ok_shot, full_page=True)
                            send_telegram_message(f"✅ *续期成功*\n用户: {username}\n状态: 服务器已成功续期！", ok_shot)
                            renew_success = True
                            break
                        else:
                            print("模态框仍未关闭，刷新重试...")
                            page.reload(wait_until="networkidle")
                            time.sleep(2)

                    if not renew_success:
                        has_failed = True

            except Exception as e:
                print(f"❌ 处理用户时发生异常: {e}")
                has_failed = True

            # 无论成败，保存不含邮箱的编号截图
            shot_path = os.path.join(photo_dir, f"user_{i + 1}.png")
            try:
                page.screenshot(path=shot_path, full_page=True)
                print(f"📸 截图已保存至: {shot_path}")
            except Exception as e:
                print(f"截图失败: {e}")

    print("\n完成。")
    sys.exit(1 if has_failed else 0)


if __name__ == "__main__":
    main()
