"""School browser login, following USTB_Chat2API's cli.py; credentials use DPAPI.

Copyright (c) 2026 yhcps. Adapted under MIT; see USTB_Chat2API-LICENSE.txt.
"""

import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import secrets
import subprocess
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import httpx
from websocket import WebSocketException, create_connection

ORIGIN = "https://agent.ouc.edu.cn"
CHAT_URL = ORIGIN + "/page/front/Mdefault/chat?app=2"
ROOT = Path(__file__).resolve().parent
SESSION_FILE = ROOT / "school-session.xml"
BROWSER_PORT = 9238
MARKER = ROOT / "browser-session.json"
PROFILE = ROOT / ".browser-profile"


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, protect):
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = DataBlob()
    api = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not api(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def load_cookie(path=SESSION_FILE):
    root = ET.parse(path).getroot()
    secure = next(item for item in root.iter() if item.tag.rsplit("}", 1)[-1] == "SS")
    return _dpapi(bytes.fromhex(secure.text), False).decode("utf-16-le")


def save_cookie(cookie, path=SESSION_FILE):
    encrypted = _dpapi(cookie.encode("utf-16-le"), True).hex()
    xml = ('<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
           f'<SS>{encrypted}</SS></Objs>')
    path = Path(path)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".new")
    temporary.write_text(xml, encoding="utf-8")
    temporary.replace(path)


def verify_cookie(cookie):
    with httpx.Client(trust_env=False, timeout=15) as client:
        response = client.get(ORIGIN + "/site/ai/compose_detail", params={"id": 2},
                              headers={"Cookie": cookie})
        response.raise_for_status()
        data = response.json()
        return data.get("e") == 0 and isinstance(data.get("d"), dict) and data["d"].get("is_usable") == 1


def browser_info():
    with httpx.Client(trust_env=False, timeout=2) as client:
        response = client.get(f"http://127.0.0.1:{BROWSER_PORT}/json/version")
        response.raise_for_status()
        return response.json()


def browser_cookie():
    # Connect only to the dedicated browser instance launched by this helper.
    if not MARKER.is_file():
        return None
    saved = json.loads(MARKER.read_text(encoding="utf-8"))
    info = browser_info()
    if info.get("webSocketDebuggerUrl") != saved.get("webSocketDebuggerUrl"):
        return None
    address = urlsplit(info["webSocketDebuggerUrl"])
    if address.scheme != "ws" or address.hostname not in ("127.0.0.1", "localhost") or address.port != BROWSER_PORT:
        return None
    try:
        ws = create_connection(info["webSocketDebuggerUrl"], timeout=3, suppress_origin=True,
                               http_no_proxy=["127.0.0.1", "localhost"])
    except (WebSocketException, OSError):
        return None
    try:
        ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
        while True:
            message = json.loads(ws.recv())
            if message.get("id") == 1:
                break
    except (WebSocketException, OSError, ValueError):
        return None
    finally:
        ws.close()
    cookies = []
    for item in message.get("result", {}).get("cookies", []):
        domain = item["domain"].lstrip(".").lower()
        if domain not in ("agent.ouc.edu.cn", "ouc.edu.cn"):
            continue
        if not "/site/ai/compose_detail".startswith(item.get("path", "/")):
            continue
        if item.get("expires", -1) > 0 and item["expires"] <= time.time():
            continue
        cookies.append(item["name"] + "=" + item["value"])
    result = "; ".join(cookies)
    return result if "cookie_vjuid_login=" in result else None


def launch_browser():
    try:
        info = browser_info()
    except httpx.HTTPError:
        info = None
    if info:
        if MARKER.is_file() and info.get("webSocketDebuggerUrl") == json.loads(
                MARKER.read_text(encoding="utf-8")).get("webSocketDebuggerUrl"):
            return
        raise RuntimeError("登录浏览器端口已被其他程序占用。")
    candidates = [Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                  Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
                  Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")]
    executable = next((path for path in candidates if path.is_file()), None)
    if executable is None:
        raise RuntimeError("未找到 Edge 或 Chrome，请使用手动更新学校登录入口。")
    subprocess.Popen([str(executable), f"--remote-debugging-port={BROWSER_PORT}",
                      "--remote-debugging-address=127.0.0.1", f"--user-data-dir={PROFILE}",
                      "--no-first-run", "--no-default-browser-check", CHAT_URL])
    for _ in range(50):
        try:
            info = browser_info()
            MARKER.write_text(json.dumps({"webSocketDebuggerUrl": info["webSocketDebuggerUrl"]}), encoding="utf-8")
            return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError("登录浏览器启动超时。")


def main():
    parser = argparse.ArgumentParser(description="OUC school browser login")
    parser.add_argument("--session-file", type=Path, default=SESSION_FILE)
    args = parser.parse_args()
    launch_browser()
    print("请在专用浏览器窗口完成学校登录；程序会验证并加密保存 Cookie。", flush=True)
    deadline = time.monotonic() + 300
    last_cookie = None
    while time.monotonic() < deadline:
        try:
            cookie = browser_cookie()
            if cookie and cookie != last_cookie:
                last_cookie = cookie
                if verify_cookie(cookie):
                    save_cookie(cookie, args.session_file)
                    print("LOGIN_OK：已验证并更新加密凭证；运行中的 API 会自动加载。", flush=True)
                    return
        except (httpx.HTTPError, OSError, ValueError):
            pass
        time.sleep(5)
    raise SystemExit("等待学校登录超时，原有凭证保持不变。")


if __name__ == "__main__":
    main()
