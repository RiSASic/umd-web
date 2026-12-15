"""Check only the submitted site's credentials, independent of saved sessions."""
from pathlib import Path

from fastapi import HTTPException

from app import core, login_check, secure_store
from app.config import DATA

SITES = {"x": "x.com", "youtube": "youtube.com"}


def verify(site, cookies, settings):
    key = SITES[site]
    if not cookies or any(not login_check.match(c.domain, key) for c in cookies):
        raise HTTPException(400, f"请仅导出 {key} 当前站点的 cookies.txt")
    if not login_check.login_cookies(key, cookies):
        raise HTTPException(400, "缺少有效的登录信息，请重新登录后导出当前网站。")
    opts = core.base_options(settings, core._Logger(), url=f"https://{key}/")
    opts.pop("cookiefile", None)
    with core.yt().YoutubeDL(opts, auto_init=False) as ydl:
        jar = ydl.cookiejar
        jar.clear()
        for cookie in cookies:
            jar.set_cookie(cookie)
        result = login_check.check(key, None, saved=True, force=True, net=login_check._Net(ydl=ydl))
    if result.offline:
        raise HTTPException(503, "无法连接平台，请检查网络与平台代理。")
    if result.state == login_check.BAD:
        raise HTTPException(400, "平台拒绝了该授权，请在官网重新登录后导出。")
    if result.state != login_check.OK:
        raise HTTPException(422, "平台未确认登录，可能需要在官网完成安全验证。")
    return {"valid": True, "who": result.who, "network": "已连接"}


def status(site, settings):
    if site not in SITES:
        raise HTTPException(404, "不支持的平台")
    path = Path(DATA) / "cookies" / f"{site}.bin"
    if not path.is_file():
        return {"saved": False, "network": "未检测"}
    method = "browser" if site == "x" and (Path(DATA) / "secrets" / "x-method.bin").exists() else "file"
    try:
        return {"saved": True, "method": method, **verify(site, secure_store.load_cookies(str(path)), settings)}
    except HTTPException as exc:
        return {"saved": True, "method": method, "valid": False, "message": exc.detail,
                "network": "连接失败" if exc.status_code == 503 else "未确认"}


def authorize_x(settings):
    """Explicit opt-in for UMD's X-only browser. No user-supplied profile paths."""
    profile = Path("/run/umd-x")
    if not (profile / "cookies.sqlite").is_file() or Path("/run/umd-x-control/logout").exists():
        raise HTTPException(409, "请先在专用浏览器完成 X 登录，再确认授权。")
    opts = core.base_options(settings, core._Logger(), url="https://x.com/")
    opts.pop("cookiefile", None)
    opts["cookiesfrombrowser"] = ("firefox", str(profile))
    try:
        with core.yt().YoutubeDL(opts, auto_init=False) as browser:
            cookies = [c for c in browser.cookiejar if login_check.match(c.domain, "x.com")]
    except Exception:
        raise HTTPException(503, "专用浏览器正在初始化，请等待登录完成后重试。") from None
    if not login_check.login_cookies("x.com", cookies):
        raise HTTPException(409, "尚未检测到有效的 X 登录，请在专用浏览器完成登录。")
    result = verify("x", cookies, settings)
    secure_store.write(str(Path(DATA) / "cookies" / "x.bin"), secure_store.dump_cookies(cookies).encode())
    secure_store.write(str(Path(DATA) / "secrets" / "x-method.bin"), b"browser")
    return {**result, "method": "browser"}


def clear_browser(keep_method=False):
    control = Path("/run/umd-x-control")
    if control.is_dir():
        (control / "logout").touch()
    if not keep_method:
        secure_store.remove(str(Path(DATA) / "secrets" / "x-method.bin"))
