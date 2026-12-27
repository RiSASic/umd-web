"""Download-only policy. The pan queue owns shared slots and byte accounting."""
import asyncio
import datetime as dt
import ipaddress
import os
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import psutil
from pydantic import BaseModel, Field, field_validator

from app.config import DATA
from . import storage, outbound

FILE = Path(DATA) / "traffic.json"
CLOCK = ZoneInfo("Asia/Shanghai")
TIME = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
PLATFORMS = list(dict.fromkeys([x.lower() for x in outbound.PLATFORMS] + ["mega","pan123","pikpak","torrent","direct"]))


class Binding(BaseModel):
    device: str = Field("", max_length=64)
    address: str = Field("", max_length=64)


class Policy(BaseModel):
    mode: Literal["auto","normal","alternate"] = "auto"
    down: int = Field(0, ge=0, le=10**8)
    up: int = Field(0, ge=0, le=10**8)
    altDown: int = Field(512, ge=0, le=10**8)
    altUp: int = Field(128, ge=0, le=10**8)
    perTask: int = Field(0, ge=0, le=10**8)
    days: list[int] = []
    start: str = Field("22:00", pattern=TIME)
    end: str = Field("07:00", pattern=TIME)
    parses: int = Field(4, ge=1, le=6)
    retries: int = Field(3, ge=0, le=20)
    delay: int = Field(5, ge=1, le=3600)
    reserve: int = Field(512, ge=0, le=10**9)
    stage: str = ""
    routes: dict[str,Binding] = {"default":Binding()}

    @field_validator("days")
    @classmethod
    def valid_days(cls, value):
        if any(d not in range(7) for d in value):
            raise ValueError("星期无效")
        return sorted(set(value))

    @field_validator("routes")
    @classmethod
    def valid_routes(cls, value):
        if "default" not in value or set(value)-set(PLATFORMS+["default"]):
            raise ValueError("平台无效")
        return value

    def alternate(self, now):
        if self.mode != "auto":
            return self.mode == "alternate"
        day, clock = now.weekday(), now.strftime("%H:%M")
        if self.start <= self.end:
            return day in self.days and self.start <= clock < self.end
        return ((clock >= self.start and day in self.days) or
                (clock < self.end and (day-1)%7 in self.days))


def interfaces():
    stats = psutil.net_if_stats()
    return {name:dict(up=bool(stats.get(name) and stats[name].isup),
                      ips=[a.address.split("%")[0] for a in addrs if a.family in (socket.AF_INET,socket.AF_INET6)])
            for name,addrs in psutil.net_if_addrs().items()}


def resolve(b, nets):
    dev, addr = b.device, b.address
    if not dev and not addr:
        return {}
    candidates = [(name,ip) for name,n in nets.items() if n["up"] and (not dev or dev==name)
                  for ip in n["ips"] if not addr or addr==ip or addr==f"IPv{ipaddress.ip_address(ip).version}"]
    if not candidates:
        return {"invalid":True}
    if addr in ("IPv4","IPv6"):
        addr = "0.0.0.0" if addr=="IPv4" else "::"
    elif addr and not dev:
        dev = candidates[0][0]
    return {"device":dev,"address":addr}


class Traffic:
    def __init__(self, svc):
        self.svc = svc
        self.cfg = Policy.model_validate_json(FILE.read_bytes()) if FILE.exists() else Policy()
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.policy = {}
        self.sent = None
        self.active = {}
        self.last = {}
        self.parsing = 0
        self.error = ""

    def save(self, cfg):
        with self.lock:
            if cfg.stage:
                path = storage.resolve_authorized_dir(cfg.stage,create=True)
                dest = Path(self.svc.settings.download_dir)
                if path == dest or path.stat().st_dev != dest.stat().st_dev:
                    raise ValueError("未完成目录须与完成目录不同且在同一文件系统")
                cfg.stage = str(path)
            tmp = FILE.with_suffix(".tmp")
            tmp.write_text(cfg.model_dump_json())
            tmp.replace(FILE)
            self.cfg = cfg
            return self.refresh()

    def route(self, platform):
        routes = self.policy.get("routes",{})
        return routes.get(platform,routes.get("default",{}))

    def refresh(self):
        with self.lock:
            cfg, settings = self.cfg, self.svc.settings
            now = dt.datetime.now(CLOCK)
            alt = cfg.alternate(now)
            nets = interfaces()
            free = shutil.disk_usage(settings.download_dir).free >> 20
            if cfg.stage:
                try:
                    storage.resolve_authorized_dir(cfg.stage)
                    free = min(free,shutil.disk_usage(cfg.stage).free >> 20)
                except (OSError,ValueError):
                    free = -1
            policy = dict(down=(cfg.altDown if alt else cfg.down)*1024,
                          up=(cfg.altUp if alt else cfg.up)*1024,perTask=cfg.perTask*1024,
                          slots=settings.max_concurrent,connections=settings.connections,
                          retries=cfg.retries,delay=cfg.delay,stage=cfg.stage,blocked=free<cfg.reserve,
                          routes={k:resolve(v,nets) for k,v in cfg.routes.items()})
            self.policy = policy
            for key,(platform,route,pause) in list(self.active.items()):
                if policy["blocked"] or route!=self.route(platform):
                    pause()
            pan = self.svc.pan
            if not pan.alive:
                self.sent = None
                self.error = "共享调度器离线，下载暂停"
            elif self.sent != (pan.proc,policy):
                try:
                    pan.call("webPolicy",{"policy":policy},timeout=2)
                    self.sent = (pan.proc,policy)
                    self.error = ""
                except Exception as e:
                    self.error = str(e)
            ns = os.stat("/proc/self/ns/net").st_ino
            return dict(config=cfg.model_dump(),active=policy,alternate=alt,free=free,
                        clock=now.strftime("%a %H:%M:%S"),interfaces=nets,platforms=PLATFORMS,
                        namespace=f'{"Host" if ns==4026531840 else "容器网络"} · netns {ns}',
                        last=self.last.copy(),error=self.error)

    def run(self):
        while not self.stop.is_set():
            try:
                self.refresh()
            except Exception as e:
                self.error = str(e)
            self.stop.wait(1)

    def parse(self, fn, *args):
        while not self.stop.is_set():
            with self.lock:
                if self.parsing < self.cfg.parses:
                    self.parsing += 1
                    break
            time.sleep(.1)
        else:
            return
        try:
            return fn(*args)
        finally:
            with self.lock:
                self.parsing -= 1

    def budget(self, key, action, n=0):
        return self.svc.pan.call("webBudget",dict(id=key,action=action,amount=n),timeout=4)

    def acquire(self,key,platform,pause,stopped,unsupported=False,once=False):
        while not stopped() and not self.stop.is_set():
            with self.lock:
                route = self.route(platform)
                if self.policy.get("blocked"):
                    raise ValueError("磁盘剩余空间低于预留值")
                if route.get("invalid") or (route and unsupported):
                    raise ValueError("指定出口不可用或此下载方式不支持绑定")
                if self.error and not self.sent:
                    raise ValueError(self.error)
                if self.sent and self.budget(key,"acquire"):
                    self.active[key] = (platform,route,pause)
                    return route
            if once:
                return None
            time.sleep(.12)
        raise InterruptedError("任务已暂停")

    def release(self,key):
        with self.lock:
            if self.active.pop(key,None):
                try:
                    self.budget(key,"release")
                except RuntimeError as exc:
                    self.error = str(exc)

    def charge(self,key,n,stopped):
        while n>0:
            policy = self.policy
            if not policy["down"] and not policy["perTask"]:
                return
            if stopped():
                raise InterruptedError("已停止")
            rate = min(v for v in (policy["down"],policy["perTask"]) if v)
            size = min(n,65536,max(1024,rate//16))
            delay = self.budget(key,"take",size)/1e6
            until = time.monotonic()+delay
            while time.monotonic()<until:
                if stopped():
                    raise InterruptedError("已停止")
                if not self.policy["down"] and not self.policy["perTask"]:
                    break
                time.sleep(min(.08,max(0,until-time.monotonic())))
            n -= size

    def attach(self,ydl,task):
        key = f"v{task.id}"
        platform,route,_ = self.active[key]
        if route:
            handlers = ydl._request_director.handlers
            handler = handlers["Requests"]
            handlers.clear()
            handlers["Requests"] = handler
            handler.source_address = route["address"] or None
            create = handler._create_instance
            def bound(*args,**kwargs):
                session = create(*args,**kwargs)
                for adapter in session.adapters.values():
                    if route["device"]:
                        options = [(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,route["device"].encode())]
                        adapter._pm_args["socket_options"] = options
                        adapter.poolmanager.connection_pool_kw["socket_options"] = options
                return session
            handler._create_instance = bound
        original = ydl.urlopen
        def open_media(req):
            if task._stop and task._stop!="finish":
                raise InterruptedError()
            response = original(req)
            try:
                sock = response.fp._connection.sock or response.fp._fp.fp.raw._sock
                self.last[platform] = str(sock.getsockname()[0])
            except (AttributeError,OSError):
                pass
            read = response.read
            def metered(*args,**kwargs):
                data = read(*args,**kwargs)
                self.charge(key,len(data),lambda:task._stop and task._stop!="finish")
                return data
            response.read = metered
            return response
        ydl.urlopen = open_media

    def video(self, manager, task):
        from app import core
        key = f"v{task.id}"
        platform = outbound.detect_platform(task.video.url).lower()
        def pause():
            if not task._stop:
                task._stop = "pause"
        try:
            task.stage = "等待全局下载名额"
            manager.on_update(task)
            self.acquire(key,platform,pause,lambda:task._stop,
                         task.live or task.section)
            if getattr(task,"stage_dir",""):
                task.files.stage = str(storage.resolve_authorized_dir(task.stage_dir,create=True))
            if task._stop:
                raise InterruptedError()
            task.stage = ""
            manager._download(task)
        except Exception as exc:
            task.status,task.error = core.PAUSED,str(exc)
        finally:
            if task._stop and task.status not in (core.DONE, core.CANCELED):
                task.status = core.CANCELED if task._stop=="cancel" else core.PAUSED
            self.release(key)


def public_transport(route, proxy):
    """Bind before connect. httpcore's stock anyio backend sets options after connect."""
    import httpx
    if not route:
        return httpx.AsyncHTTPTransport(proxy=proxy)
    if proxy:
        raise ValueError("Telegram 公开下载代理不保证绑定，已阻止")
    import anyio
    import httpcore
    from httpcore._backends.anyio import AnyIOStream

    class BoundBackend(httpcore.AnyIOBackend):
        async def connect_tcp(self,host,port,timeout=None,local_address=None,socket_options=None):
            loop = asyncio.get_running_loop()
            local = route.get("address")
            family = socket.AF_UNSPEC
            if local:
                family = socket.AF_INET6 if ":" in local else socket.AF_INET
            async with asyncio.timeout(timeout):
                options = await loop.getaddrinfo(host,port,family=family,type=socket.SOCK_STREAM)
                error = "没有符合策略的地址"
                for af,kind,proto,_,remote in options:
                    sock = socket.socket(af,kind,proto)
                    try:
                        sock.setblocking(False)
                        if route.get("device"):
                            sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,route["device"].encode())
                        if local:
                            sock.bind((local,0))
                        await loop.sock_connect(sock,remote)
                        return AnyIOStream(await anyio.abc.SocketStream.from_socket(sock))
                    except OSError as exc:
                        error = str(exc)
                        sock.close()
                    except BaseException:
                        sock.close()
                        raise
                raise httpcore.ConnectError(error)

    transport = httpx.AsyncHTTPTransport()
    transport._pool._network_backend = BoundBackend()
    return transport
