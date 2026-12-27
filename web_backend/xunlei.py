"""Ephemeral browser contexts for upstream Xunlei RPC. Only encrypted state persists."""
import asyncio
import base64
import os
import re
import secrets
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from pathlib import Path

from playwright.async_api import async_playwright
from app import secure_store
from app.config import DATA

ORIGIN = "https://pan.xunlei.com"
SCRIPT = (Path(__file__).parents[1] / "app/xunlei_web.js").read_text("utf8")
login_lock = asyncio.Lock()
active = {}
jobs = {}


def path(key):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("无效登录标识")
    return os.path.join(DATA, "secrets", f"xunlei-{key}.bin")


@asynccontextmanager
async def browser(state=None):
    async with async_playwright() as pw:
        b = await pw.chromium.launch(executable_path="/usr/bin/chromium-headless-shell",
                                     env={"HOME": "/dev/shm", "TMPDIR": "/dev/shm"},
                                     args=["--disable-background-networking", "--disable-sync"])
        try:
            ctx = await b.new_context(storage_state=state, accept_downloads=False,
                                      viewport={"width": 1100, "height": 760})
            yield await ctx.new_page()
        finally:
            await b.close()


async def execute(q):
    key = q.get("profile", "")
    if q["op"] == "forget":
        Path(path(key)).unlink(missing_ok=True)
        return {"status": "OK"}
    state = secure_store.read_json(path(key)) if key else None
    if key and not state:
        return {"error": "login"}
    url = ORIGIN + "/"
    if q["op"] in ("list", "link", "stage"):
        share = q.get("shareId", "")
        if not re.fullmatch("[A-Za-z0-9_-]{6,128}", share):
            return {"error": "origin"}
        url += "s/" + share
    async with browser(state) as page:
        await page.goto(url, wait_until="domcontentloaded")
        if not page.url.startswith(ORIGIN + "/"):
            return {"error": "origin"}
        result = await page.evaluate(SCRIPT, {k: v for k, v in q.items() if k not in ("profile", "id")})
        if key and not result.get("error") and Path(path(key)).exists():
            secure_store.write_json(path(key), await page.context.storage_state(indexed_db=True))
        return result


async def respond(pan, q):
    rid = q["id"]
    if q["op"] == "cancel":
        if rid in jobs:
            jobs[rid].cancel()
        return
    jobs[rid] = asyncio.current_task()
    try:
        result = await asyncio.wait_for(execute(q), 68)
    except Exception:
        result = {"error": "browser"}
    finally:
        jobs.pop(rid, None)
    await asyncio.to_thread(pan.call, "xunleiWebReply", {"id": rid, "webResult": result})


async def close(key):
    item = active.pop(key, None)
    if item:
        item[2].cancel()
        await item[0].__aexit__(None, None, None)


async def login(pan, key="", cookie="", x=None, y=None, cancel=False):
    async with login_lock:
        if cancel:
            await close(key)
            return {}
        if not key:
            for old in list(active):
                await close(old)
            key = secrets.token_hex(16)
            cm = browser()
            page = await cm.__aenter__()
            timer = asyncio.get_running_loop().call_later(180, lambda: asyncio.create_task(close(key)))
            active[key] = cm, page, timer
            if cookie:
                parsed = SimpleCookie(cookie)
                if not parsed:
                    await close(key)
                    raise ValueError("Cookie 格式错误")
                await page.context.add_cookies([dict(name=k, value=v.value, url=ORIGIN + "/") for k,v in parsed.items()])
            await page.goto(ORIGIN + "/", wait_until="domcontentloaded")
        if key not in active:
            raise ValueError("登录已超时")
        page = active[key][1]
        if x is not None and y is not None:
            await page.mouse.click(x, y)
        if page.url.startswith(ORIGIN + "/") and await page.evaluate("() => !!window.$nuxt?.$store?.getters['users/isLogin']"):
            secure_store.write_json(path(key), await page.context.storage_state(indexed_db=True))
            await close(key)
            await asyncio.to_thread(pan.call, "loginToken", {"provider":"xunlei", "token":key}, 80)
            return {"done": True}
        png = await page.screenshot()
        return {"key": key, "image": "data:image/png;base64," + base64.b64encode(png).decode()}
