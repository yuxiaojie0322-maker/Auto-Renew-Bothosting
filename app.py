#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, random, json, requests, subprocess, ctypes
import urllib.request, urllib.parse, urllib.error
from datetime import datetime
from seleniumbase import SB

# 环境变量配置 (可以直接在 GitHub Secrets 或私库双引号中填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱,用于密码登录及通知 (推荐)
PASSWORD      = os.environ.get("PASSWORD") or ""        # 登录密码 (推荐方式, 在控制台右上角头像/设置里配置)
SESSION_TOKEN = os.environ.get("SESSION_TOKEN") or ""   # session token Cookie 登录 (备用方式)
DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN") or ""   # Discord Token 备用登录 (仅在 SESSION_TOKEN 失效时使用)
GH_TOKEN      = os.environ.get("GH_TOKEN") or ""        # GitHub PAT (classic) token, 用于自动更新 session_token
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # Telegram Chat ID (需与 Bot Token 一起配置)
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # Telegram Bot Token

BASE_URL = "https://bot-hosting.net"

# 解析 DISCORD_TOKEN
DC_TOKEN = ""
if DISCORD_TOKEN:
    _parts = DISCORD_TOKEN.split(",", 1)
    DC_TOKEN = _parts[-1].strip()

# 校验必要凭据
if not (EMAIL and PASSWORD) and not SESSION_TOKEN and not DC_TOKEN:
    print("ℹ️ 未配置有效登录凭据 (EMAIL+PASSWORD 或 SESSION_TOKEN 或 DISCORD_TOKEN)，脚本终止。")
    sys.exit(1)

# 构造 Cookie (用于 SESSION_TOKEN 登录)
COOKIES = {
    "session_token": SESSION_TOKEN,
    "login": "true",
    "theme": "system",
}

# 记录本次登录方式（用于通知展示）
_LOGIN_METHOD = "PASSWORD" if (EMAIL and PASSWORD) else ("SESSION_TOKEN" if SESSION_TOKEN else "Discord Token")
_USER_DISPLAY_NAME = ""

# 获取展示用户名 (保留脱敏及备用回退)
def get_account_display_name() -> str:
    if EMAIL and '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        return f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else f"{name}@{domain}"
    elif EMAIL:
        return EMAIL[:2] + '****'
    if _USER_DISPLAY_NAME:
        return _USER_DISPLAY_NAME
    if DC_TOKEN:
        try:
            r = requests.get(
                "https://discord.com/api/v9/users/@me",
                headers={"Authorization": DC_TOKEN},
                timeout=4
            )
            if r.status_code == 200:
                data = r.json()
                u = data.get("global_name") or data.get("username")
                if u:
                    return f"{u} (Discord)"
        except Exception:
            pass
    return "Bot-Hosting 用户"

# 发送 Telegram 通知
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

# 通知格式化
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    masked_account = get_account_display_name()
    
    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_account}",
    ]
    if _LOGIN_METHOD != "PASSWORD":
        lines.append(f"🔐 登录方式: {_LOGIN_METHOD}")
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- 基础工具与 JS 注入 ----------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default

# Turnstile 现场诊断快照
def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

# Turnstile token（官方 JS 接口或表单隐藏域），未通过时为空串
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
var hr = hit.getBoundingClientRect();
return {cx: Math.round(hr.x + 30), cy: Math.round(hr.y + hr.height / 2)};
"""

# Turnstile 脚本异步渲染，轮询等待组件出现
def wait_turnstile_present(sb, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False

def _activate_window():
    if os.name == "nt":
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls], capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]], timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"], timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return
    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")

def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""

def _click_turnstile(sb, locate_timeout=10) -> bool:
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(sb, "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
                    " window.outerHeight + '|' + window.innerHeight;", "")
        parts = str(wi).split("|")
        sx, sy = int(parts[0] or 0), int(parts[1] or 0)
        bar = int(parts[2] or 800) - int(parts[3] or 768)
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        time.sleep(3)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False

def click_turnstile(sb, attempt: int = 1) -> bool:
    # 偶数次尝试优先使用 SeleniumBase CDP 点击，避免单一点击方式坐标偏移导致死循环
    if attempt % 2 == 1 and _click_turnstile(sb):
        return True
    coords = js(sb, TS_COORDS_JS)
    if coords:
        try:
            if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
                print(f"🖱️ CDP 坐标点击 Turnstile ({coords['cx']},{coords['cy']})")
                sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ CDP 坐标点击失败: {e}")
        try:
            if hasattr(sb, "uc_gui_click_x_y"):
                print(f"🖱️ UC GUI 坐标点击 Turnstile ({coords['cx']},{coords['cy']})")
                sb.uc_gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ UC GUI 坐标点击失败: {e}")
    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            print("🖱️ 兜底调用 cdp.click_captcha ...")
            sb.cdp.click_captcha()
            return True
    except Exception as e:
        print(f"⚠️ cdp.click_captcha 出错: {e}")
    try:
        if hasattr(sb, "uc_gui_click_captcha"):
            print("🖱️ 兜底调用 uc_gui_click_captcha ...")
            sb.uc_gui_click_captcha()
            return True
        print("⚠️ 当前 SeleniumBase 版本无 click_captcha")
    except Exception as e:
        print(f"⚠️ uc_gui_click_captcha 出错: {e}")
    if attempt % 2 == 0:
        return _click_turnstile(sb)
    return False

def solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8) -> bool:
    if turnstile_token(sb):
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag} 已通过 (已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框...")
            click_turnstile(sb, attempt=clicks)
            next_click = time.time() + 10 + random.uniform(0, 3)
        time.sleep(2)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag} {'已通过' if ok else '未通过'}")
    return ok

def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8)

# 获取出口 IP
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

# 倒计时格式化
def format_countdown(countdown_str: str) -> str:
    try:
        parts = countdown_str.split(':')
        if len(parts) == 3:
            h, m, _ = parts
            h, m = int(h), int(m)
            return f"{h}h{m}min" if h > 0 else f"{m}min"
        elif len(parts) == 2:
            m, _ = parts
            return f"{int(m)}min"
        return countdown_str
    except Exception:
        return countdown_str

# 归一化日期为 YYYY/MM/DD
def normalize_date(date_str: str) -> str:
    if not date_str:
        return ""
    date_str = date_str.strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y"):
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.strftime("%Y/%m/%d")
        except Exception:
            pass
    parts = re.split(r'[/.-]', date_str)
    if len(parts) == 3:
        if len(parts[2]) == 4:
            return f"{parts[2]}/{int(parts[0]):02d}/{int(parts[1]):02d}"
        if len(parts[0]) == 4:
            return f"{parts[0]}/{int(parts[1]):02d}/{int(parts[2]):02d}"
    return date_str

# 匹配完整到期日期的正则表达式 (支持 YYYY/MM/DD, YYYY-MM-DD, MM/DD/YYYY, 12 Nov 2026 等)
DATE_RE = r"(\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"

def extract_expiry_date(page_source: str) -> str:
    patterns = [
        r"[Ee]xpires\s*[:\-]?\s*" + DATE_RE,
        r"(\d{4}[/-]\d{1,2}[/-]\d{1,2})\s*[\-–]\s*renew",
        r"(\d{1,2}[/-]\d{1,2}[/-]\d{4})\s*[\-–]\s*renew",
        DATE_RE,
    ]
    for pattern in patterns:
        match = re.search(pattern, page_source)
        if match:
            return normalize_date(match.group(1))
    return None

def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            if sb.is_element_present(selector):
                text = sb.get_text(selector)
                match = re.search(DATE_RE, text)
                if match:
                    return normalize_date(match.group(1))
        except Exception:
            pass
    return None

# Cookie 管理 (用于 SESSION_TOKEN 更新)
def get_cookie_info(sb, name):
    cookies = sb.get_cookies()
    for c in cookies:
        if c.get('name') == name:
            value = c.get('value')
            expiry_ts = c.get('expiry')
            expiry_dt = datetime.fromtimestamp(expiry_ts) if expiry_ts else None
            return value, expiry_dt
    return None, None

def should_update_cookie(new_value, old_value, expiry_dt, days_threshold=3):
    if not new_value:
        return False
    if new_value != old_value:
        return True
    if expiry_dt:
        remaining = (expiry_dt - datetime.now()).total_seconds()
        if remaining < days_threshold * 24 * 3600:
            return True
    return False

def update_github_secret(secret_name, new_value):
    if not new_value:
        print(f"⚠️ 跳过更新 {secret_name}：新值为空")
        return False
    masked = new_value[:4] + "..." + new_value[-4:] if len(new_value) > 8 else "***"
    print(f"🔄 更新 Secret: {secret_name} (新值: {masked})")
    try:
        env = os.environ.copy()
        if GH_TOKEN:
            env["GH_TOKEN"] = GH_TOKEN
        proc = subprocess.run(
            ["gh", "secret", "set", secret_name, "--body", new_value],
            capture_output=True, text=True, timeout=30, check=False,
            env=env
        )
        if proc.returncode == 0:
            return True
        else:
            print(f"❌ 更新失败: {proc.stderr.strip()}")
            return False
    except Exception as e:
        print(f"❌ 异常: {e}")
        return False

# ---------- Discord OAuth 备用登录 ----------
DISCORD_CLIENT_ID   = "884382422530158623"
OAUTH_REDIRECT_URI  = "https://bot-hosting.net/login"
OAUTH_SCOPE         = "identify email guilds"
DISCORD_API         = "https://discord.com/api/v9/oauth2/authorize"
DISCORD_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)
STATE_RE = re.compile(r"[?&]state=([^&]+)")

def capture_discord_state(sb) -> str:
    print("🔎 获取 Discord OAuth state...")
    sb.uc_open_with_reconnect("https://bot-hosting.net/login/discord", reconnect_time=4)
    time.sleep(2)
    url = sb.get_current_url()
    if "discord.com" not in url:
        print(f"⚠️ 未跳转到 Discord 相关页面，当前 URL：{url}")
        return ""
    m = STATE_RE.search(url)
    if not m:
        print(f"❌ 未能从 URL 中解析出 state，当前 URL：{url}")
        return ""
    state = urllib.parse.unquote(m.group(1))
    print(f"✅ 已捕获 state")
    return state

def discord_authorize(state: str) -> str:
    query = urllib.parse.urlencode({
        "client_id":     DISCORD_CLIENT_ID,
        "response_type": "code",
        "redirect_uri":  OAUTH_REDIRECT_URI,
        "scope":         OAUTH_SCOPE,
        "state":         state,
    })
    authorize_url = f"{DISCORD_API}?{query}"
    referer = "https://discord.com/oauth2/authorize?" + query
    headers = {
        "accept":           "*/*",
        "authorization":    DC_TOKEN,
        "content-type":     "application/json",
        "origin":           "https://discord.com",
        "referer":          referer,
        "user-agent":       DISCORD_UA,
        "x-discord-locale": "zh-CN",
    }
    body = json.dumps({
        "permissions": "0",
        "authorize": True,
        "integration_type": 0,
        "location_context": {
            "guild_id": "10000",
            "channel_id": "10000",
            "channel_type": 10000,
        },
    })
    proxies = None
    _is_proxy = os.environ.get("IS_PROXY", "false").lower() == "true"
    _proxy_server = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    if _is_proxy:
        proxies = {"http": _proxy_server, "https": _proxy_server}

    try:
        resp = requests.post(authorize_url, headers=headers, data=body, proxies=proxies, timeout=20)
        if resp.status_code != 200:
            print(f"❌ Discord OAuth2 授权失败: HTTP {resp.status_code} - {resp.text[:300]}")
            return ""
        resp_data = resp.json()
    except Exception as e:
        print(f"❌ Discord OAuth2 授权异常: {e}")
        return ""

    location = resp_data.get("location", "")
    if not location:
        print(f"❌ 授权响应中未找到 location 字段: {resp_data}")
        return ""
    return location

def do_discord_login(sb) -> bool:
    print("\n🔑 通过 Discord Token 备用登录...")
    state = capture_discord_state(sb)
    if not state:
        sb.save_screenshot("login_no_state.png")
        return False
    location = discord_authorize(state)
    if not location:
        return False

    print("↩️ 携带授权码打开回调链接...")
    sb.uc_open_with_reconnect(location, reconnect_time=4)
    time.sleep(3)
    url = sb.get_current_url()

    if "/error/banned" in url:
        print("🚫 账号已被封禁")
        sb.save_screenshot("login_banned.png")
        return False

    for _ in range(30):
        url = sb.get_current_url()
        path = urllib.parse.urlparse(url).path
        if "bot-hosting.net" in url and path != "/login" and not path.startswith("/login/discord"):
            print(f"✅ Discord OAuth 登录成功！当前页面：{url}")
            return True
        time.sleep(0.5)

    print(f"❌ 登录超时，最终停留在：{url}")
    sb.save_screenshot("login_timeout.png")
    return False

# ---------- 账号密码登录 (推荐方式) ----------
def ensure_email_form(sb):
    """确保登录页邮箱与密码输入框已展开（需先点击 Continue with email 切换到密码表单）"""
    try:
        if sb.is_element_visible('input[type="password"]'):
            return
        for sel in [
            'button:contains("Continue with email")',
            'button:contains("Email")',
            'button[type="submit"]',
        ]:
            if sb.is_element_visible(sel):
                sb.click(sel)
                print(f"🖱️ 点击展开邮箱密码表单 ({sel})")
                break
        sb.sleep(5)
    except Exception:
        pass
    try:
        sb.wait_for_element_visible('input[type="password"]', timeout=15)
    except Exception:
        pass

def do_password_login(sb) -> bool:
    print(f"🌐 访问 {BASE_URL}/login")
    try:
        sb.open(f"{BASE_URL}/login")
        sb.wait_for_ready_state_complete()
        sb.sleep(3)

        ensure_email_form(sb)
        if not sb.is_element_visible('input[type="password"]'):
            print("⚠️ 未找到密码输入框，重新加载登录页...")
            sb.open(f"{BASE_URL}/login")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)
            ensure_email_form(sb)

        print("📧 填写邮箱...")
        sb.input('input[type="email"]', EMAIL)
        sb.sleep(1)

        print("🔑 填写密码...")
        sb.input('input[type="password"]', PASSWORD)
        sb.sleep(2)

        if wait_turnstile_present(sb):
            if not handle_turnstile(sb):
                print("❌ 登录界面的 Turnstile 验证失败，尝试兜底点击...")
                try:
                    sb.cdp.click_captcha()
                    sb.sleep(4)
                except Exception as e:
                    print(f"⚠️ 兜底点击失败: {e}")
        else:
            print("ℹ️ 登录页未检测到 Turnstile")

        sb.sleep(1)
        submitted = False
        for btn_sel in ['button[type="submit"]', 'button:contains("Sign In")', 'button:contains("Log in")']:
            try:
                if sb.is_element_visible(btn_sel):
                    sb.click(btn_sel)
                    submitted = True
                    print(f"🖱️ 提交登录 ({btn_sel})")
                    break
            except Exception:
                pass
        if not submitted:
            sb.click('button[type="submit"]')

        sb.sleep(6)
        sb.wait_for_ready_state_complete()

        # 访问账单页 (优先新版 /dash/billings, 兼容旧版 /a/billings)
        print(f"🌐 访问 {BASE_URL}/dash/billings ...")
        sb.open(f"{BASE_URL}/dash/billings")
        sb.wait_for_ready_state_complete()
        sb.sleep(3)
        current_url = sb.get_current_url()
        current_title = sb.get_title()
        print(f"📝 当前URL: {current_url}, Title: {current_title}")

        if "/billings" in current_url and "/login" not in current_url and "error=" not in current_url:
            print("✅ 密码登录成功，当前已到达账单页")
            return True

        # 备用回退 /a/billings
        sb.open(f"{BASE_URL}/a/billings")
        sb.wait_for_ready_state_complete()
        sb.sleep(3)
        current_url = sb.get_current_url()
        if "/billings" in current_url and "/login" not in current_url and "error=" not in current_url:
            print("✅ 密码登录成功 (/a/billings)，已到达账单页")
            return True

        print(f"❌ 密码登录后未到达账单页，当前URL: {current_url}")
        sb.save_screenshot("login_failed.png")
        return False
    except Exception as e:
        print(f"❌ 密码登录过程异常: {type(e).__name__}: {str(e)[:150]}")
        sb.save_screenshot("login_exception.png")
        return False

# ---------- 续期接口抓包与确认按钮控制 ----------
# Bot-Hosting 新版续期是前端 POST /api/billing/renew-free {turnstileToken}
# 失败原因只出现在响应体里（如 code=RENEW_AUTOMATED / 冷却中），页面不会显示在日志中。
FETCH_HOOK_JS = """
if (window.__renewNetInstalled) return 'installed';
window.__renewNetInstalled = true;
window.__renewNet = [];
var _f = window.fetch;
window.fetch = function (input, init) {
    var url = (typeof input === 'string') ? input : ((input && input.url) || '');
    var p = _f.apply(this, arguments);
    try {
        if (url.indexOf('/api/billing/renew-free') !== -1) {
            p.then(function (r) {
                r.clone().text().then(function (t) {
                    window.__renewNet.push({url: url, status: r.status, body: (t || '').slice(0, 800)});
                }).catch(function () {
                    window.__renewNet.push({url: url, status: r.status, body: '<unreadable>'});
                });
            }).catch(function (e) {
                window.__renewNet.push({url: url, status: 0, body: 'fetch-error: ' + e});
            });
        }
    } catch (e) {}
    return p;
};
return 'ok';
"""

DIALOG_BTN_JS = """
var d = document.querySelector('div[role="dialog"]');
if (!d) return '';
var bs = d.querySelectorAll('button');
for (var i = 0; i < bs.length; i++) {
    var cls = (typeof bs[i].className === 'string') ? bs[i].className : '';
    if (cls.indexOf('btn-primary') !== -1) {
        var r = bs[i].getBoundingClientRect();
        if (r.width < 10 || r.height < 5) return '';
        return JSON.stringify({disabled: !!bs[i].disabled, text: (bs[i].innerText || '').trim()});
    }
}
return '';
"""

DIALOG_ERR_JS = """
var d = document.querySelector('div[role="dialog"]');
if (!d) return '';
var e = d.querySelector('[role="alert"], .bd-note.err');
return e ? (e.innerText || '').trim() : '';
"""

def _install_fetch_hook(sb):
    try:
        js(sb, FETCH_HOOK_JS, "")
    except Exception as e:
        print(f"⚠️ 安装接口抓包钩子失败: {e}")

def _read_renew_net(sb):
    raw = js(sb, "var a = window.__renewNet || []; return a.length ? JSON.stringify(a[a.length - 1]) : '';", "")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None

def _wait_renew_response(sb, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rec = _read_renew_net(sb)
        if rec:
            return rec
        time.sleep(1)
    return None

def _read_dialog_error(sb):
    try:
        return (js(sb, DIALOG_ERR_JS, "") or "").strip()
    except Exception:
        return ""

def _wait_confirm_enabled_and_click(sb, timeout=30) -> bool:
    """Turnstile 通过后按钮才从 disabled 解除；必须等它真的可点，否则点了也发不出请求。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = js(sb, DIALOG_BTN_JS, "")
        info = None
        if raw:
            try:
                info = json.loads(raw)
            except Exception:
                info = None
        if info:
            if info.get("disabled"):
                print(f"⏳ 续期按钮仍禁用，等待 Turnstile 回调... ('{info.get('text', '')}')")
            else:
                print(f"🖱️ 点击续期确认按钮: '{info.get('text', '')}'")
                try:
                    sb.click('div[role="dialog"] button.btn-primary', timeout=5)
                    return True
                except Exception as e:
                    print(f"⚠️ 常规点击失败，改用 JS 触发: {e}")
                    ok = js(sb, "var d=document.querySelector('div[role=\"dialog\"]');"
                                "var b=d&&d.querySelector('button.btn-primary');"
                                "if(b){b.click();return true;}return false;", False)
                    return bool(ok)
        time.sleep(1.5)
    return False

# ---------- 主流程 ----------
def main():
    print("#" * 28)
    print("   Bot-hosting 自动续期")
    print("#" * 28)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true" 

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        sb_kwargs["proxy"] = PROXY_SERVER
    else:
        print("🍭 未使用代理，直连访问")

    global _LOGIN_METHOD, _USER_DISPLAY_NAME

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        login_ok = False

        # 1. 优先使用 账号密码登录 (推荐方式, 不受 Token 过期影响)
        if EMAIL and PASSWORD:
            _LOGIN_METHOD = "PASSWORD"
            print("\n🚀 正在尝试账号密码登录...")
            for attempt in range(1, 3):
                if do_password_login(sb):
                    login_ok = True
                    break
                if attempt < 2:
                    print("🔄 登录重试第 2 次...")
                    sb.sleep(3)

        # 2. 备用方式: SESSION_TOKEN Cookie 登录
        if not login_ok and SESSION_TOKEN:
            _LOGIN_METHOD = "SESSION_TOKEN"
            print("\n🚀 尝试 SESSION_TOKEN Cookie 登录...")
            sb.open(f"{BASE_URL}/")
            sb.wait_for_ready_state_complete()
            sb.sleep(2)

            print("📝 注入 Cookie...")
            for name, value in COOKIES.items():
                if value:
                    sb.add_cookie({"name": name, "value": value, "domain": "bot-hosting.net"})

            print(f"🌐 访问 {BASE_URL}/dash/billings ...")
            sb.open(f"{BASE_URL}/dash/billings")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)
            current_url = sb.get_current_url()

            if "/billings" not in current_url:
                sb.open(f"{BASE_URL}/a/billings")
                sb.wait_for_ready_state_complete()
                sb.sleep(3)
                current_url = sb.get_current_url()

            if "/billings" in current_url and "/login" not in current_url and "error=" not in current_url:
                login_ok = True
                print("✅ SESSION_TOKEN 登录成功，已到达账单页")
            else:
                print(f"❌ SESSION_TOKEN 登录失败，当前 URL: {current_url}")

        # 3. 备用方式: Discord OAuth 登录
        if not login_ok and DC_TOKEN:
            _LOGIN_METHOD = "Discord Token"
            print("\n🔄 尝试 Discord OAuth 登录...")
            if do_discord_login(sb):
                sb.open(f"{BASE_URL}/dash/billings")
                sb.wait_for_ready_state_complete()
                sb.sleep(3)
                current_url = sb.get_current_url()
                if "/billings" not in current_url:
                    sb.open(f"{BASE_URL}/a/billings")
                    sb.wait_for_ready_state_complete()
                    sb.sleep(3)
                    current_url = sb.get_current_url()
                if "/billings" in current_url:
                    login_ok = True
                    print("✅ Discord OAuth 登录成功，已到达账单页")
                else:
                    print(f"❌ Discord OAuth 登录后未到达账单页，当前 URL: {current_url}")
            else:
                print("❌ Discord OAuth 登录失败")

        if not login_ok:
            error_msg = f"{_LOGIN_METHOD} 登录失败"
            print(f"❌ 所有尝试的登录方式均失败: {error_msg}")
            send_telegram_message(format_notification("❌ 登录失败", error=error_msg))
            return 1

        # 尝试提取用户展示名称 (工作区或用户名)
        try:
            js_extract_user = """
                return (() => {
                    const aside = document.querySelector('aside, nav, [class*="sidebar"]');
                    if (aside) {
                        const m = (aside.innerText || '').match(/([^\n]+'s Workspace)/);
                        if (m) return m[1];
                    }
                    const elems = Array.from(document.querySelectorAll('span, p, div, button'));
                    const ws = elems.find(e => (e.innerText || '').includes("'s Workspace"));
                    if (ws) return ws.innerText.trim();
                    return '';
                })()
            """
            u = sb.execute_script(js_extract_user)
            if u and u.strip():
                _USER_DISPLAY_NAME = u.strip()
                print(f"👤 检测到用户: {_USER_DISPLAY_NAME}")
        except Exception:
            pass

        # 提取当前到期日期
        sb.sleep(2)
        try:
            page_source = sb.get_page_text() + "\n" + sb.get_page_source()
        except Exception:
            page_source = sb.get_page_source()
        current_expiry = get_expiry_from_dom(sb) or extract_expiry_date(page_source)
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}")
        else:
            print("⚠️ 未能提取当前到期日期")

        # 寻找外部续期按钮及倒计时
        outer_renew_selector = None
        countdown_text = None
        possible_selectors = [
            'button:contains("Renew free plan")',
            'button:contains("Renew")',
            'button[type="button"]:contains("Renew")',
            '[class*="btn btn-primary btn-sm"]',
            'button.btn-primary',
            'a:contains("Renew")',
            '[class*="renew" i]',
        ]

        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    button_text = sb.get_text(selector)
                    # "Renew in HH:MM:SS" 或 "Renewal cooldown HH:MM:SS" 表示冷却中
                    match = re.search(r"(?:Renew in|Renewal cooldown)\s*[:\-]?\s*(\d{1,2}:\d{2}:\d{2})", button_text, re.I)
                    if match:
                        countdown_text = match.group(1)
                        print(f"⏳ 续期冷却中，未到续期时间: '{button_text}'")
                        break
                    elif "Renew" in button_text and "in" not in button_text.lower():
                        outer_renew_selector = selector
                        print(f"✅ 续期按钮可用: '{button_text}'")
                        break
            except Exception:
                pass

        # 点击外部续期按钮，处理弹窗与验证
        exit_code = 0
        if outer_renew_selector:
            renew_resp = None
            last_error = ""
            cooldown_hit = False
            for attempt in range(1, 4):
                print(f"🔄 [第 {attempt}/3 轮] 打开续期弹窗并处理验证...")
                try:
                    if attempt > 1:
                        sb.refresh()
                        sb.wait_for_ready_state_complete()
                        sb.sleep(3)
                        if not sb.is_element_visible(outer_renew_selector):
                            for sel in possible_selectors:
                                try:
                                    if sb.is_element_visible(sel):
                                        txt = sb.get_text(sel)
                                        if "Renew" in txt and "in" not in txt.lower():
                                            outer_renew_selector = sel
                                            break
                                except Exception:
                                    pass
                        if not sb.is_element_visible(outer_renew_selector):
                            last_error = "刷新后找不到续期按钮"
                            break
                    sb.sleep(2)
                    sb.click(outer_renew_selector)
                    sb.sleep(10)  # 等待模态框及 Turnstile 加载
                except Exception as e:
                    last_error = f"点击续期按钮失败: {e}"
                    print(f"❌ {last_error}")
                    continue

                # 处理弹窗中的 Turnstile
                turnstile_passed = True
                if wait_turnstile_present(sb, timeout=20):
                    turnstile_passed = handle_turnstile(sb)
                    if not turnstile_passed:
                        print("❌ Turnstile 验证失败，尝试兜底点击...")
                        for fallback_name in ("uc_gui_click_captcha",):
                            if hasattr(sb, fallback_name):
                                try:
                                    getattr(sb, fallback_name)()
                                    sb.sleep(4)
                                    turnstile_passed = bool(turnstile_token(sb))
                                    if turnstile_passed:
                                        break
                                except Exception as e:
                                    print(f"⚠️ {fallback_name} 兜底点击失败: {e}")
                        if not turnstile_passed:
                            try:
                                sb.cdp.click_captcha()
                                sb.sleep(4)
                                turnstile_passed = bool(turnstile_token(sb))
                            except Exception as e:
                                print(f"⚠️ cdp.click_captcha 兜底点击失败: {e}")
                else:
                    print("ℹ️ 弹窗内未检测到 Turnstile")

                if not turnstile_passed:
                    last_error = "Turnstile 验证未通过"
                    print(f"❌ {last_error}（第 {attempt} 轮）")
                    sb.save_screenshot(f"turnstile_failed_{attempt}.png")
                    continue

                # 先装接口抓包钩子，再点确认按钮：续期失败的真实原因只在响应体里
                _install_fetch_hook(sb)
                print("⏳ 等待确认按钮解除禁用并点击...")
                if not _wait_confirm_enabled_and_click(sb, timeout=30):
                    last_error = "续期确认按钮始终处于禁用状态（Turnstile 可能未真正通过）"
                    print(f"❌ {last_error}")
                    sb.save_screenshot(f"modal_button_failed_{attempt}.png")
                    continue

                resp = _wait_renew_response(sb, timeout=30)
                dialog_err = _read_dialog_error(sb)
                if resp is None:
                    last_error = dialog_err or "未捕获到 /api/billing/renew-free 响应（按钮可能未真正提交）"
                    print(f"⚠️ {last_error}")
                    try:
                        dlg_txt = js(sb, "var d=document.querySelector('div[role=\"dialog\"]');"
                                         "return d ? (d.innerText || '').slice(0, 600) : '(no dialog)';", "")
                        print(f"🧾 弹窗内容: {dlg_txt}")
                    except Exception:
                        pass
                    continue

                status = resp.get("status")
                body = str(resp.get("body") or "")
                print(f"📡 POST /api/billing/renew-free -> HTTP {status} | {body[:400]}")
                if status == 200:
                    renew_resp = resp
                    break

                last_error = dialog_err or f"HTTP {status}: {body[:200]}"
                print(f"❌ 服务端拒绝续期: {last_error}")
                if "Already renewed recently" in (body + " " + dialog_err) or "cooldown" in (body + " " + dialog_err).lower():
                    cooldown_hit = True
                    last_error = "服务端提示仍在冷却期（Already renewed recently），本轮无需续期"
                    print(f"⏳ {last_error}")
                    break
                if "RENEW_AUTOMATED" in body:
                    last_error = "被判定为自动化续期 (RENEW_AUTOMATED)：出口 IP / 浏览器指纹被风控，需换干净节点"
                    print("🛑 命中 RENEW_AUTOMATED，停止重试")
                    break

            if renew_resp:
                print("⏳ 等待页面刷新并核对新的到期时间...")
                sb.sleep(4)
                try:
                    sb.refresh()
                    sb.wait_for_ready_state_complete()
                except Exception:
                    pass
                sb.sleep(4)

                try:
                    new_page_text = sb.get_page_text() + "\n" + sb.get_page_source()
                except Exception:
                    new_page_text = sb.get_page_source()

                new_expiry = get_expiry_from_dom(sb) or extract_expiry_date(new_page_text)
                new_match = re.search(r"(?:Renewal cooldown|Renew in)\s*[:\-]?\s*(\d{1,2}:\d{2}:\d{2})", new_page_text, re.I)
                api_body = str(renew_resp.get("body") or "")[:300]
                if new_match:
                    new_countdown = new_match.group(1)
                    print(f"✅ 续期成功！新的倒计时: {new_countdown}")
                    if new_expiry:
                        print(f"📅 新的到期日期: {new_expiry}")
                    send_telegram_message(
                        format_notification(
                            "✅ 续期成功",
                            extra=f"⏱️ 下次可续期: {format_countdown(new_countdown)}后",
                            expiry_date=new_expiry or "（未获取到）"
                        )
                    )
                elif new_expiry and new_expiry != current_expiry:
                    print(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
                    send_telegram_message(
                        format_notification(
                            "✅ 续期成功",
                            extra="到期日期已更新",
                            expiry_date=new_expiry
                        )
                    )
                else:
                    print(f"✅ 接口返回 200，但页面到期日期未变化（{api_body}）")
                    send_telegram_message(
                        format_notification(
                            "✅ 续期成功",
                            extra=f"接口已确认续期，页面日期未刷新: {api_body}",
                            expiry_date=new_expiry or current_expiry or "（未获取到）"
                        )
                    )
            else:
                if cooldown_hit:
                    print(f"⏳ {last_error}")
                    send_telegram_message(
                        format_notification(
                            "⏳ 未到续期时间",
                            extra=last_error,
                            expiry_date=current_expiry or "（未获取到）"
                        )
                    )
                else:
                    exit_code = 1
                    print(f"❌ 续期失败: {last_error}")
                    sb.save_screenshot("renew_failed.png")
                    send_telegram_message(
                        format_notification(
                            "❌ 续期失败",
                            extra="接口与页面均未确认续期",
                            error=last_error or "未知错误",
                            expiry_date=current_expiry or "（未获取到）"
                        )
                    )

        else:
            if countdown_text:
                friendly = format_countdown(countdown_text)
                print(f"⏳ 未到续期时间，倒计时: {countdown_text} ({friendly})")
                send_telegram_message(
                    format_notification(
                        "⏳ 未到续期时间",
                        extra=f"⏱️ 可续期时间: {friendly}后",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            else:
                exit_code = 1
                print("ℹ️ 未找到续期按钮或倒计时，状态未知")
                send_telegram_message(
                    format_notification(
                        "ℹ️ 无需续期",
                        extra="当前状态未知，请手动检查",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
        # 检查 SESSION_TOKEN 是否需要更新到 GitHub Secrets
        if SESSION_TOKEN or _LOGIN_METHOD in ("Discord Token", "PASSWORD"):
            new_token, token_expiry = get_cookie_info(sb, "session_token")
            old_token = SESSION_TOKEN
            if should_update_cookie(new_token, old_token, token_expiry):
                print("🔄 检测到新 session_token")
                if GH_TOKEN:
                    if update_github_secret("SESSION_TOKEN", new_token):
                        print("✅ SESSION_TOKEN 自动更新成功")
                    else:
                        print("⚠️ 更新失败，请检查 GH_TOKEN 权限")
                else:
                    print("ℹ️ 未设置 GH_TOKEN，跳过自动更新 Secret")

        print("🏁 脚本执行完毕")
        return exit_code

if __name__ == "__main__":
    sys.exit(main())
