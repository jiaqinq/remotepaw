#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
remotepaw.py —— RemotePaw · 远程爪

让 A 电脑上的 AI（Codex / Claude Code / Cursor ...）像原生一样操作 B 电脑。

  B 端（被控机器，只需 Python 3.8+，零第三方依赖）：
      python remotepaw.py serve

  A 端（AI 所在机器）：
      python remotepaw.py add b 192.168.1.20:8765 --token=VALUE
      python remotepaw.py exec "npm test" -t b
      python remotepaw.py -t b push ./dist /srv/app
      python remotepaw.py sh -t b

设计要点：
  * 纯标准库，单文件，拷过去就能跑。
  * HTTP + NDJSON 流式响应：命令输出边跑边回，不会等到结束才看到。
  * 令牌鉴权 + 常量时间比较；只建议在局域网 / VPN 内使用。
  * 会话级 cwd（客户端用 `remotepaw cd` 维护），支持后台任务、目录传输。
"""

from __future__ import annotations

import argparse
import base64
import codecs
import ctypes
import hmac
import http.client
import io
import json
import locale
import math
import os
import platform
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath, PureWindowsPath

VERSION = "1.3.5"

# Preserve existing Portal credentials/configuration; never migrate implicitly.
CONF_DIR = Path(os.path.expanduser("~")) / ".portal"
CONF_FILE = CONF_DIR / "config.json"
TOKEN_FILE = CONF_DIR / "server_token"
MIN_TOKEN_LEN = 16

MAX_BODY = 256 * 1024 * 1024          # 单次请求体上限（目录传输用）
MAX_READ_TEXT = 8 * 1024 * 1024       # /read 超过此大小强制走二进制
JOB_LOG_LIMIT = 200_000               # 单个后台任务保留的输出字符数

DEFAULT_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv",
                ".next", "dist", "build", "target", ".idea", ".mypy_cache",
                ".pytest_cache", ".DS_Store"}


# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------

def _token_is_header_safe(token) -> bool:
    """Tokens travel in HTTP headers: reject unsafe text without echoing it."""
    return (isinstance(token, str) and bool(token)
            and all("!" <= char <= "~" for char in token))


def popen_kwargs() -> dict:
    """让子进程独立成组，方便整棵树一起杀。"""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, check=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def resolve_path(p: str, cwd: str | None = None) -> str:
    p = os.path.expanduser(p)
    if not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    return os.path.abspath(p)


def lan_ips() -> list[str]:
    """Best-effort default-route hint; never block HTTP /info on hostname DNS."""
    sock = None
    try:
        sock = socket_dummy()
        sock.settimeout(0.25)
        # UDP connect selects a route without sending application data.
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        return [ip] if ip and not ip.startswith("127.") else []
    except Exception:
        return []
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def socket_dummy():
    import socket as _s
    return _s.socket(_s.AF_INET, _s.SOCK_DGRAM)


def ascii_fy(cmd: str) -> tuple[str, dict]:
    """
    把命令里的非 ASCII 片段换成 %PORTAL_Sn% 占位，返回 (纯 ASCII 命令, 环境变量)。

    为什么要这么绕：多行命令必须落成 .bat，而 cmd 解析批处理文件用的代码页
    在不同环境下并不一致（实测同一台机器上既有按 UTF-8 解析、也有按 cp936
    解析的情况），一旦文件里有非 ASCII 字符，行偏移就会漂移，出现中文被截断、
    "'xxx' is not recognized" 之类的怪事。让文件保持纯 ASCII 就彻底绕开了
    这个坑——环境变量是走 CreateProcessW 以 Unicode 传递的，不经过代码页。
    """
    env_extra: dict[str, str] = {}
    out: list[str] = []
    i, n = 0, 0
    while i < len(cmd):
        if ord(cmd[i]) < 128:
            out.append(cmd[i])
            i += 1
        else:
            j = i
            while j < len(cmd) and ord(cmd[j]) >= 128:
                j += 1
            key = f"PORTAL_S{n}"
            env_extra[key] = cmd[i:j]
            out.append(f"%{key}%")
            n += 1
            i = j
    return "".join(out), env_extra


def has_multiline_quote(cmd: str) -> bool:
    """
    命令里是否有「引号跨行还没闭合」的内容（典型：python -c "多行程序"）。

    cmd 是按行解析的，遇到这种命令会把中间几行当成独立命令执行，
    报出 "'for' was unexpected at this time" 之类的莫名错误。
    """
    lines = cmd.replace("\r\n", "\n").split("\n")
    open_dq = False
    for i, line in enumerate(lines):
        prev = ""
        for ch in line:
            if ch == '"' and prev != "\\":
                open_dq = not open_dq
            prev = ch
        if open_dq and i < len(lines) - 1:
            return True
    return False


def prepare_command(cmd: str, shell: str | None, no_chcp: bool = False) -> dict:
    """
    返回 {argv, shell, tmp, encoding, env}。

    Windows 默认走 cmd.exe：
      * 单行命令：shell=True 直接交给 cmd，前置 `chcp 65001` 拿 UTF-8 输出。
      * 多行命令：cmd /c 只执行第一行，必须落成临时 .bat；文件写成纯 ASCII
        （中文抽成环境变量占位），首行 chcp 65001，输出按 UTF-8 解码。
      * 引号跨行的命令（python -c "..." 这种）：cmd 按行拆开会直接报错，
        自动改用 PowerShell——它能把跨行引号当一个参数传下去。
    powershell 走临时 .ps1（比 -Command 的引号地狱可靠得多）。
    """
    raw_shell = (shell or "").lower()
    want_ps = raw_shell in ("powershell", "pwsh", "ps")

    if os.name == "nt" and not want_ps and raw_shell in ("", "cmd", "auto", "default"):
        if "\n" in cmd.strip() and has_multiline_quote(cmd):
            if raw_shell == "cmd":
                raise PortalError(
                    "命令里有跨行的引号内容（例如 python -c \"...\"），cmd 按行解析会拆坏。\n"
                    "去掉 --shell cmd 让 remotepaw 自动改用 PowerShell，"
                    "或者用 `--stdin 文件` 把脚本喂给 `python -`。")
            want_ps = True

    if want_ps:
        tmp = Path(tempfile.gettempdir()) / f"remotepaw_{uuid.uuid4().hex[:8]}.ps1"
        tmp.write_text(cmd, encoding="utf-8-sig")
        exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return {"argv": [exe, "-NoProfile", "-NonInteractive",
                         "-ExecutionPolicy", "Bypass", "-File", str(tmp)],
                "shell": False, "tmp": tmp, "encoding": None, "env": {}}

    if os.name == "nt" and raw_shell in ("", "cmd", "auto", "default"):
        if "\n" in cmd.strip():
            ascii_cmd, env_extra = ascii_fy(cmd)
            tmp = Path(tempfile.gettempdir()) / f"remotepaw_{uuid.uuid4().hex[:8]}.bat"
            script = ascii_cmd.replace("\r\n", "\n").replace("\n", "\r\n")
            head = "@echo off\r\n" + ("chcp 65001>nul\r\n" if not no_chcp else "")
            with open(tmp, "w", encoding="ascii", errors="strict", newline="") as f:
                f.write(head + script + "\r\n")
            comspec = os.environ.get("ComSpec") or "cmd.exe"
            return {"argv": [comspec, "/c", str(tmp)], "shell": False,
                    "tmp": tmp, "encoding": "utf-8", "env": env_extra}
        if no_chcp:
            return {"argv": cmd, "shell": True, "tmp": None,
                    "encoding": None, "env": {}}
        return {"argv": "chcp 65001>nul & " + cmd, "shell": True, "tmp": None,
                "encoding": None, "env": {}}

    return {"argv": cmd, "shell": True, "tmp": None, "encoding": None, "env": {}}


# --------------------------------------------------------------------------
# 后台任务
# --------------------------------------------------------------------------

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def job_pump(job: dict, enc: str) -> None:
    stream = job["proc"].stdout
    dec = codecs.getincrementaldecoder(enc)(errors="replace")
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            txt = dec.decode(chunk)
            if txt:
                with job["lock"]:
                    job["text"] += txt
                    if len(job["text"]) > JOB_LOG_LIMIT:
                        cut = len(job["text"]) - JOB_LOG_LIMIT
                        job["text"] = job["text"][cut:]
                        job["offset"] += cut
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass
        if job.get("tmp"):
            try:
                job["tmp"].unlink()
            except Exception:
                pass


def job_start(cmd: str, cwd: str | None, shell: str | None,
              name: str | None, enc: str, no_chcp: bool) -> dict:
    spec = prepare_command(cmd, shell, no_chcp)
    enc = spec["encoding"] or enc
    p = subprocess.Popen(spec["argv"], shell=spec["shell"], cwd=cwd or None,
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         bufsize=0, env={**os.environ, **spec["env"]},
                         **popen_kwargs())
    jid = uuid.uuid4().hex[:8]
    job = {
        "id": jid, "name": name or cmd[:48], "cmd": cmd, "cwd": cwd or os.getcwd(),
        "proc": p, "text": "", "offset": 0, "lock": threading.Lock(),
        "started": time.time(), "tmp": spec["tmp"],
    }
    threading.Thread(target=job_pump, args=(job, enc), daemon=True).start()
    with JOBS_LOCK:
        JOBS[jid] = job
    return job


def job_public(job: dict) -> dict:
    p = job["proc"]
    return {
        "id": job["id"], "name": job["name"], "cmd": job["cmd"],
        "cwd": job["cwd"], "pid": p.pid, "alive": p.poll() is None,
        "code": p.poll(), "started": int(job["started"]),
        "uptime": int(time.time() - job["started"]),
    }


# --------------------------------------------------------------------------
# 桌面操作（Windows）：截图 + 键鼠注入，全部走 ctypes，不依赖任何第三方库
# --------------------------------------------------------------------------

VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "esc": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "capslock": 0x14, "printscreen": 0x2C,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i

KEY_ALIAS = {"control": "ctrl", "ctl": "ctrl", "meta": "win", "super": "win",
             "cmd": "win", "return": "enter", "escape": "esc", "del": "delete",
             "ins": "insert", "pgup": "pageup", "pgdn": "pagedown"}

MOUSEEF = {"move": 0x0001, "leftdown": 0x0002, "leftup": 0x0004,
           "rightdown": 0x0008, "rightup": 0x0010,
           "middledown": 0x0020, "middleup": 0x0040,
           "wheel": 0x0800, "absolute": 0x8000, "virtualdesk": 0x4000}


def _gui_ready() -> None:
    if os.name != "nt":
        raise PortalError("桌面操作目前只支持 Windows 目标机")


def _user32():
    _gui_ready()
    return ctypes.windll.user32


def _dpi_aware() -> None:
    """不声明 DPI 感知的话，高缩放屏幕上截出来的图会是模糊且坐标对不上。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _png_encode(width: int, height: int, rgba: bytes) -> bytes:
    """最小 PNG 编码器（RGBA8，无滤波）。避免为了存张图去装 Pillow。"""
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)                                    # filter type: None
        raw += rgba[y * stride:(y + 1) * stride]
    comp = zlib.compress(bytes(raw), 6)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", comp) + chunk(b"IEND", b""))


def _grab_screen(region: str | None = None, all_screens: bool = False,
                 scale: float = 1.0, encode_png: bool = True) -> dict:
    import ctypes.wintypes as wt

    _dpi_aware()
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    if all_screens:
        ox = u.GetSystemMetrics(76)      # SM_XVIRTUALSCREEN
        oy = u.GetSystemMetrics(77)      # SM_YVIRTUALSCREEN
        w = u.GetSystemMetrics(78)       # SM_CXVIRTUALSCREEN
        h = u.GetSystemMetrics(79)       # SM_CYVIRTUALSCREEN
    else:
        ox = oy = 0
        w = u.GetSystemMetrics(0)        # SM_CXSCREEN
        h = u.GetSystemMetrics(1)        # SM_CYSCREEN
    if w <= 0 or h <= 0:
        raise PortalError("拿不到屏幕尺寸——remotepaw 可能跑在没有交互桌面的会话里"
                          "（比如服务/计划任务），桌面操作需要以当前登录用户运行")

    if region:
        try:
            rx, ry, rw, rh = [int(v) for v in region.split(",")]
        except Exception:
            raise PortalError("--region 格式应为 x,y,w,h，例如 0,0,800,600")
        ox, oy, w, h = ox + rx, oy + ry, rw, rh

    hdc = u.GetDC(0)
    mem = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    old = g.SelectObject(mem, bmp)
    SRCCOPY = 0x00CC0020
    g.BitBlt(mem, 0, 0, w, h, hdc, ox, oy, SRCCOPY)

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    bi = BIH()
    bi.biSize = ctypes.sizeof(BIH)
    bi.biWidth = w
    bi.biHeight = -h                     # 负数 = 从上到下，省得再翻一次
    bi.biPlanes = 1
    bi.biBitCount = 32
    bi.biCompression = 0                 # BI_RGB
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)

    g.SelectObject(mem, old)
    g.DeleteObject(bmp)
    g.DeleteDC(mem)
    u.ReleaseDC(0, hdc)

    # BGRA -> RGBA
    src = bytearray(buf.raw)
    src[0::4], src[2::4] = src[2::4], src[0::4]
    for i in range(3, len(src), 4):
        src[i] = 255

    out_w, out_h = w, h
    if scale and 0 < scale < 1:
        out_w = max(1, int(w * scale))
        out_h = max(1, int(h * scale))
        src = _downscale(src, w, h, out_w, out_h)

    return {"png": _png_encode(out_w, out_h, bytes(src)) if encode_png else b"",
            "rgba": b"" if encode_png else bytes(src),
            "width": out_w, "height": out_h,
            "screen_width": w, "screen_height": h,
            "origin": [ox, oy], "scale": scale}


def _downscale(rgba: bytearray, w: int, h: int, nw: int, nh: int) -> bytearray:
    """盒式降采样，比最近邻清晰得多（截图给 AI 看时文字还能认）。"""
    out = bytearray(nw * nh * 4)
    xr = w / nw
    yr = h / nh
    for y in range(nh):
        y0, y1 = int(y * yr), max(int(y * yr) + 1, int((y + 1) * yr))
        for x in range(nw):
            x0, x1 = int(x * xr), max(int(x * xr) + 1, int((x + 1) * xr))
            r = g = b = n = 0
            for yy in range(y0, min(y1, h)):
                base = yy * w * 4
                for xx in range(x0, min(x1, w)):
                    p = base + xx * 4
                    r += rgba[p]
                    g += rgba[p + 1]
                    b += rgba[p + 2]
                    n += 1
            o = (y * nw + x) * 4
            if n:
                out[o] = r // n
                out[o + 1] = g // n
                out[o + 2] = b // n
            out[o + 3] = 255
    return out


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_void_p)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


def _send_inputs(items: list) -> None:
    u = _user32()
    if not items:
        return
    arr = (_INPUT * len(items))(*items)
    sent = u.SendInput(len(items), arr, ctypes.sizeof(_INPUT))
    if sent != len(items):
        raise PortalError(f"输入注入失败（SendInput 返回 {sent}/{len(items)}），"
                          f"确认 remotepaw 是以当前登录用户、在有桌面的会话里运行的")


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = 0                        # INPUT_MOUSE
    inp.u.mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, None)
    return inp


def _key_input(vk: int, up: bool = False, scan: int = 0, unicode: bool = False) -> _INPUT:
    inp = _INPUT()
    inp.type = 1                        # INPUT_KEYBOARD
    flags = 0
    if up:
        flags |= 0x0002                 # KEYEVENTF_KEYUP
    if unicode:
        flags |= 0x0004                 # KEYEVENTF_UNICODE
    inp.u.ki = _KEYBDINPUT(0 if unicode else vk, scan, flags, 0, None)
    return inp


def _move_to(x: int, y: int) -> None:
    u = _user32()
    vx = u.GetSystemMetrics(76)
    vy = u.GetSystemMetrics(77)
    vw = max(1, u.GetSystemMetrics(78))
    vh = max(1, u.GetSystemMetrics(79))
    ax = int((x - vx) * 65535 / max(1, vw - 1))
    ay = int((y - vy) * 65535 / max(1, vh - 1))
    _send_inputs([_mouse_input(MOUSEEF["move"] | MOUSEEF["absolute"] |
                               MOUSEEF["virtualdesk"], ax, ay)])


def _mouse_action(action: str, x=None, y=None, button: str = "left",
                  count: int = 1, amount: int = 0) -> str:
    _dpi_aware()
    if x is not None and y is not None:
        _move_to(int(x), int(y))
        time.sleep(0.02)
    if action == "move":
        return f"鼠标移到 ({x}, {y})"
    if action == "scroll":
        n = int(amount or 1)
        step = 120 if n > 0 else -120
        for _ in range(abs(n)):
            _send_inputs([_mouse_input(MOUSEEF["wheel"], 0, 0, step)])
            time.sleep(0.01)
        return f"滚轮 {n} 格"
    btn = button if button in ("left", "right", "middle") else "left"
    if action == "click":
        down, up = MOUSEEF[f"{btn}down"], MOUSEEF[f"{btn}up"]
        for _ in range(max(1, int(count))):
            _send_inputs([_mouse_input(down), _mouse_input(up)])
            time.sleep(0.03)
        return f"{btn} 键点击 {count} 次" + (f" @({x},{y})" if x is not None else "")
    if action in ("down", "up"):
        flag = MOUSEEF[f"{btn}{action}"]
        _send_inputs([_mouse_input(flag)])
        return f"{btn} 键{'按下' if action == 'down' else '抬起'}"
    raise PortalError(f"不认识的鼠标动作: {action}")


def _parse_combo(combo: str) -> tuple[list[int], int, bool]:
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise PortalError("按键组合为空")
    mods, main, need_shift = [], None, False
    for p in parts:
        p = KEY_ALIAS.get(p, p)
        if p in ("ctrl", "shift", "alt", "win"):
            mods.append(VK[p])
            continue
        if p in VK:
            main = VK[p]
            continue
        if len(p) == 1:
            res = ctypes.windll.user32.VkKeyScanW(ord(p))
            if res == -1:
                raise PortalError(f"这个字符没法当按键发送: {p}")
            main = res & 0xFF
            need_shift = bool(res & 0x100)
            continue
        raise PortalError(f"不认识的键: {p}")
    if main is None:
        raise PortalError(f"组合里没有主键: {combo}")
    if need_shift and VK["shift"] not in mods:
        mods.append(VK["shift"])
    return mods, main, need_shift


def _key_combo(combo: str, repeat: int = 1) -> str:
    mods, main, _ = _parse_combo(combo)
    for _ in range(max(1, repeat)):
        seq = [_key_input(m) for m in mods]
        seq.append(_key_input(main))
        seq.append(_key_input(main, up=True))
        seq.extend(_key_input(m, up=True) for m in reversed(mods))
        _send_inputs(seq)
        time.sleep(0.04)
    return f"已发送 {combo}" + (f" ×{repeat}" if repeat > 1 else "")


def _type_text(text: str, delay_ms: int = 0) -> str:
    """用 KEYEVENTF_UNICODE 直接送字符，中文/emoji 都能过，不受键盘布局影响。"""
    seq = []
    for ch in text:
        if ch == "\n":
            seq.append(_key_input(VK["enter"]))
            seq.append(_key_input(VK["enter"], up=True))
            continue
        if ch == "\t":
            seq.append(_key_input(VK["tab"]))
            seq.append(_key_input(VK["tab"], up=True))
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            scan = int.from_bytes(units[i:i + 2], "little")
            seq.append(_key_input(0, scan=scan, unicode=True))
            seq.append(_key_input(0, scan=scan, unicode=True, up=True))
        if delay_ms:
            if len(seq) >= 40:
                _send_inputs(seq)
                seq = []
                time.sleep(delay_ms / 1000.0)
    if seq:
        _send_inputs(seq)
    return f"已输入 {len(text)} 个字符"


def _list_windows() -> list[dict]:
    u = _user32()
    import ctypes.wintypes as wt
    items = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        n = u.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        if not title:
            return True
        r = wt.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        items.append({"hwnd": int(hwnd), "title": title,
                      "rect": [r.left, r.top, r.right - r.left, r.bottom - r.top],
                      "minimized": bool(u.IsIconic(hwnd))})
        return True

    u.EnumWindows(WNDENUMPROC(cb), 0)
    return items


def _focus_hwnd(hwnd: int) -> bool:
    u = _user32()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)           # SW_RESTORE
    ok = bool(u.SetForegroundWindow(hwnd))
    if not ok:
        # Windows 不允许非前台进程抢焦点，用一次 Alt 按键把限制绕过去
        try:
            _send_inputs([_key_input(VK["alt"])])
            _send_inputs([_key_input(VK["alt"], up=True)])
            ok = bool(u.SetForegroundWindow(hwnd))
        except Exception:
            pass
    time.sleep(0.15)
    return ok


def _focus_window(title: str) -> dict:
    cands = [w for w in _list_windows() if title.lower() in w["title"].lower()]
    if not cands:
        raise PortalError(f"没找到标题包含「{title}」的窗口")
    win = cands[0]
    return {"window": win, "activated": _focus_hwnd(win["hwnd"])}


# --------------------------------------------------------------------------
# 录屏 GIF：自己算调色板 + 自己写 LZW，不依赖 Pillow / ffmpeg
# --------------------------------------------------------------------------

def _rgba_to_rgb(rgba: bytes) -> bytes:
    n = len(rgba) // 4
    out = bytearray(n * 3)
    out[0::3] = rgba[0::4]
    out[1::3] = rgba[1::4]
    out[2::3] = rgba[2::4]
    return bytes(out)


def _median_cut(counts: dict, n: int = 256) -> list[tuple[int, int, int]]:
    """把 (r,g,b)->count 的统计切成 n 个色块，每块取加权平均色。"""
    items = [(r, g, b, c) for (r, g, b), c in counts.items()]
    if not items:
        return [(0, 0, 0)] * n
    boxes = [items]
    while len(boxes) < n:
        best_i, best_rng = -1, -1
        for i, box in enumerate(boxes):
            if len(box) < 2:
                continue
            for ch in range(3):
                vals = [c[ch] for c in box]
                rng = max(vals) - min(vals)
                if rng > best_rng:
                    best_rng, best_i = rng, i
        if best_i < 0:
            break
        box = boxes.pop(best_i)
        axis, rng = 0, -1
        for ch in range(3):
            vals = [c[ch] for c in box]
            r = max(vals) - min(vals)
            if r > rng:
                rng, axis = r, ch
        box.sort(key=lambda c: c[axis])
        total = sum(c[3] for c in box)
        acc, cut = 0, 1
        for idx, c in enumerate(box):
            acc += c[3]
            if acc * 2 >= total:
                cut = min(max(1, idx), len(box) - 1)
                break
        boxes.append(box[:cut])
        boxes.append(box[cut:])
    pal = []
    for box in boxes:
        tw = sum(c[3] for c in box) or 1
        pal.append(tuple(sum(c[ch] * c[3] for c in box) // tw for ch in range(3)))
    while len(pal) < n:
        pal.append((0, 0, 0))
    return pal[:n]


def _map_to_palette(frame: bytes, pal: list, cache: dict) -> bytes:
    """把 RGB 逐像素映射成调色板索引。用 5bit/通道做缓存键，避免每次都全表搜索。"""
    out = bytearray(len(frame) // 3)
    for i in range(0, len(frame), 3):
        r, g, b = frame[i], frame[i + 1], frame[i + 2]
        key = (r >> 3) << 10 | (g >> 3) << 5 | (b >> 3)
        idx = cache.get(key)
        if idx is None:
            best, bd = 0, 1 << 30
            for j, (pr, pg, pb) in enumerate(pal):
                d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
                if d < bd:
                    bd, best = d, j
                    if d == 0:
                        break
            cache[key] = best
            idx = best
        out[i // 3] = idx
    return bytes(out)


def _lzw_compress(data: bytes, min_code_size: int = 8) -> bytes:
    """GIF 变体 LZW。码长增长点必须和标准解码器一致，改之前先跑 _lzw_decompress 往返测试。"""
    clear = 1 << min_code_size
    end = clear + 1
    code_size = min_code_size + 1
    table: dict[int, int] = {}
    next_code = end + 1
    out = bytearray()
    state = {"buf": 0, "bits": 0}

    def emit(code: int) -> None:
        state["buf"] |= code << state["bits"]
        state["bits"] += code_size
        while state["bits"] >= 8:
            out.append(state["buf"] & 0xFF)
            state["buf"] >>= 8
            state["bits"] -= 8

    emit(clear)
    if not data:
        emit(end)
        if state["bits"]:
            out.append(state["buf"] & 0xFF)
        return bytes(out)

    prefix = data[0]
    for i in range(1, len(data)):
        c = data[i]
        key = (prefix << 8) | c
        got = table.get(key)
        if got is not None:
            prefix = got
            continue
        emit(prefix)
        table[key] = next_code
        next_code += 1
        if next_code > 4095:
            emit(clear)
            table.clear()
            next_code = end + 1
            code_size = min_code_size + 1
        elif next_code > (1 << code_size):
            # 注意是「>」不是「==」：解码器的码表比编码器慢一个码，
            # 编码器要晚一步增长码长，两边才对得上（实测验证过）
            code_size += 1
        prefix = c
    emit(prefix)
    emit(end)
    if state["bits"]:
        out.append(state["buf"] & 0xFF)
    return bytes(out)


def _lzw_decompress(data: bytes, min_code_size: int = 8) -> bytes:
    """只用于自检，验证压缩结果能被标准解码器还原。"""
    clear = 1 << min_code_size
    end = clear + 1
    code_size = min_code_size + 1
    table = {i: bytes([i]) for i in range(clear)}
    next_code = end + 1
    out = bytearray()
    prev = None
    pos = 0
    total_bits = len(data) * 8

    def read_code():
        nonlocal pos
        val = 0
        for k in range(code_size):
            if pos >= total_bits:
                return None
            val |= ((data[pos >> 3] >> (pos & 7)) & 1) << k
            pos += 1
        return val

    while True:
        code = read_code()
        if code is None:
            break
        if code == clear:
            table = {i: bytes([i]) for i in range(clear)}
            next_code = end + 1
            code_size = min_code_size + 1
            prev = None
            continue
        if code == end:
            break
        if code in table:
            entry = table[code]
        elif prev is not None:
            entry = prev + prev[:1]
        else:
            raise ValueError(f"坏码 {code}")
        out += entry
        if prev is not None and next_code < 4096:
            table[next_code] = prev + entry[:1]
            next_code += 1
            if next_code == (1 << code_size) and code_size < 12:
                code_size += 1
        prev = entry
    return bytes(out)


def _gif_encode(frames: list[bytes], w: int, h: int, delay_cs: int = 50,
                loop: bool = True) -> bytes:
    counts: dict = {}
    for f in frames:
        for i in range(0, len(f), 3 * 3):        # 每 3 个像素采一个
            k = (f[i], f[i + 1], f[i + 2])
            counts[k] = counts.get(k, 0) + 1
    pal = _median_cut(counts, 256)

    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", w, h, 0xF7, 0, 0)      # GCT 256 色
    for r, g, b in pal:
        out += bytes((r, g, b))
    if loop:
        out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"
    cache: dict = {}
    for f in frames:
        idx = _map_to_palette(f, pal, cache)
        out += b"\x21\xF9\x04\x04" + struct.pack("<H", max(2, delay_cs)) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHHB", 0, 0, w, h, 0)
        comp = _lzw_compress(idx, 8)
        out += b"\x08"
        for i in range(0, len(comp), 255):
            block = comp[i:i + 255]
            out += bytes((len(block),)) + block
        out += b"\x00"
    out += b"\x3B"
    return bytes(out)


# --------------------------------------------------------------------------
# 控件树（UI Automation）：按名字找控件、点它、填值、读文本
#
# 比坐标点击稳得多——窗口位置变了、分辨率变了都不受影响。
# 走 .NET 的 UIAutomationClient（Windows 自带），脚本每次调用现写现跑，
# 因为 UIA 元素对象不能跨进程持久化，必须在同一次调用里「找到 + 操作」。
# --------------------------------------------------------------------------

UIA_PS = r'''
param(
  [string]$Action = "tree",
  [long]$Hwnd = 0,
  [int]$Depth = 4,
  [int]$Max = 400,
  [string]$Name = "",
  [string]$Type = "",
  [string]$Id = "",
  [int]$Index = 0,
  [string]$Value = "",
  [switch]$Exact
)
$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

function Emit($obj) {
  [Console]::Out.Write(($obj | ConvertTo-Json -Depth 8 -Compress))
  exit 0
}

try {
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  $AE = [System.Windows.Automation.AutomationElement]
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker

  if ($Hwnd -ne 0) { $root = $AE::FromHandle([IntPtr]$Hwnd) }
  else { $root = $AE::RootElement }
  if ($null -eq $root) { Emit @{ ok = $false; error = "拿不到 UIA 根元素" } }

  function Num($v) {
    # UIA 对虚拟化/离屏元素会返回 Infinity 或 NaN，直接转 int 会抛异常
    try { $d = [double]$v } catch { return 0 }
    if ([double]::IsNaN($d) -or [double]::IsInfinity($d)) { return 0 }
    if ($d -gt 2147483000) { return 2147483000 }
    if ($d -lt -2147483000) { return -2147483000 }
    return [int]$d
  }

  function Info($el, $d) {
    $r = $el.Current.BoundingRectangle
    $t = ([string]$el.Current.ControlType.ProgrammaticName) -replace '^ControlType\.', ''
    [pscustomobject]@{
      depth = $d
      name  = [string]$el.Current.Name
      type  = $t
      aid   = [string]$el.Current.AutomationId
      cls   = [string]$el.Current.ClassName
      x = (Num $r.X); y = (Num $r.Y); w = (Num $r.Width); h = (Num $r.Height)
      enabled = [bool]$el.Current.IsEnabled
      off = [bool]$el.Current.IsOffscreen
    }
  }

  function Walk($el, $d, $out) {
    if ($out.Count -ge $Max) { return }
    [void]$out.Add((Info $el $d))
    if ($d -ge $Depth) { return }
    $c = $walker.GetFirstChild($el)
    while ($null -ne $c) {
      if ($out.Count -ge $Max) { return }
      Walk $c ($d + 1) $out
      $c = $walker.GetNextSibling($c)
    }
  }

  function Scan($el, $d, $out) {
    if ($out.Count -ge $Max) { return }
    $n = [string]$el.Current.Name
    $t = ([string]$el.Current.ControlType.ProgrammaticName) -replace '^ControlType\.', ''
    $okName = $true
    if ($Name -ne '') {
      if ($n -eq '') { $okName = $false }
      elseif ($Exact) { $okName = ($n -eq $Name) }
      else { $okName = $n.Contains($Name) }
    }
    $okType = $true
    if ($Type -ne '') { $okType = ($t -eq $Type) }
    $okId = $true
    if ($Id -ne '') { $okId = ([string]$el.Current.AutomationId -eq $Id) }
    if ($okName -and $okType -and $okId) {
      [void]$out.Add([pscustomobject]@{ element = $el; info = (Info $el $d) })
    }
    if ($d -ge 16) { return }
    $c = $walker.GetFirstChild($el)
    while ($null -ne $c) {
      Scan $c ($d + 1) $out
      $c = $walker.GetNextSibling($c)
    }
  }

  if ($Action -eq 'tree') {
    $list = New-Object System.Collections.ArrayList
    Walk $root 0 $list
    Emit @{ ok = $true; count = $list.Count; elements = @($list) }
  }

  if ($Action -eq 'find') {
    $hits = New-Object System.Collections.ArrayList
    Scan $root 0 $hits
    $infos = @($hits | ForEach-Object { $_.info })
    Emit @{ ok = $true; count = $infos.Count; elements = $infos }
  }

  # 以下动作都要先定位到唯一元素
  $hits = New-Object System.Collections.ArrayList
  Scan $root 0 $hits
  if ($hits.Count -eq 0) { Emit @{ ok = $false; error = "没找到匹配的控件（name=$Name type=$Type）" } }
  if ($Index -ge $hits.Count) {
    Emit @{ ok = $false; error = "只匹配到 $($hits.Count) 个控件，索引 $Index 越界" }
  }
  $el = $hits[$Index].element
  $info = $hits[$Index].info

  if ($Action -eq 'focus') {
    $el.SetFocus()
    Emit @{ ok = $true; method = "focus"; element = $info }
  }

  if ($Action -eq 'patterns') {
    $names = @()
    foreach ($pt in $el.GetSupportedPatterns()) {
      $names += ([string]$pt.ProgrammaticName) -replace 'Identifiers\.Pattern$', '' -replace '^Pattern\.', ''
    }
    Emit @{ ok = $true; patterns = @($names); element = $info }
  }

  if ($Action -eq 'read') {
    $p = $null
    $val = $null
    $how = "name"
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) {
      $val = $p.Current.Value; $how = "value"
    } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$p)) {
      $val = $p.DocumentRange.GetText(-1); $how = "text"
    } else { $val = $info.name }
    Emit @{ ok = $true; method = $how; value = [string]$val; element = $info }
  }

  if ($Action -eq 'set') {
    $p = $null
    if (-not $el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) {
      Emit @{ ok = $false; error = "这个控件不支持直接赋值（没有 ValuePattern），可以先 focus 再 type" }
    }
    $p.SetValue($Value)
    Emit @{ ok = $true; method = "value"; element = $info }
  }

  if ($Action -eq 'click') {
    $p = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) {
      $p.Invoke(); Emit @{ ok = $true; method = "invoke"; element = $info }
    }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) {
      $p.Select(); Emit @{ ok = $true; method = "select"; element = $info }
    }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) {
      $p.Toggle(); Emit @{ ok = $true; method = "toggle"; element = $info }
    }
    # 老式控件（WinForms / MFC）通常只有 MSAA 桥接，用 LegacyIAccessible 触发默认动作。
    # 类型名在不同 .NET 版本里不一定存在，所以按 Pattern Id（10018）查，失败就算了。
    try {
      $lp = [System.Windows.Automation.AutomationPattern]::LookupById(10018)
      if ($el.TryGetCurrentPattern($lp, [ref]$p)) {
        $p.DoDefaultAction()
        Emit @{ ok = $true; method = "legacy"; element = $info }
      }
    } catch { }
    # 都没有就退回按坐标点（由 Python 侧用 SendInput 完成）
    Emit @{ ok = $true; method = "point"; element = $info }
  }

  Emit @{ ok = $false; error = "不认识的动作: $Action" }
} catch {
  Emit @{ ok = $false; error = $_.Exception.Message }
}
'''


def _resolve_hwnd(title: str | None) -> tuple[int, str]:
    """按标题找窗口；没给标题就用前台窗口。"""
    _gui_ready()
    if title:
        cands = [w for w in _list_windows() if title.lower() in w["title"].lower()]
        if not cands:
            raise PortalError(f"没找到标题包含「{title}」的窗口，先用 `remotepaw win list` 看看")
        return cands[0]["hwnd"], cands[0]["title"]
    hwnd = int(ctypes.windll.user32.GetForegroundWindow())
    if not hwnd:
        raise PortalError("拿不到前台窗口——remotepaw 可能跑在没有交互桌面的会话里")
    for w in _list_windows():
        if w["hwnd"] == hwnd:
            return hwnd, w["title"]
    return hwnd, ""


def _uia(action: str, hwnd: int, **kw) -> dict:
    """跑一次 UIA 探测。返回解析后的 dict。"""
    _gui_ready()
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    script = CONF_DIR / "uia.ps1"
    script.write_text(UIA_PS, encoding="utf-8-sig")

    exe = shutil.which("pwsh") or shutil.which("powershell")
    if not exe:
        raise PortalError("找不到 powershell.exe，控件树功能需要它")
    args = [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(script), "-Action", action, "-Hwnd", str(hwnd)]
    for k, v in kw.items():
        if v is None or v == "" or v == 0:
            continue
        if isinstance(v, bool):
            if v:
                args.append(f"-{k}")
            continue
        args += [f"-{k}", str(v)]

    try:
        r = subprocess.run(args, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise PortalError("UIA 探测超时（目标窗口可能卡住了）")
    out = r.stdout.decode("utf-8", "replace").strip()
    if not out:
        err = r.stderr.decode("utf-8", "replace").strip()
        raise PortalError(f"UIA 没有返回内容: {err[:300] or '（无输出）'}")
    # PowerShell 可能混入警告，取最后一行像 JSON 的
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                continue
    raise PortalError(f"UIA 返回的不是 JSON: {out[:300]}")


def _uia_action(action: str, title: str | None, name: str = "", type_: str = "",
                index: int = 0, value: str = "", exact: bool = False,
                depth: int = 4, max_nodes: int = 400, aid: str = "") -> dict:
    hwnd, wtitle = _resolve_hwnd(title)
    kw = {"Name": name, "Type": type_, "Id": aid, "Index": index, "Value": value,
          "Exact": exact, "Depth": depth, "Max": max_nodes}
    r = _uia(action, hwnd, **kw)
    if not r.get("ok"):
        raise PortalError(r.get("error") or "UIA 操作失败")
    r["window"] = wtitle
    r["hwnd"] = hwnd
    return r


# --------------------------------------------------------------------------
# 服务端
# --------------------------------------------------------------------------

class PortalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, token: str, encoding: str,
                 no_chcp: bool, verbose: bool):
        self.token = token
        self.encoding = encoding
        self.no_chcp = no_chcp
        self.verbose = verbose
        super().__init__(addr, handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"      # 响应即关连接 → 天然的流式 EOF 边界
    server_version = "remotepaw/" + VERSION

    # ---------- 基础设施 ----------
    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[remotepaw] %s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, obj: dict, code: int = 200) -> None:
        if getattr(self, "_sent", False):
            return
        self._sent = True
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except Exception:
            pass

    def _auth(self) -> bool:
        tok = self.headers.get("X-RemotePaw-Token") or self.headers.get("X-Portal-Token") or ""
        if not tok:
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                tok = auth[7:].strip()
        authorized = False
        if _token_is_header_safe(tok):
            try:
                authorized = hmac.compare_digest(tok, self.server.token)
            except TypeError:
                pass  # A malformed configured token must not crash a handler either.
        if not authorized:
            self._json({"ok": False, "error": "unauthorized: 令牌不对"}, 401)
            return False
        return True

    def _read_body(self) -> bytes:
        # 不支持 chunked；不能把不完整/有歧义的请求当成完整命令执行。
        if self.headers.get_all("Transfer-Encoding"):
            raise ValueError("不支持 Transfer-Encoding，请使用 Content-Length")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            raise ValueError("重复的 Content-Length")
        length = lengths[0].strip() if lengths else "0"
        if not length or any(c not in "0123456789" for c in length):
            raise ValueError("Content-Length 必须为非负整数")
        n = int(length)
        if n > MAX_BODY:
            raise ValueError(f"请求体过大 ({n} bytes)")
        buf = bytearray()
        while len(buf) < n:
            chunk = self.rfile.read(min(1 << 16, n - len(buf)))
            if not chunk:
                raise ValueError(f"请求体不完整（期望 {n} bytes，收到 {len(buf)}）")
            buf += chunk
        return bytes(buf)

    def do_GET(self):
        if self.path == "/health":
            self._json({"remotepaw": "ok", "portal": "ok", "version": VERSION,
                        "host": platform.node(), "os": os.name})
        else:
            self._json({"ok": False, "error": "只支持 POST（/health 除外）"}, 404)

    def do_POST(self):
        if not self._auth():
            return
        try:
            body = self._read_body()
            req = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(req, dict):
                raise ValueError("请求 JSON 必须为对象")
        except Exception as e:
            self._json({"ok": False, "error": f"请求解析失败: {e}"}, 400)
            return
        fn = ROUTES.get(self.path)
        if not fn:
            self._json({"ok": False, "error": f"未知接口 {self.path}"}, 404)
            return
        try:
            res = fn(self, req)
            if res is not None:
                self._json(res)
        except FileNotFoundError as e:
            self._json({"ok": False, "error": f"文件不存在: {e}"}, 200)
        except PermissionError as e:
            self._json({"ok": False, "error": f"权限不足: {e}"}, 200)
        except PortalError as e:
            self._json({"ok": False, "error": str(e)}, 200)
        except Exception as e:
            self._json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 200)


# ---------- /exec ----------

def api_exec(self: Handler, req: dict):
    cmd = req.get("cmd") or ""
    if not cmd.strip():
        return {"ok": False, "error": "命令为空"}
    cwd = req.get("cwd") or None
    if cwd:
        cwd = resolve_path(cwd)
        if not os.path.isdir(cwd):
            return {"ok": False, "error": f"工作目录不存在: {cwd}"}
    timeout = float(req.get("timeout") or 0)
    if not math.isfinite(timeout) or timeout < 0:
        return {"ok": False, "error": "timeout 必须为有限的非负数"}

    try:
        spec = prepare_command(cmd, req.get("shell"), self.server.no_chcp)
    except Exception as e:
        return {"ok": False, "error": f"准备命令失败: {e}"}
    try:
        return _run_exec(self, req, spec, cwd, timeout)
    finally:
        # Covers malformed stdin, failed spawn, header writes and monitoring errors.
        if spec["tmp"]:
            try:
                spec["tmp"].unlink()
            except OSError:
                pass


def _run_exec(self: Handler, req: dict, spec: dict, cwd, timeout: float):
    enc = spec["encoding"] or self.server.encoding
    codecs.lookup(enc)  # Fail before starting a process if encoding is invalid.
    self.connection.settimeout(10)  # Bound blocked writes to an unresponsive client.
    self._sent = True
    self.send_response(200)
    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
    self.send_header("Cache-Control", "no-store")
    self.end_headers()
    self.close_connection = True

    lock = threading.Lock()
    state = {"stop": False}

    def emit(ev: dict) -> None:
        with lock:
            if state["stop"]:
                return
            try:
                self.wfile.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()
            except Exception:
                state["stop"] = True       # 客户端断了

    t0 = time.time()
    stdin_bytes = None
    if req.get("stdin"):
        try:
            stdin_bytes = base64.b64decode(req["stdin"], validate=True)
        except Exception as e:
            emit({"t": "err", "d": f"[remotepaw] stdin 解码失败: {e}\n"})
            emit({"t": "exit", "code": 2, "ms": 0, "cwd": cwd or os.getcwd()})
            return None
    try:
        proc = subprocess.Popen(spec["argv"], shell=spec["shell"], cwd=cwd,
                                stdin=subprocess.PIPE if stdin_bytes is not None
                                else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                bufsize=0, env={**os.environ, **spec["env"]},
                                **popen_kwargs())
    except Exception as e:
        emit({"t": "err", "d": f"[remotepaw] 启动失败: {e}\n"})
        emit({"t": "exit", "code": 127, "ms": 0, "cwd": cwd or os.getcwd()})
        return None

    try:
        return _monitor_exec(proc, enc, stdin_bytes, cwd, timeout, emit, state, t0)
    except BaseException:
        # Thread startup, monitoring and cancellation failures must not orphan work.
        kill_tree(proc)
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        raise
    finally:
        if proc.poll() is None:
            kill_tree(proc)
            try:
                proc.wait(timeout=2)
            except Exception:
                pass


def _monitor_exec(proc, enc, stdin_bytes, cwd, timeout, emit, state, t0):
    emit({"t": "start", "pid": proc.pid})

    if stdin_bytes is not None:
        def feed():
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.flush()
            except Exception:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
        threading.Thread(target=feed, daemon=True).start()

    def pump(stream, kind):
        dec = codecs.getincrementaldecoder(enc)(errors="replace")
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                txt = dec.decode(chunk)
                if txt:
                    emit({"t": kind, "d": txt})
        except Exception:
            pass
        finally:
            try:
                tail = dec.decode(b"", True)
                if tail:
                    emit({"t": kind, "d": tail})
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    threads = [threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True)]
    for t in threads:
        t.start()

    deadline = (time.monotonic() + timeout) if timeout > 0 else None
    next_heartbeat = time.monotonic() + 1
    drain_deadline = None
    timed_out = False
    incomplete = False
    while True:
        now = time.monotonic()
        # Heartbeats also detect disconnection for commands that produce no output.
        if now >= next_heartbeat:
            emit({"t": "heartbeat"})
            next_heartbeat = now + 1
        if state["stop"]:
            kill_tree(proc)
            break
        if proc.poll() is not None:
            if not any(t.is_alive() for t in threads):
                break
            if drain_deadline is None:
                drain_deadline = now + 10
        if deadline and now >= deadline:
            timed_out = True
            kill_tree(proc)
            break
        if drain_deadline is not None and now >= drain_deadline:
            incomplete = True
            kill_tree(proc)
            break
        time.sleep(0.03)

    # Do not spend another 20 seconds beyond the command deadline draining pipes.
    for t in threads:
        t.join(timeout=1)
    try:
        code = proc.wait(timeout=2)
    except Exception:
        code = -9

    if timed_out:
        emit({"t": "err", "d": f"\n[remotepaw] 执行超过 {timeout:g}s，已请求终止进程树\n"})
        code = 124
    elif incomplete or any(t.is_alive() for t in threads):
        emit({"t": "err", "d": "\n[remotepaw] 输出管道未关闭，后代进程状态未知；请检查远端状态\n"})
        code = 125

    emit({"t": "exit", "code": code, "ms": int((time.time() - t0) * 1000),
          "cwd": cwd or os.getcwd()})
    return None


# ---------- 文件 ----------

def api_read(self: Handler, req: dict):
    full = resolve_path(req["path"], req.get("cwd"))
    p = Path(full)
    if p.is_dir():
        return {"ok": False, "error": f"这是目录，用 /ls: {full}"}
    size = p.stat().st_size
    if size > MAX_READ_TEXT and not req.get("force"):
        return {"ok": False, "error": f"文件太大 ({size} bytes)，请用 pull 下载"}
    data = p.read_bytes()
    try:
        return {"ok": True, "kind": "text", "path": full, "size": size,
                "data": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"ok": True, "kind": "binary", "path": full, "size": size,
                "data": base64.b64encode(data).decode("ascii")}


def api_write(self: Handler, req: dict):
    full = resolve_path(req["path"], req.get("cwd"))
    p = Path(full)
    if req.get("mkdirs", True):
        p.parent.mkdir(parents=True, exist_ok=True)
    raw = base64.b64decode(req.get("data") or "")
    mode = "ab" if req.get("append") else "wb"
    with open(p, mode) as f:
        f.write(raw)
    return {"ok": True, "path": full, "bytes": len(raw)}


def api_ls(self: Handler, req: dict):
    full = resolve_path(req.get("path") or ".", req.get("cwd"))
    p = Path(full)
    if not p.is_dir():
        return {"ok": False, "error": f"不是目录: {full}"}
    items = []
    with os.scandir(full) as it:
        for e in it:
            try:
                st = e.stat()
                items.append({
                    "name": e.name,
                    "dir": e.is_dir(),
                    "size": 0 if e.is_dir() else st.st_size,
                    "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                })
            except Exception:
                items.append({"name": e.name, "dir": False, "size": 0, "mtime": ""})
    items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"ok": True, "path": full, "items": items}


def api_stat(self: Handler, req: dict):
    full = resolve_path(req["path"], req.get("cwd"))
    p = Path(full)
    if not p.exists():
        return {"ok": True, "exists": False, "path": full}
    st = p.stat()
    return {"ok": True, "exists": True, "path": full, "dir": p.is_dir(),
            "size": st.st_size,
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))}


def api_resolve(self: Handler, req: dict):
    full = resolve_path(req.get("path") or ".", req.get("cwd"))
    return {"ok": True, "path": full, "exists": os.path.exists(full),
            "dir": os.path.isdir(full)}


def api_tail(self: Handler, req: dict):
    """增量读取文件尾部，供 `remotepaw tail -f` 轮询。offset 为上次读到的字节位置。"""
    full = resolve_path(req["path"], req.get("cwd"))
    p = Path(full)
    if not p.exists():
        return {"ok": False, "error": f"文件不存在: {full}"}
    if p.is_dir():
        return {"ok": False, "error": f"这是目录: {full}"}
    size = p.stat().st_size
    off = int(req.get("offset") or 0)
    if off <= 0:                      # 首次：只取尾部，避免把整个大日志读回来
        start = max(0, size - 65536)
    elif size < off:                  # 文件被截断或轮转了
        start = 0
    else:
        start = off
    with open(full, "rb") as f:
        f.seek(start)
        data = f.read(size - start)
    text = data.decode("utf-8", "replace")
    if off <= 0 and start > 0:        # 丢掉第一行残片
        nl = text.find("\n")
        if nl >= 0:
            text = text[nl + 1:]
    return {"ok": True, "path": full, "data": text, "offset": size, "size": size}


# ---------- 桌面 ----------

def api_screen(self: Handler, req: dict):
    r = _grab_screen(req.get("region"), bool(req.get("all")),
                     float(req.get("scale") or 1.0))
    return {"ok": True,
            "data": base64.b64encode(r["png"]).decode("ascii"),
            "width": r["width"], "height": r["height"],
            "screen_width": r["screen_width"], "screen_height": r["screen_height"],
            "origin": r["origin"], "scale": r["scale"]}


def api_mouse(self: Handler, req: dict):
    msg = _mouse_action(req.get("action") or "click",
                        req.get("x"), req.get("y"),
                        req.get("button") or "left",
                        int(req.get("count") or 1),
                        int(req.get("amount") or 0))
    return {"ok": True, "message": msg}


def api_key(self: Handler, req: dict):
    if req.get("text") is not None:
        msg = _type_text(req["text"], int(req.get("delay") or 0))
    else:
        msg = _key_combo(req.get("combo") or "", int(req.get("repeat") or 1))
    return {"ok": True, "message": msg}


def api_win(self: Handler, req: dict):
    action = req.get("action") or "list"
    if action == "list":
        return {"ok": True, "windows": _list_windows()}
    if action == "focus":
        return {"ok": True, **_focus_window(req.get("title") or "")}
    raise PortalError(f"不认识的窗口动作: {action}")


def api_record(self: Handler, req: dict):
    seconds = max(0.5, min(60.0, float(req.get("seconds") or 5)))
    fps = max(1, min(10, int(req.get("fps") or 2)))
    scale = float(req.get("scale") or 0.5)
    total = max(1, int(round(seconds * fps)))
    frames: list[bytes] = []
    w = h = 0
    t0 = time.time()
    for i in range(total):
        shot = _grab_screen(req.get("region"), bool(req.get("all")), scale,
                            encode_png=False)
        if not frames:
            w, h = shot["width"], shot["height"]
        frames.append(_rgba_to_rgb(shot["rgba"]))
        gap = t0 + (i + 1) / fps - time.time()
        if gap > 0:
            time.sleep(gap)
    gif = _gif_encode(frames, w, h, delay_cs=int(round(100 / fps)))
    return {"ok": True, "data": base64.b64encode(gif).decode("ascii"),
            "frames": len(frames), "width": w, "height": h}


def api_uia(self: Handler, req: dict):
    action = req.get("action") or "tree"
    r = _uia_action(action, req.get("title"),
                    name=req.get("name") or "",
                    type_=req.get("type") or "",
                    index=int(req.get("index") or 0),
                    value=req.get("value") or "",
                    exact=bool(req.get("exact")),
                    depth=int(req.get("depth") or 4),
                    max_nodes=int(req.get("max") or 400),
                    aid=req.get("id") or "")
    if action == "click" and r.get("method") == "point":
        el = r.get("element") or {}
        if el.get("w", 0) > 0 and el.get("h", 0) > 0:
            # 坐标点击要求目标窗口在前台，否则会点到盖在上面的窗口
            _focus_hwnd(r.get("hwnd") or 0)
            time.sleep(0.1)
            cx = int(el["x"] + el["w"] / 2)
            cy = int(el["y"] + el["h"] / 2)
            _mouse_action("click", cx, cy)
            r["clicked_at"] = [cx, cy]
        else:
            raise PortalError("这个控件既没有可用的 UIA 模式，也没有可见区域，点不了")
    return {"ok": True, **r}


def api_info(self: Handler, req: dict):
    info = {
        "ok": True, "version": VERSION,
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "python": platform.python_version(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "?",
        "cwd": os.getcwd(),
        "cpu": os.cpu_count(),
        "ips": lan_ips(),
        "shell": "cmd.exe" if os.name == "nt" else "/bin/sh",
        "encoding": self.server.encoding,
    }
    try:
        du = shutil.disk_usage(os.getcwd())
        info["disk"] = {"total": du.total, "free": du.free}
    except Exception:
        pass
    for tool in ("git", "node", "npm", "python", "docker", "go", "cargo", "java"):
        info.setdefault("tools", {})[tool] = shutil.which(tool) or ""
    return info


def _safe_members(tf: tarfile.TarFile, dest: str):
    """Validate ordinary files/directories, including on older Python versions.

    This is archive hygiene, not a sandbox against concurrent filesystem changes.
    Links and special entries are deliberately unsupported by directory transfer.
    """
    dest_abs = os.path.normcase(os.path.realpath(dest))
    for m in tf.getmembers():
        name = m.name
        if (name.startswith("/") or "\\" in name or ":" in name
                or ".." in name.split("/")):
            raise ValueError(f"压缩包里有越界路径: {m.name}")
        if not (m.isfile() or m.isdir()):
            raise ValueError(f"目录传输不支持链接或特殊文件: {m.name}")
        target = os.path.normcase(os.path.realpath(os.path.join(dest_abs, name)))
        if os.path.commonpath([dest_abs, target]) != dest_abs:
            raise ValueError(f"压缩包里有越界路径: {m.name}")
        yield m


def _extract_directory(raw: bytes, dest: str) -> int:
    """Preflight all members before extraction; fail rather than retry partially."""
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
            members = list(_safe_members(tf, dest))
            # tarfile stops at tar EOF, before gzip's CRC/trailer may be read.
            # Drain in bounded chunks before writing anything to the destination.
            while tf.fileobj.read(1024 * 1024):
                pass
            os.makedirs(dest, exist_ok=True)
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest, members=members, filter="data")
            else:  # Python versions without the backported extraction filter
                tf.extractall(dest, members=members)
            return sum(1 for m in members if m.isfile())
    except (OSError, EOFError, zlib.error, tarfile.TarError, ValueError, TypeError) as e:
        raise PortalError(f"目录解包失败（可能已写入部分文件，请检查后再重试）: {e}") from e


def _pack_directory(src, skip) -> tuple:
    """Share strict packing across CLI/MCP/server; never report partial success."""
    buf = io.BytesIO()
    skipped = set()
    files = 0

    def walk_error(error):
        raise error

    def regular_entry(member):
        if "\\" in member.name or ":" in member.name:
            raise ValueError(f"目录传输不支持反斜杠或冒号文件名: {member.name}")
        if not (member.isfile() or member.isdir()):
            raise ValueError(f"目录传输不支持链接或特殊文件: {member.name}")
        return member

    try:
        with tarfile.open(fileobj=buf, mode="w:gz", dereference=False) as tf:
            for root, dirs, names in os.walk(src, onerror=walk_error):
                skipped.update(d for d in dirs if d in skip)
                dirs[:] = sorted(d for d in dirs if d not in skip)
                for name in dirs + sorted(names):
                    if name in skip:
                        skipped.add(name)
                        continue
                    full = os.path.join(root, name)
                    rel = os.path.relpath(full, src)
                    before = len(tf.members)
                    tf.add(full, arcname=rel, recursive=False, filter=regular_entry)
                    # gettarinfo() returns None for e.g. UNIX sockets; add() then
                    # returns silently without invoking the filter at all.
                    if len(tf.members) != before + 1:
                        raise ValueError(f"目录条目未写入归档（不支持的文件类型）: {rel}")
                    if tf.members[-1].isfile():
                        files += 1
        return buf.getvalue(), files, skipped
    except (OSError, tarfile.TarError, ValueError) as e:
        raise PortalError(f"目录打包失败，传输未完成: {e}") from e


def api_tar(self: Handler, req: dict):
    dest = resolve_path(req["dest"], req.get("cwd"))
    raw = base64.b64decode(req.get("data") or "")
    files = _extract_directory(raw, dest)
    return {"ok": True, "dest": dest, "files": files, "bytes": len(raw)}


def api_untar(self: Handler, req: dict):
    src = resolve_path(req["path"], req.get("cwd"))
    if not os.path.isdir(src):
        return {"ok": False, "error": f"不是目录: {src}"}
    skip = set(req.get("skip") or [])
    raw, files, _ = _pack_directory(src, skip)
    return {"ok": True, "path": src, "files": files,
            "data": base64.b64encode(raw).decode("ascii")}


# ---------- 后台任务接口 ----------

def api_job_start(self: Handler, req: dict):
    cwd = resolve_path(req["cwd"]) if req.get("cwd") else None
    job = job_start(req["cmd"], cwd, req.get("shell"), req.get("name"),
                    self.server.encoding, self.server.no_chcp)
    return {"ok": True, "job": job_public(job)}


def api_job_logs(self: Handler, req: dict):
    jid = req.get("id") or ""
    with JOBS_LOCK:
        job = JOBS.get(jid)
    if not job:
        return {"ok": False, "error": f"没有这个任务: {jid}"}
    since = int(req.get("since") or 0)
    with job["lock"]:
        text = job["text"]
        offset = job["offset"]
    idx = max(0, since - offset)
    return {"ok": True, "text": text[idx:], "offset": offset + len(text),
            "job": job_public(job)}


def api_job_list(self: Handler, req: dict):
    with JOBS_LOCK:
        jobs = [job_public(j) for j in JOBS.values()]
    jobs.sort(key=lambda x: x["started"])
    return {"ok": True, "jobs": jobs}


def api_job_stop(self: Handler, req: dict):
    jid = req.get("id") or ""
    with JOBS_LOCK:
        job = JOBS.get(jid)
    if not job:
        return {"ok": False, "error": f"没有这个任务: {jid}"}
    kill_tree(job["proc"])
    return {"ok": True, "job": job_public(job)}


ROUTES = {
    "/exec": api_exec,
    "/read": api_read,
    "/write": api_write,
    "/ls": api_ls,
    "/stat": api_stat,
    "/resolve": api_resolve,
    "/tail": api_tail,
    "/screen": api_screen,
    "/mouse": api_mouse,
    "/key": api_key,
    "/win": api_win,
    "/uia": api_uia,
    "/record": api_record,
    "/info": api_info,
    "/tar": api_tar,
    "/untar": api_untar,
    "/job/start": api_job_start,
    "/job/logs": api_job_logs,
    "/job/list": api_job_list,
    "/job/stop": api_job_stop,
}


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------

def _write_private_text(path: Path, text: str) -> None:
    """Publish a complete UTF-8 file from a unique, private same-directory temp.

    Atomic replacement is not a process lock or a crash-durability guarantee.
    Existing directory permissions and Windows ACLs remain operator-managed.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp",
                                dir=str(path.parent))
    stream = None
    try:
        stream = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        with stream:
            stream.write(text)
        os.replace(name, path)
        name = None  # Replacement consumed our temporary directory entry.
    finally:
        if stream is None:
            os.close(fd)
        if name is not None:
            try:
                os.unlink(name)
            except OSError:
                pass  # A failed cleanup must not hide the original write error.


def load_config() -> dict:
    try:
        cfg = json.loads(CONF_FILE.read_text("utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("Configuration must be an object")
        cfg.setdefault("targets", {})
        if not isinstance(cfg["targets"], dict):
            raise ValueError("Targets must be an object")
        if cfg.get("default") is not None and not isinstance(cfg["default"], str):
            raise ValueError("Default target must be a string or null")
        return cfg
    except FileNotFoundError:
        return {"targets": {}, "default": None}
    except (OSError, UnicodeError, ValueError, RecursionError):
        # Never silently discard targets or echo potentially secret file data.
        die(f"无法读取配置或格式无效: {CONF_FILE}。请先备份并修复该文件；未重置配置。")


def save_config(cfg: dict) -> None:
    _write_private_text(CONF_FILE, json.dumps(cfg, ensure_ascii=False, indent=2))


def die(msg: str, code: int = 2):
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(code)


def get_target(args) -> dict:
    cfg = load_config()
    targets = cfg["targets"]
    name = getattr(args, "target", None) or (os.environ.get("REMOTEPAW_TARGET") or os.environ.get("PORTAL_TARGET")) or cfg.get("default")

    # 支持 -t host:port 直接临时连（令牌取 REMOTEPAW_TOKEN（兼容 PORTAL_TOKEN）环境变量）
    if name and ":" in name and name not in targets:
        host, _, port = name.rpartition(":")
        tok = (os.environ.get("REMOTEPAW_TOKEN") or os.environ.get("PORTAL_TOKEN"))
        if not tok:
            die("临时目标需要用 REMOTEPAW_TOKEN 环境变量提供令牌（兼容 PORTAL_TOKEN）")
        return {"name": name, "host": host, "port": int(port), "token": tok, "cwd": None}

    if not name:
        if len(targets) == 1:
            name = next(iter(targets))
        elif not targets:
            die("还没有配置任何目标。先在 B 上跑 `remotepaw serve`，再执行 `remotepaw add b IP:端口 --token=VALUE`")
        else:
            die("有多个目标，请用 -t 指定，例如 `remotepaw -t b exec \"ls\"`")

    if name not in targets:
        die(f"没有名为 {name} 的目标。已配置: {', '.join(targets) or '(空)'}")
    t = dict(targets[name])
    t["name"] = name
    t.setdefault("port", 8765)
    return t


def _headers(t: dict) -> dict:
    token = t.get("token")
    if not _token_is_header_safe(token):
        # http.client may include the entire invalid header value in its exception.
        raise PortalError("令牌格式无效：请使用不含空白的可打印 ASCII 字符，建议使用 B 端自动生成的令牌。")
    # Send the legacy header too so new clients can reach existing Portal servers.
    return {"X-RemotePaw-Token": token, "X-Portal-Token": token,
            "Content-Type": "application/json"}


def _conn(t: dict, timeout):
    try:
        return http.client.HTTPConnection(t["host"], int(t["port"]), timeout=timeout)
    except Exception as e:
        die(f"连接 {t['host']}:{t['port']} 失败: {e}")


def rpc(t: dict, path: str, payload: dict, timeout: float = 120) -> dict:
    headers = _headers(t)
    conn = _conn(t, timeout)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
    except ConnectionRefusedError:
        raise PortalError(
            f"连接被拒绝：{t['host']}:{t['port']}。确认 B 上 `remotepaw serve` 还在跑，防火墙是否放行。")
    except (TimeoutError, OSError) as e:
        raise PortalError(f"连接 {t['host']}:{t['port']} 失败（{type(e).__name__}: {e}）。"
                          f"检查网络、IP 是否正确。")
    except Exception as e:
        raise PortalError(f"请求 {path} 失败: {type(e).__name__}: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if resp.status == 401:
        raise PortalError("令牌不对（401）。检查 B 端打印的 token，或 `remotepaw add` 重新登记。")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise PortalError(f"服务端返回了非 JSON（HTTP {resp.status}）: {raw[:300]!r}")
    if not data.get("ok", True) and data.get("error"):
        raise PortalError(f"[B] {data['error']}")
    return data


def _exec_events(t: dict, payload: dict):
    """发起 /exec 请求并逐条 yield 事件。异常统一抛 PortalError，由调用方决定怎么报。"""
    headers = _headers(t)
    conn = _conn(t, None)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/exec", body=body, headers=headers)
        resp = conn.getresponse()
        if resp.status == 401:
            raise PortalError("令牌不对（401）。检查 B 端打印的 token，或 `remotepaw add` 重新登记。")
        if resp.status != 200:
            raise PortalError(f"HTTP {resp.status}: {resp.read()[:300]!r}")
        for line in resp:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line.decode("utf-8"))
            except ValueError as e:
                raise PortalError("执行响应损坏：不是有效的 UTF-8 JSON；远端执行结果未知") from e
            if not isinstance(ev, dict):
                raise PortalError("执行响应损坏：事件必须为对象；远端执行结果未知")
            if ev.get("ok") is False:
                yield ev                  # 兼容服务端在开始执行前返回的 JSON 拒绝
                return
            kind = ev.get("t")
            if not isinstance(kind, str):
                raise PortalError("执行响应损坏：事件缺少类型；远端执行结果未知")
            if kind in ("out", "err") and not isinstance(ev.get("d"), str):
                raise PortalError("执行响应损坏：输出必须为文本；远端执行结果未知")
            if kind == "exit" and type(ev.get("code")) is not int:
                raise PortalError("执行响应损坏：退出码必须为整数；远端执行结果未知")
            yield ev
            if kind == "exit":
                return
        raise PortalError("执行连接提前关闭：未收到退出码，远端执行结果未知；请先检查状态，不要盲目重试")
    except (OSError, http.client.HTTPException) as e:
        raise PortalError(
            f"执行连接失败（{type(e).__name__}）；远端执行结果未知，请先检查状态，不要盲目重试") from e
    finally:
        try:
            conn.close()
        except Exception:
            pass


def stream_exec(t: dict, cmd: str, cwd: str | None, timeout: float,
                shell: str | None, want_json: bool,
                stdin_b64: str | None = None) -> int:
    payload = {"cmd": cmd, "cwd": cwd, "timeout": timeout, "shell": shell}
    if stdin_b64:
        payload["stdin"] = stdin_b64
    code, out, err, ms = 0, [], [], 0
    broken = False
    try:
        for ev in _exec_events(t, payload):
            if ev.get("ok") is False:          # 服务端直接拒绝了这次调用
                msg = ev.get("error") or "未知错误"
                if want_json:
                    print(json.dumps({"code": 2, "ms": 0, "stdout": "",
                                      "stderr": msg}, ensure_ascii=False, indent=2))
                else:
                    sys.stderr.write(f"[B] {msg}\n")
                return 2
            k = ev.get("t")
            if k == "out":
                d = ev.get("d", "")
                if not want_json and not sys.stdout.isatty():
                    d = d.replace("\r\n", "\n")
                if want_json:
                    out.append(d)
                else:
                    try:
                        sys.stdout.write(d)
                        sys.stdout.flush()
                    except BrokenPipeError:    # 下游 | head 之类提前关了
                        broken = True
                        break
            elif k == "err":
                d = ev.get("d", "")
                if not want_json and not sys.stderr.isatty():
                    d = d.replace("\r\n", "\n")
                if want_json:
                    err.append(d)
                else:
                    try:
                        sys.stderr.write(d)
                        sys.stderr.flush()
                    except BrokenPipeError:
                        broken = True
                        break
            elif k == "exit":
                code = int(ev.get("code") or 0)
                ms = int(ev.get("ms") or 0)
        if want_json:
            print(json.dumps({"code": code, "ms": ms,
                              "stdout": "".join(out), "stderr": "".join(err)},
                             ensure_ascii=False, indent=2))
        return code
    except KeyboardInterrupt:
        sys.stderr.write("\n[remotepaw] 已中断连接；远端进程是否终止尚未确认，请先检查状态，不要盲目重试\n")
        return 130
    except RuntimeError as e:
        die(str(e))
    except PortalError as e:
        die(str(e))
    finally:
        if broken:
            # 避免解释器退出时再往已关闭的管道里 flush 一次，刷出一堆噪音
            try:
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            except Exception:
                pass


def collect_exec_payload(t: dict, payload: dict, on_event=None):
    """执行并收集输出。on_event 用于把每个事件转成进度通知。"""
    code, out, err = 0, [], []
    for ev in _exec_events(t, payload):
        if on_event:
            try:
                on_event(ev)
            except Exception:
                pass
        if ev.get("ok") is False:
            raise PortalError(ev.get("error") or "未知错误")
        k = ev.get("t")
        if k == "out":
            out.append(ev.get("d", ""))
        elif k == "err":
            err.append(ev.get("d", ""))
        elif k == "exit":
            code = int(ev.get("code") or 0)
    return code, "".join(out), "".join(err)


def collect_exec(t: dict, cmd: str, cwd: str | None = None,
                 timeout: float = 0, shell: str | None = None,
                 stdin_b64: str | None = None, on_event=None):
    """不打印，直接把输出收集起来返回 (退出码, stdout, stderr)。MCP 模式用。"""
    payload = {"cmd": cmd, "cwd": cwd, "timeout": timeout, "shell": shell}
    if stdin_b64:
        payload["stdin"] = stdin_b64
    return collect_exec_payload(t, payload, on_event)


def read_stdin_b64(spec: str | None) -> str | None:
    """--stdin - 从本机 stdin 读，--stdin file 从文件读。"""
    if not spec:
        return None
    try:
        data = sys.stdin.buffer.read() if spec == "-" else Path(spec).read_bytes()
    except Exception as e:
        die(f"读取 stdin 失败: {e}")
    return base64.b64encode(data).decode("ascii")


# ---------- 客户端子命令 ----------

def cmd_serve(args) -> int:
    if args.cwd:
        target_dir = resolve_path(args.cwd)
        if not os.path.isdir(target_dir):
            die(f"--cwd 指定的目录不存在: {target_dir}")
        os.chdir(target_dir)

    token = args.token
    if not token:
        try:
            if TOKEN_FILE.exists():
                token = TOKEN_FILE.read_text("utf-8").strip()
        except (OSError, UnicodeError):
            die(f"无法读取令牌文件: {TOKEN_FILE}。请检查权限和 UTF-8 格式；未重置令牌。")
        if not token:
            token = secrets.token_urlsafe(24)
    # 令牌是唯一凭证，短令牌等于没有。显式传入的太短就直接拒绝，
    # 文件里存的是旧的弱令牌（比如以前用 --token abc 试过）就重新生成。
    if len(token) < MIN_TOKEN_LEN:
        if args.token:
            die(f"令牌太短（{len(token)} 个字符），至少 {MIN_TOKEN_LEN} 位。\n"
                f"令牌是唯一凭证，短了等于没设。不传 --token 会自动生成一个。")
        token = secrets.token_urlsafe(24)
    if not _token_is_header_safe(token):
        die("令牌格式无效：请使用不含空白的可打印 ASCII 字符，建议不传 --token 以自动生成。")
    if args.encoding:
        enc = args.encoding
    elif os.name == "nt" and not args.no_chcp:
        enc = "utf-8"
    elif os.name == "nt":
        enc = locale.getpreferredencoding(False) or "utf-8"
    else:
        enc = "utf-8"

    try:
        srv = PortalServer((args.host, args.port), Handler, token, enc,
                           args.no_chcp, args.verbose)
    except OSError as e:
        die(f"监听 {args.host}:{args.port} 失败: {e}（端口被占用？换个 --port）")

    try:
        _write_private_text(TOKEN_FILE, token)
    except (OSError, UnicodeError):
        srv.server_close()
        die(f"无法保存令牌: {TOKEN_FILE}。请检查目录权限；服务未启动。")

    ips = lan_ips()
    ip = ips[0] if ips else "127.0.0.1"
    bar = "=" * 62
    print(bar)
    print(" RemotePaw（远程爪）已在 B 端启动  v" + VERSION)
    print(bar)
    print(f" 监听      : {args.host}:{args.port}")
    print(f" 本机 IP   : {', '.join(ips) or '127.0.0.1'}")
    print(f" 输出编码  : {enc}")
    print(f" 令牌      : {token}")
    print()
    print(" 在 A 电脑上执行（只需一次）：")
    if all(char.isalnum() or char in "-_" for char in token):
        print(f"   remotepaw add b {ip}:{args.port} --token={token}")
    else:
        print(f"   remotepaw add b {ip}:{args.port}")
        print("   令牌含特殊字符；请在命令的令牌输入提示后粘贴上方令牌，不要拼入 shell 命令。")
    print()
    print(f" 然后就能：  remotepaw -t b exec \"echo hello\"")
    print(bar)
    if args.host == "0.0.0.0":
        print(" 提示：正在监听所有网卡，请只在可信局域网/VPN 内使用。")
        print("       首次启动 Windows 会弹防火墙提示，记得勾选「专用网络」。")
        print(bar)
    sys.stdout.flush()

    # 预热：Windows 上这个进程的第一次 cmd 调用拿不到 chcp 65001 的效果，
    # 会让服务启动后的第一条命令中文变乱码（实测必现）。先空跑一条建立控制台状态。
    if os.name == "nt":
        try:
            subprocess.run("chcp 65001>nul", shell=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15)
        except Exception:
            pass

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[remotepaw] 正在关闭…")
    finally:
        with JOBS_LOCK:
            for j in JOBS.values():
                kill_tree(j["proc"])
        srv.server_close()
    return 0


def cmd_add(args) -> int:
    addr = args.addr
    if ":" in addr:
        host, _, port = addr.rpartition(":")
        port = int(port)
    else:
        host, port = addr, 8765
    token = args.token
    if not token:
        sys.stderr.write("B 端令牌: ")
        sys.stderr.flush()
        token = (sys.stdin.readline() or "").strip()
    if not token:
        die("必须提供令牌")
    if not _token_is_header_safe(token):
        die("令牌格式无效：请使用不含空白的可打印 ASCII 字符，建议使用 B 端自动生成的令牌。")
    cfg = load_config()
    cfg["targets"][args.name] = {"host": host, "port": port, "token": token,
                                 "cwd": args.cwd or None}
    if not cfg.get("default"):
        cfg["default"] = args.name
    save_config(cfg)
    print(f"已登记目标 {args.name} -> {host}:{port}" +
          (f"（默认目标）" if cfg.get("default") == args.name else ""))
    # 顺手做一次连通性检查
    try:
        info = rpc({"host": host, "port": port, "token": token}, "/info", {}, timeout=8)
        print(f"连通正常: {info['hostname']} / {info['os']} / 用户 {info['user']}")
    except (SystemExit, PortalError):
        print("（登记成功，但暂时连不上；确认 B 端已启动、IP 和防火墙没问题）")
    return 0


def cmd_rm(args) -> int:
    cfg = load_config()
    if args.name not in cfg["targets"]:
        die(f"没有这个目标: {args.name}")
    del cfg["targets"][args.name]
    if cfg.get("default") == args.name:
        cfg["default"] = next(iter(cfg["targets"]), None)
    save_config(cfg)
    print(f"已删除 {args.name}")
    return 0


def cmd_use(args) -> int:
    cfg = load_config()
    if args.name not in cfg["targets"]:
        die(f"没有这个目标: {args.name}")
    cfg["default"] = args.name
    save_config(cfg)
    print(f"默认目标 = {args.name}")
    return 0


def cmd_targets(args) -> int:
    cfg = load_config()
    if not cfg["targets"]:
        print("（还没有目标）在 B 上跑 `remotepaw serve`，然后 `remotepaw add b IP:端口 --token=VALUE`")
        return 0
    print(f"{'':2} {'名称':<10} {'地址':<24} {'会话目录'}")
    for name, t in cfg["targets"].items():
        mark = "*" if cfg.get("default") == name else " "
        print(f"{mark:2} {name:<10} {t['host'] + ':' + str(t.get('port', 8765)):<24} {t.get('cwd') or '-'}")
    return 0


def cmd_ping(args) -> int:
    t = get_target(args)
    info = rpc(t, "/info", {}, timeout=10)
    print(f"{t['name']} 在线")
    print(f"  主机   : {info['hostname']}")
    print(f"  系统   : {info['os']} ({info['arch']})  Python {info['python']}")
    print(f"  用户   : {info['user']}")
    print(f"  默认目录: {info['cwd']}")
    print(f"  IP     : {', '.join(info.get('ips') or [])}")
    tools = {k: v for k, v in (info.get("tools") or {}).items() if v}
    if tools:
        print(f"  可用工具: {', '.join(tools)}")
    return 0


def cmd_exec(args) -> int:
    t = get_target(args)
    cmd = " ".join(args.command).strip()
    if cmd.startswith("--"):
        cmd = cmd[2:].strip()
    if not cmd:
        die("命令为空")
    cwd = args.cwd or t.get("cwd")
    return stream_exec(t, cmd, cwd, args.timeout or 0, args.shell, args.json,
                       stdin_b64=read_stdin_b64(args.stdin))


def cmd_cd(args) -> int:
    t = get_target(args)
    cwd = t.get("cwd") or None
    r = rpc(t, "/resolve", {"path": args.path, "cwd": cwd})
    if not r.get("exists"):
        die(f"路径不存在: {r['path']}")
    if not r.get("dir"):
        die(f"不是目录: {r['path']}")
    cfg = load_config()
    cfg["targets"][t["name"]]["cwd"] = r["path"]
    save_config(cfg)
    print(r["path"])
    return 0


def cmd_pwd(args) -> int:
    t = get_target(args)
    print(t.get("cwd") or "(未设置，用 B 端默认目录)")
    return 0


def cmd_info(args) -> int:
    t = get_target(args)
    info = rpc(t, "/info", {})
    info.pop("ok", None)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_ls(args) -> int:
    t = get_target(args)
    r = rpc(t, "/ls", {"path": args.path or ".", "cwd": t.get("cwd")})
    print(f"# {r['path']}")
    for it in r["items"]:
        size = "" if it["dir"] else f"{it['size']:>10,}"
        print(f"{'d' if it['dir'] else '-'} {size:>10}  {it['mtime']:<16}  {it['name']}")
    return 0


def cmd_read(args) -> int:
    t = get_target(args)
    r = rpc(t, "/read", {"path": args.path, "cwd": t.get("cwd")}, timeout=300)
    if r.get("kind") == "text":
        if args.output:
            Path(args.output).write_bytes(r["data"].encode("utf-8"))
            print(f"已保存 {args.output} ({r['size']} bytes)")
        else:
            sys.stdout.write(r["data"])
    else:
        raw = base64.b64decode(r["data"])
        if args.output:
            Path(args.output).write_bytes(raw)
            print(f"已保存 {args.output} ({r['size']} bytes)")
        else:
            die(f"这是二进制文件（{r['size']} bytes），请用 -o 保存或用 pull 下载")
    return 0


def cmd_tail(args) -> int:
    t = get_target(args)
    off = 0
    first = True
    try:
        while True:
            r = rpc(t, "/tail", {"path": args.path, "cwd": t.get("cwd"),
                                 "offset": off}, timeout=60)
            d = r.get("data") or ""
            if d:
                sys.stdout.write(d)
                sys.stdout.flush()
            elif first and not args.follow:
                print(f"（{r['path']} 目前是空的，{r['size']} 字节）")
            off = r["offset"]
            first = False
            if not args.follow:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_screen(args) -> int:
    t = get_target(args)
    r = rpc(t, "/screen", {"region": args.region, "all": args.all,
                           "scale": args.scale}, timeout=180)
    out = Path(args.output or time.strftime("screen_%Y%m%d_%H%M%S.png"))
    data = base64.b64decode(r["data"])
    out.write_bytes(data)
    print(f"已保存 {out.resolve()}")
    print(f"  图片尺寸 : {r['width']}x{r['height']} 像素（{len(data) / 1024:.0f} KB）")
    print(f"  屏幕区域 : 原点 ({r['origin'][0]}, {r['origin'][1]})，"
          f"实际 {r['screen_width']}x{r['screen_height']} 像素")
    if r["scale"] and r["scale"] != 1.0:
        print(f"  缩放     : {r['scale']}（图片坐标 ÷ {r['scale']} = 屏幕坐标）")
    print("  提示     : 点某个位置用 `remotepaw mouse click X Y`，坐标用实际屏幕像素")
    return 0


def cmd_mouse(args) -> int:
    t = get_target(args)
    payload = {"action": args.action, "button": args.button,
               "count": args.count}
    coords = list(args.coords or [])
    if args.action == "move":
        if len(coords) < 2:
            die("用法: remotepaw mouse move X Y")
        payload["x"], payload["y"] = coords[0], coords[1]
    elif args.action == "click":
        if len(coords) >= 2:
            payload["x"], payload["y"] = coords[0], coords[1]
        elif args.at:
            payload["x"], payload["y"] = [int(v) for v in args.at.split(",")]
    elif args.action == "scroll":
        payload["amount"] = coords[0] if coords else 1
        if args.at:
            payload["x"], payload["y"] = [int(v) for v in args.at.split(",")]
    r = rpc(t, "/mouse", payload)
    print(r.get("message") or "完成")
    return 0


def cmd_key(args) -> int:
    t = get_target(args)
    r = rpc(t, "/key", {"combo": args.combo, "repeat": args.repeat})
    print(r.get("message") or "完成")
    return 0


def cmd_type(args) -> int:
    t = get_target(args)
    r = rpc(t, "/key", {"text": args.text, "delay": args.delay}, timeout=180)
    print(r.get("message") or "完成")
    return 0


def cmd_win(args) -> int:
    t = get_target(args)
    if args.action == "list":
        r = rpc(t, "/win", {"action": "list"})
        wins = r.get("windows") or []
        if not wins:
            print("（没有可见窗口）")
            return 0
        print(f"{'句柄':<12} {'位置':<18} 标题")
        for w in wins:
            x, y, ww, hh = w["rect"]
            mark = " [最小化]" if w.get("minimized") else ""
            print(f"{w['hwnd']:<12} {x},{y} {ww}x{hh}".ljust(32) + f"{w['title'][:60]}{mark}")
        return 0
    if args.action == "focus":
        if not args.title:
            die("用法: remotepaw win focus \"窗口标题的一部分\"")
        r = rpc(t, "/win", {"action": "focus", "title": args.title})
        w = r["window"]
        state = "已切到前台" if r.get("activated") else "找到窗口但没能切到前台"
        print(f"{state}: {w['title']}")
        return 0
    return 0


def _render_ui(items: list) -> None:
    for e in items:
        line = "  " * int(e.get("depth") or 0) + f"[{e.get('type') or '?'}]"
        if e.get("name"):
            line += f" {e['name']}"
        bits = []
        if e.get("aid"):
            bits.append(f"id={e['aid']}")
        if e.get("w") or e.get("h"):
            bits.append(f"@{e['x']},{e['y']} {e['w']}x{e['h']}")
        if e.get("enabled") is False:
            bits.append("disabled")
        if e.get("off"):
            bits.append("offscreen")
        if bits:
            line += "   " + "  ".join(bits)
        print(line)


def cmd_record(args) -> int:
    t = get_target(args)
    n = max(1, int(round(args.seconds * args.fps)))
    print(f"录制中：{args.seconds:g}s × {args.fps}fps = {n} 帧，缩放 {args.scale}…")
    r = rpc(t, "/record", {"seconds": args.seconds, "fps": args.fps,
                           "scale": args.scale, "region": args.region,
                           "all": args.all}, timeout=600)
    out = Path(args.output or time.strftime("record_%Y%m%d_%H%M%S.gif"))
    data = base64.b64decode(r["data"])
    out.write_bytes(data)
    print(f"已保存 {out.resolve()}")
    print(f"  {r['frames']} 帧，{r['width']}x{r['height']}，{len(data) / 1024:.0f} KB")
    return 0


def cmd_ui(args) -> int:
    t = get_target(args)
    act = getattr(args, "ui_cmd", None)
    if not act:
        die("用法: remotepaw ui tree|find|click|set|read|focus ...")
    payload = {
        "action": act,
        "title": getattr(args, "title", None),
        "type": getattr(args, "type", None),
        "index": getattr(args, "index", 0),
        "exact": getattr(args, "exact", False),
        "depth": getattr(args, "depth", 4),
        "max": getattr(args, "max", 400),
        "id": getattr(args, "id", None),
    }
    if act in ("find", "click", "set", "read", "focus", "patterns"):
        payload["name"] = args.text
    if act == "set":
        payload["value"] = args.value

    r = rpc(t, "/uia", payload, timeout=180)
    win = r.get("window") or "(前台窗口)"
    el = r.get("element") or {}
    label = el.get("name") or el.get("type") or "控件"

    if act == "tree":
        print(f"# {win}   共 {r.get('count', 0)} 个控件")
        _render_ui(r.get("elements") or [])
    elif act == "find":
        items = r.get("elements") or []
        print(f"# {win}   匹配 {len(items)} 个")
        _render_ui(items)
    elif act == "read":
        print(r.get("value", ""))
    elif act == "click":
        how = {"invoke": "UIA 调用", "select": "UIA 选中",
               "toggle": "UIA 切换", "point": "坐标点击"}.get(r.get("method"), r.get("method"))
        pos = f" @{r['clicked_at'][0]},{r['clicked_at'][1]}" if r.get("clicked_at") else ""
        print(f"已点击「{label}」（{how}）{pos}")
    elif act == "set":
        print(f"已填入「{label}」")
    elif act == "focus":
        print(f"已聚焦「{label}」")
    elif act == "patterns":
        pats = r.get("patterns") or []
        print(f"「{label}」支持: {', '.join(pats) if pats else '（无）'}")
    return 0


def cmd_write(args) -> int:
    t = get_target(args)
    p = Path(args.local)
    if not p.exists():
        die(f"本地文件不存在: {p}")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    r = rpc(t, "/write", {"path": args.remote, "data": b64, "cwd": t.get("cwd")},
            timeout=300)
    print(f"已写入 {t['name']}:{r['path']} ({r['bytes']} bytes)")
    return 0


def _is_remote_dir(t: dict, path: str) -> bool:
    try:
        r = rpc(t, "/stat", {"path": path, "cwd": t.get("cwd")}, timeout=15)
        return bool(r.get("exists") and r.get("dir"))
    except (SystemExit, PortalError):
        return False


def cmd_push(args) -> int:
    t = get_target(args)
    src = Path(args.local)
    if not src.exists():
        die(f"本地路径不存在: {src}")
    dest = args.dest
    if dest.startswith(t["name"] + ":"):
        dest = dest[len(t["name"]) + 1:]
    if src.is_dir():
        skip = set() if args.all else DEFAULT_SKIP
        raw, _, skipped = _pack_directory(src, skip)
        data = base64.b64encode(raw).decode("ascii")
        r = rpc(t, "/tar", {"dest": dest, "data": data, "cwd": t.get("cwd")},
                timeout=600)
        note = f"（跳过 {', '.join(sorted(skipped))}，要全量加 --all）" if skipped else ""
        print(f"已推送目录 {src} -> {t['name']}:{r['dest']}  {r['files']} 个文件 {note}")
    else:
        remote = dest
        if dest.endswith(("/", "\\")) or _is_remote_dir(t, dest):
            remote = dest.rstrip("/\\") + "/" + src.name
        b64 = base64.b64encode(src.read_bytes()).decode("ascii")
        r = rpc(t, "/write", {"path": remote, "data": b64, "cwd": t.get("cwd")},
                timeout=600)
        print(f"已推送 {src} -> {t['name']}:{r['path']} ({r['bytes']} bytes)")
    return 0


def _pull_destination(remote, local, is_dir=False) -> Path:
    """Resolve a local destination without parsing remote paths using the local OS."""
    target = Path(local) if local else None
    if not is_dir and local:
        separators = tuple(s for s in (os.sep, os.altsep) if s)
        if os.fspath(local).endswith(separators) and not target.is_dir():
            raise PortalError(f"本地目录不存在或不是目录: {local}；请先创建目录或指定完整文件名")

    def basename():
        # /... is an absolute POSIX path, where backslashes can be literal.
        # Server /stat returns resolved paths, avoiding ambiguous '.'/'..'.
        cls = PurePosixPath if remote.startswith("/") else PureWindowsPath
        name = cls(remote).name
        unsafe = (not name or name in (".", "..") or Path(name).name != name
                  or any(ord(c) == 0 for c in name))
        if os.name == "nt" and name:
            # Keep device rules consistent on Python 3.8+, not dependent on
            # evolving pathlib/os.path reserved-name tables.
            stem = name.partition(".")[0].rstrip(" ").upper()
            device = (stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                      or (len(stem) == 4 and stem[:3] in ("COM", "LPT")
                          and stem[3] in "123456789¹²³"))
            unsafe = (unsafe or device or name.endswith((" ", "."))
                      or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name))
        if unsafe:
            raise PortalError(f"无法从远端路径确定可用的本地文件名: {remote}；请显式指定 local")
        return name

    if target is None:
        target = Path(basename())
    if not is_dir and target.is_dir():
        target = target / basename()
    return target


def cmd_pull(args) -> int:
    t = get_target(args)
    remote = args.remote
    if remote.startswith(t["name"] + ":"):
        remote = remote[len(t["name"]) + 1:]
    local = args.local
    st = rpc(t, "/stat", {"path": remote, "cwd": t.get("cwd")})
    if not st.get("exists"):
        die(f"远端不存在: {remote}")
    target = _pull_destination(st.get("path") or remote, local, bool(st.get("dir")))
    if st.get("dir"):
        skip = set() if args.all else DEFAULT_SKIP
        r = rpc(t, "/untar", {"path": remote, "skip": sorted(skip),
                              "cwd": t.get("cwd")}, timeout=600)
        raw = base64.b64decode(r["data"])
        _extract_directory(raw, str(target))
        print(f"已拉取目录 {t['name']}:{r['path']} -> {target}  {r['files']} 个文件")
    else:
        r = rpc(t, "/read", {"path": remote, "cwd": t.get("cwd"), "force": True},
                timeout=600)
        if r.get("kind") == "text":
            target.write_bytes(r["data"].encode("utf-8"))
        else:
            target.write_bytes(base64.b64decode(r["data"]))
        print(f"已拉取 {t['name']}:{r['path']} -> {target} ({r['size']} bytes)")
    return 0


def cmd_sh(args) -> int:
    t = get_target(args)
    cwd = t.get("cwd") or ""
    cfg = load_config()
    print(f"进入 {t['name']} 的交互式 shell（输入 exit 退出，cd 切换目录）")
    while True:
        try:
            line = input(f"{t['name']}:{cwd or '~'}> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        line = line.strip()
        if not line:
            continue
        if line in ("exit", "quit", ":q"):
            return 0
        if line == "pwd":
            print(cwd or "(默认目录)")
            continue
        if line.startswith("cd ") or line == "cd":
            path = line[3:].strip() or "~"
            try:
                r = rpc(t, "/resolve", {"path": path, "cwd": cwd or None}, timeout=15)
            except (SystemExit, PortalError) as e:
                if isinstance(e, PortalError):
                    print(f"cd: {e}")
                continue
            if not r.get("exists") or not r.get("dir"):
                print(f"cd: 不是有效目录: {r.get('path')}")
                continue
            cwd = r["path"]
            cfg["targets"][t["name"]]["cwd"] = cwd
            save_config(cfg)
            continue
        code = stream_exec(t, line, cwd or None, 0, args.shell, False)
        if code:
            print(f"[退出码 {code}]")


def cmd_job(args) -> int:
    t = get_target(args)
    if args.job_cmd == "start":
        cmd = " ".join(args.command).strip()
        if cmd.startswith("--"):
            cmd = cmd[2:].strip()
        r = rpc(t, "/job/start", {"cmd": cmd, "cwd": args.cwd or t.get("cwd"),
                                  "name": args.name, "shell": args.shell})
        j = r["job"]
        print(f"已启动后台任务 {j['id']}  pid={j['pid']}  {j['name']}")
        print(f"看日志: remotepaw -t {t['name']} job logs {j['id']} -f")
        print(f"停掉  : remotepaw -t {t['name']} job stop {j['id']}")
        return 0
    if args.job_cmd == "list":
        r = rpc(t, "/job/list", {})
        if not r["jobs"]:
            print("（没有后台任务）")
            return 0
        for j in r["jobs"]:
            state = "运行中" if j["alive"] else f"已退出({j['code']})"
            print(f"{j['id']}  {state:<12} {j['uptime']:>6}s  {j['name']}")
        return 0
    if args.job_cmd == "logs":
        since = 0
        while True:
            r = rpc(t, "/job/logs", {"id": args.id, "since": since})
            txt = r.get("text") or ""
            if txt:
                sys.stdout.write(txt)
                sys.stdout.flush()
            since = r.get("offset") or since
            if not args.follow:
                return 0
            if not r["job"]["alive"]:
                print(f"\n[任务已结束，退出码 {r['job']['code']}]")
                return 0
            time.sleep(0.7)
    if args.job_cmd == "stop":
        r = rpc(t, "/job/stop", {"id": args.id})
        print(f"已终止 {args.id}")
        return 0
    return 0


# --------------------------------------------------------------------------
# MCP 模式：让支持 MCP 的 Agent 把 remotepaw 当原生工具调用
# --------------------------------------------------------------------------

class PortalError(Exception):
    """可预期的业务错误，由最外层统一转成友好提示。"""


MCP_TOOLS = [
    {
        "name": "remotepaw_exec",
        "description": "在远端机器上执行一条命令，返回输出和退出码。适合构建、测试、git、安装依赖。"
                       "常驻进程（dev server、watch）请改用 remotepaw_job_start。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的命令，可以多行"},
                "cwd": {"type": "string", "description": "工作目录，省略则用会话目录"},
                "timeout": {"type": "number", "description": "超时秒数，0 或省略表示不限"},
                "shell": {"type": "string", "enum": ["cmd", "powershell", "sh"],
                          "description": "用哪个 shell 执行"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "remotepaw_read",
        "description": "读取远端机器上的文本文件内容。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "remotepaw_write",
        "description": "把内容写入远端机器上的文件（覆盖），父目录不存在会自动创建。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"},
                           "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "remotepaw_ls",
        "description": "列出远端机器上的目录内容。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "省略则为当前目录"}},
        },
    },
    {
        "name": "remotepaw_push",
        "description": "把本机（AI 所在的机器）的文件或目录上传到远端。",
        "inputSchema": {
            "type": "object",
            "properties": {"local": {"type": "string"},
                           "dest": {"type": "string"}},
            "required": ["local", "dest"],
        },
    },
    {
        "name": "remotepaw_pull",
        "description": "把远端的文件或目录下载到本机（AI 所在的机器）。",
        "inputSchema": {
            "type": "object",
            "properties": {"remote": {"type": "string"},
                           "local": {"type": "string", "description": "省略用远端同名；单文件可指定已有目录，目录传输合并内容到此路径"}},
            "required": ["remote"],
        },
    },
    {
        "name": "remotepaw_job_start",
        "description": "在远端后台启动一个常驻命令（dev server、watch 模式），立即返回任务 id。",
        "inputSchema": {
            "type": "object",
            "properties": {"command": {"type": "string"},
                           "cwd": {"type": "string"},
                           "name": {"type": "string", "description": "任务别名，便于识别"}},
            "required": ["command"],
        },
    },
    {
        "name": "remotepaw_job_logs",
        "description": "读取远端后台任务的日志（增量），用于检查服务是否正常启动。",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"},
                           "since": {"type": "number", "description": "上次返回的 offset，省略为从头"}},
            "required": ["id"],
        },
    },
    {
        "name": "remotepaw_job_stop",
        "description": "停止远端后台任务。",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "remotepaw_info",
        "description": "查看远端机器的系统信息：系统版本、用户、IP、已安装的工具链。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "remotepaw_screenshot",
        "description": "截取远端机器的屏幕并直接返回图片，可以看到当前桌面/窗口长什么样。"
                       "用于确认 UI 状态、找按钮位置、核对操作结果。默认缩到 0.5 省流量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {"type": "string", "description": "只截一块，格式 x,y,w,h"},
                "all": {"type": "boolean", "description": "截所有显示器（默认只截主屏）"},
                "scale": {"type": "number", "description": "缩小比例 0~1，默认 0.5"},
            },
        },
    },
    {
        "name": "remotepaw_mouse",
        "description": "在远端机器上操作鼠标。坐标是屏幕物理像素，可以先 remotepaw_screenshot 再定位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["move", "click", "down", "up", "scroll"]},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "count": {"type": "number", "description": "点击次数，2 就是双击"},
                "amount": {"type": "number", "description": "scroll 时滚几格，负数是向上"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "remotepaw_keyboard",
        "description": "在远端机器上敲键盘：给 combo 发组合键（如 ctrl+s），给 text 输入一段文本（支持中文）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "combo": {"type": "string", "description": "组合键，例如 ctrl+s、alt+f4、enter"},
                "text": {"type": "string", "description": "要输入的文本"},
                "repeat": {"type": "number"},
            },
        },
    },
    {
        "name": "remotepaw_windows",
        "description": "列出远端机器的可见窗口，或把某个窗口切到前台（操作 GUI 前通常要先 focus）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "focus"]},
                "title": {"type": "string", "description": "focus 时用，窗口标题的一部分"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "remotepaw_ui",
        "description": "操作远端 GUI 的控件树，比坐标点击稳得多：列控件、按名字点按钮、给输入框填值、"
                       "读控件文本。窗口移动或分辨率变化都不受影响。优先用这个，"
                       "找不到控件时再用 remotepaw_screenshot + remotepaw_mouse。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["tree", "find", "click", "set", "read", "focus", "patterns"],
                           "description": "tree 看结构 / find 搜索 / click 点 / set 填值 / read 读文本 / focus 聚焦 / patterns 看支持的操作"},
                "name": {"type": "string", "description": "控件名字的一部分（默认模糊匹配）"},
                "id": {"type": "string", "description": "AutomationId，精确定位用"},
                "type": {"type": "string", "description": "控件类型，如 Button / Edit / MenuItem"},
                "value": {"type": "string", "description": "set 时要填入的内容"},
                "title": {"type": "string", "description": "目标窗口标题的一部分，省略则用前台窗口"},
                "index": {"type": "number", "description": "匹配到多个时取第几个，默认 0"},
                "depth": {"type": "number", "description": "tree 的深度，默认 4"},
            },
            "required": ["action"],
        },
    },
]


def _mcp_text(s: str, is_err: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": is_err}


def _fmt_ls(items: list) -> str:
    lines = []
    for it in items:
        kind = "d" if it["dir"] else "-"
        size = "" if it["dir"] else f"{it['size']:>10,}"
        lines.append(f"{kind} {size:>10}  {it['mtime']:<16}  {it['name']}")
    return "\n".join(lines) or "（空目录）"


def mcp_call(t: dict, params: dict, send=None) -> dict:
    name = params.get("name")
    if isinstance(name, str) and name.startswith("portal_"):
        name = "remotepaw_" + name[len("portal_"):]  # legacy MCP alias
    a = params.get("arguments") or {}
    try:
        if name == "remotepaw_exec":
            payload = {"cmd": a["command"], "cwd": a.get("cwd"),
                       "timeout": float(a.get("timeout") or 0),
                       "shell": a.get("shell")}
            if a.get("stdin"):
                payload["stdin"] = base64.b64encode(
                    str(a["stdin"]).encode("utf-8")).decode("ascii")

            # 客户端要是给了 progressToken，就把输出边跑边推过去，
            # 长构建时对方能看到进度而不是干等
            token = (params.get("_meta") or {}).get("progressToken")
            on_event = None
            if token is not None and send:
                state = {"n": 0, "last": 0.0, "tail": ""}

                def on_event(ev):
                    k = ev.get("t")
                    if k not in ("out", "err"):
                        return
                    d = ev.get("d") or ""
                    state["n"] += len(d)
                    lines = [ln for ln in d.splitlines() if ln.strip()]
                    if lines:
                        state["tail"] = lines[-1][:120]
                    now = time.time()
                    if now - state["last"] > 0.2:
                        state["last"] = now
                        send({"jsonrpc": "2.0", "method": "notifications/progress",
                              "params": {"progressToken": token,
                                         "progress": state["n"],
                                         "message": state["tail"] or "运行中…"}})

            code, out, err = collect_exec_payload(t, payload, on_event)
            body = out
            if err:
                body += ("\n" if body else "") + "[stderr]\n" + err
            if code:
                body += f"\n[exit code: {code}]"
            return _mcp_text(body or f"[无输出，exit code: {code}]", is_err=bool(code))

        if name == "remotepaw_read":
            r = rpc(t, "/read", {"path": a["path"], "cwd": t.get("cwd")}, timeout=300)
            if r.get("kind") == "text":
                return _mcp_text(r["data"])
            return _mcp_text(f"（二进制文件，{r['size']} 字节，请用 remotepaw_pull 下载）", True)

        if name == "remotepaw_write":
            b64 = base64.b64encode(a.get("content", "").encode("utf-8")).decode("ascii")
            r = rpc(t, "/write", {"path": a["path"], "data": b64,
                                  "cwd": t.get("cwd")}, timeout=300)
            return _mcp_text(f"已写入 {r['path']}（{r['bytes']} 字节）")

        if name == "remotepaw_ls":
            r = rpc(t, "/ls", {"path": a.get("path") or ".", "cwd": t.get("cwd")})
            return _mcp_text(f"{r['path']}\n" + _fmt_ls(r["items"]))

        if name == "remotepaw_push":
            src = Path(a["local"])
            if not src.exists():
                return _mcp_text(f"本机路径不存在: {src}", True)
            if src.is_dir():
                raw, _, _ = _pack_directory(src, DEFAULT_SKIP)
                data = base64.b64encode(raw).decode("ascii")
                r = rpc(t, "/tar", {"dest": a["dest"], "data": data,
                                    "cwd": t.get("cwd")}, timeout=600)
                return _mcp_text(f"已推送 {src} -> {r['dest']}（{r['files']} 个文件）")
            b64 = base64.b64encode(src.read_bytes()).decode("ascii")
            r = rpc(t, "/write", {"path": a["dest"], "data": b64,
                                  "cwd": t.get("cwd")}, timeout=600)
            return _mcp_text(f"已推送 {src} -> {r['path']}")

        if name == "remotepaw_pull":
            remote = a["remote"]
            st = rpc(t, "/stat", {"path": remote, "cwd": t.get("cwd")})
            if not st.get("exists"):
                return _mcp_text(f"远端不存在: {remote}", True)
            target = _pull_destination(st.get("path") or remote, a.get("local"),
                                       bool(st.get("dir")))
            if st.get("dir"):
                r = rpc(t, "/untar", {"path": remote, "skip": sorted(DEFAULT_SKIP),
                                      "cwd": t.get("cwd")}, timeout=600)
                _extract_directory(base64.b64decode(r["data"]), str(target))
                return _mcp_text(f"已拉取 {r['path']} -> {target}（{r['files']} 个文件）")
            r = rpc(t, "/read", {"path": remote, "cwd": t.get("cwd"), "force": True},
                    timeout=600)
            if r.get("kind") == "text":
                target.write_bytes(r["data"].encode("utf-8"))
            else:
                target.write_bytes(base64.b64decode(r["data"]))
            return _mcp_text(f"已拉取 {r['path']} -> {target}（{r['size']} 字节）")

        if name == "remotepaw_job_start":
            r = rpc(t, "/job/start", {"cmd": a["command"], "cwd": a.get("cwd"),
                                      "name": a.get("name")})
            j = r["job"]
            return _mcp_text(f"已启动任务 {j['id']}（pid {j['pid']}）。"
                             f"用 remotepaw_job_logs 查看输出。")

        if name == "remotepaw_job_logs":
            r = rpc(t, "/job/logs", {"id": a["id"],
                                     "since": int(a.get("since") or 0)})
            j = r["job"]
            state = "运行中" if j["alive"] else f"已退出(code {j['code']})"
            return _mcp_text(f"[{state}] offset={r['offset']}\n{r.get('text') or '（暂无输出）'}")

        if name == "remotepaw_job_stop":
            rpc(t, "/job/stop", {"id": a["id"]})
            return _mcp_text(f"已终止 {a['id']}")

        if name == "remotepaw_info":
            info = rpc(t, "/info", {})
            info.pop("ok", None)
            tools = {k: v for k, v in (info.pop("tools", None) or {}).items() if v}
            info["available_tools"] = sorted(tools)
            return _mcp_text(json.dumps(info, ensure_ascii=False, indent=2))

        if name == "remotepaw_screenshot":
            scale = float(a.get("scale") or 0.5)
            r = rpc(t, "/screen", {"region": a.get("region"),
                                   "all": bool(a.get("all")),
                                   "scale": scale}, timeout=180)
            note = (f"图片 {r['width']}x{r['height']}，实际屏幕 {r['screen_width']}x"
                    f"{r['screen_height']}，原点 ({r['origin'][0]},{r['origin'][1]})")
            if scale != 1.0:
                note += f"。坐标换算：图片坐标 ÷ {scale} = 屏幕坐标"
            return {"content": [
                {"type": "text", "text": note},
                {"type": "image", "data": r["data"], "mimeType": "image/png"},
            ]}

        if name == "remotepaw_mouse":
            r = rpc(t, "/mouse", {
                "action": a.get("action") or "click",
                "x": a.get("x"), "y": a.get("y"),
                "button": a.get("button") or "left",
                "count": int(a.get("count") or 1),
                "amount": int(a.get("amount") or 0),
            })
            return _mcp_text(r.get("message") or "完成")

        if name == "remotepaw_keyboard":
            if a.get("text") is not None:
                r = rpc(t, "/key", {"text": str(a["text"])}, timeout=180)
            else:
                r = rpc(t, "/key", {"combo": a.get("combo") or "",
                                    "repeat": int(a.get("repeat") or 1)})
            return _mcp_text(r.get("message") or "完成")

        if name == "remotepaw_windows":
            if (a.get("action") or "list") == "focus":
                r = rpc(t, "/win", {"action": "focus", "title": a.get("title") or ""})
                state = "已切到前台" if r.get("activated") else "找到但没能切到前台"
                return _mcp_text(f"{state}：{r['window']['title']}")
            r = rpc(t, "/win", {"action": "list"})
            wins = r.get("windows") or []
            if not wins:
                return _mcp_text("（没有可见窗口）")
            return _mcp_text("\n".join(
                f"{w['hwnd']}  {w['rect'][0]},{w['rect'][1]} "
                f"{w['rect'][2]}x{w['rect'][3]}  {w['title']}"
                + (" [最小化]" if w.get("minimized") else "") for w in wins))

        if name == "remotepaw_ui":
            act = a.get("action") or "tree"
            r = rpc(t, "/uia", {
                "action": act, "title": a.get("title"),
                "name": a.get("name") or "", "id": a.get("id") or "",
                "type": a.get("type") or "", "value": a.get("value") or "",
                "index": int(a.get("index") or 0),
                "depth": int(a.get("depth") or 4),
                "max": int(a.get("max") or 400),
            }, timeout=180)
            if act in ("tree", "find"):
                items = r.get("elements") or []
                lines = []
                for e in items:
                    line = "  " * int(e.get("depth") or 0) + f"[{e.get('type')}]"
                    if e.get("name"):
                        line += f" {e['name']}"
                    bits = []
                    if e.get("aid"):
                        bits.append(f"id={e['aid']}")
                    if e.get("w") or e.get("h"):
                        bits.append(f"@{e['x']},{e['y']} {e['w']}x{e['h']}")
                    if e.get("enabled") is False:
                        bits.append("disabled")
                    if bits:
                        line += "   " + "  ".join(bits)
                    lines.append(line)
                head = f"{r.get('window') or '(前台窗口)'}，{len(items)} 个控件"
                return _mcp_text(head + "\n" + "\n".join(lines))
            el = r.get("element") or {}
            label = el.get("name") or el.get("type") or "控件"
            if act == "read":
                return _mcp_text(f"{label} = {r.get('value', '')}")
            if act == "patterns":
                return _mcp_text(f"{label} 支持: {', '.join(r.get('patterns') or []) or '（无）'}")
            if act == "click":
                how = {"invoke": "UIA 调用", "select": "UIA 选中", "toggle": "UIA 切换",
                       "legacy": "MSAA 默认动作", "point": "坐标点击"}.get(r.get("method"), r.get("method"))
                return _mcp_text(f"已点击「{label}」（{how}）")
            if act == "set":
                return _mcp_text(f"已填入「{label}」")
            return _mcp_text(f"已聚焦「{label}」")

        return _mcp_text(f"未知工具: {name}", True)
    except PortalError as e:
        return _mcp_text(str(e), True)


def cmd_mcp(args) -> int:
    t = get_target(args)
    # MCP is newline-delimited UTF-8, independent of the terminal locale.
    # StringIO fallbacks keep in-process embedding/tests possible.
    inp = getattr(sys.stdin, "buffer", sys.stdin)
    out = sys.stdout
    binary_out = getattr(out, "buffer", None)

    def encode_response(obj):
        try:
            # Escaping also permits JSON's escaped lone surrogates without an
            # encoding failure. Never emit non-JSON NaN/Infinity extensions.
            return json.dumps(obj, ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError, OverflowError, RecursionError):
            mid = obj.get("id") if isinstance(obj, dict) else None
            return json.dumps(error(mid, -32603, "Response serialization failed"),
                              ensure_ascii=True, allow_nan=False)

    def send(obj) -> None:
        # Encode each response once: a bad result must not discard the other
        # responses in a batch. Socket/pipe writes are deliberately not retried.
        if isinstance(obj, list):
            wire = "[" + ",".join(encode_response(reply) for reply in obj) + "]\n"
        else:
            wire = encode_response(obj) + "\n"
        if binary_out is not None:
            binary_out.write(wire.encode("utf-8"))
            binary_out.flush()
        else:
            out.write(wire)
            out.flush()

    def error(mid, code, message):
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": code, "message": message}}

    def reject_constant(value):
        raise ValueError("Non-finite JSON number")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("JSON number exceeds finite float range")
        return number

    def handle(msg):
        if not isinstance(msg, dict):
            return error(None, -32600, "Invalid request")
        # We do not send client-directed requests. Ignore unsolicited replies
        # rather than responding to a response and creating an error loop.
        if (msg.get("jsonrpc") == "2.0" and "method" not in msg
                and ("result" in msg or "error" in msg)):
            return None
        mid = msg.get("id")
        method = msg.get("method")
        if (msg.get("jsonrpc") != "2.0" or not isinstance(method, str)
                or ("id" in msg and type(mid) not in (str, int))):
            return error(None, -32600, "Invalid request")
        if "id" not in msg:  # Never execute a tool call sent as a notification.
            return None
        if method not in ("initialize", "tools/list", "tools/call", "ping"):
            return error(mid, -32601, f"未实现: {method}")
        params = msg.get("params", {})
        if not isinstance(params, dict):
            return error(mid, -32602, "Invalid params: expected an object")
        if method == "initialize" and (not isinstance(params.get("protocolVersion"), str)
                                        or not params["protocolVersion"]):
            return error(mid, -32602, "Invalid params: protocolVersion must be a nonempty string")
        if method == "tools/call" and (not isinstance(params.get("name"), str)
                                       or not isinstance(params.get("arguments", {}), dict)):
            return error(mid, -32602, "Invalid params: expected tool name and argument object")
        try:
            if method == "initialize":
                res = {
                    # Negotiate only a version this implementation supports;
                    # do not echo unknown/future capabilities into existence.
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "remotepaw", "version": VERSION},
                }
            elif method == "tools/list":
                res = {"tools": MCP_TOOLS}
            elif method == "tools/call":
                res = mcp_call(t, params, send)
            else:  # ping
                res = {}
            return {"jsonrpc": "2.0", "id": mid, "result": res}
        except Exception as e:
            return error(mid, -32603, f"{type(e).__name__}: {e}")

    sys.stderr.write(f"[remotepaw] MCP 模式已启动，目标 {t['name']}"
                     f"（{t['host']}:{t['port']}）\n")
    for raw in inp:
        if not raw.strip():
            continue
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            msg = json.loads(raw, parse_constant=reject_constant, parse_float=finite_float)
        except (ValueError, UnicodeError, RecursionError):
            send(error(None, -32700, "Parse error"))
            continue
        if isinstance(msg, list):
            if not msg:
                send(error(None, -32600, "Invalid request"))
                continue
            # Sequential dispatch preserves tool ordering. Notifications never
            # execute tools or acquire response slots in a batch.
            replies = [handle(item) for item in msg]
            replies = [reply for reply in replies if reply is not None]
            if replies:
                send(replies)
        else:
            reply = handle(msg)
            if reply is not None:
                send(reply)
    return 0


# --------------------------------------------------------------------------
# 自启动 / 诊断
# --------------------------------------------------------------------------

def _startup_cmd_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData/Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / \
        "Programs" / "Startup" / "portal-serve.cmd"


def cmd_autostart(args) -> int:
    if os.name != "nt":
        die("自启动目前只实现了 Windows。Linux 可以自己写一个 systemd --user 单元：\n"
            "  ~/.config/systemd/user/remotepaw.service -> ExecStart=/usr/bin/python3 "
            f"{Path(__file__).resolve()} serve")

    path = _startup_cmd_path()
    if args.action == "status":
        if path.exists():
            print(f"已开启：{path}")
            print("内容：")
            print(path.read_text("utf-8", errors="replace"))
        else:
            print("未开启")
        return 0

    if args.action == "remove":
        if path.exists():
            path.unlink()
            print("已关闭开机自启")
        else:
            print("本来就没开启")
        return 0

    # install
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    runner = pyw if pyw.exists() else exe
    script = Path(__file__).resolve()
    cwd = args.cwd or os.getcwd()
    if not os.path.isdir(cwd):
        die(f"目录不存在: {cwd}")
    cmd = f'start "" "{runner}" "{script}" serve'
    if args.port != 8765:
        cmd += f" --port {args.port}"
    cmd += f' --cwd "{cwd}"'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("@echo off\r\n" + cmd + "\r\n")
    print(f"已开启开机自启：{path}")
    print(f"  启动命令: {cmd}")
    print("  下次登录 Windows 时自动在后台起服务（无窗口）。")
    print("  想立刻生效，可以手动跑一遍上面那条命令。")
    return 0


# Bound every doctor read, including files that grow while being read. This is
# deliberately separate from load_config(): diagnostics must never call die(),
# repair files, resolve targets, or include file/exception data in their output.
DOCTOR_MAX_FILE_BYTES = 1024 * 1024


def _doctor_read_utf8(path: Path):
    import stat
    try:
        # Follow existing symlinks, but do not open devices/FIFOs that could
        # block forever. This preflight is not a race-proof filesystem sandbox.
        if not stat.S_ISREG(path.stat().st_mode):
            return "unreadable", None
        with path.open("rb") as stream:
            raw = stream.read(DOCTOR_MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "unreadable", None
    if len(raw) > DOCTOR_MAX_FILE_BYTES:
        return "oversized", None
    try:
        return "ok", raw.decode("utf-8")
    except UnicodeError:
        return "encoding", None


def _doctor_host_is_valid(host) -> bool:
    """Lexical validation only; never resolve a hostname or inspect the network."""
    if not isinstance(host, str) or not host or len(host) > 253:
        return False
    import unicodedata
    if any(unicodedata.category(c).startswith("C") or c in "/\\?#@" or
           c.isspace() for c in host):
        return False
    if ":" in host:
        import ipaddress
        try:
            literal = host[1:-1] if host.startswith("[") and host.endswith("]") else host
            # IPv6Address learned scope IDs in Python 3.9. Validate the zone
            # lexically here and pass only the address to support Python 3.8.
            address, separator, zone = literal.partition("%")
            if separator and (not zone or not all(
                    c.isascii() and (c.isalnum() or c in "_-.") for c in zone)):
                return False
            ipaddress.IPv6Address(address)
            return True
        except ValueError:
            return False
    try:
        ascii_host = host.encode("idna").decode("ascii")
        if ascii_host.endswith("."):
            ascii_host = ascii_host[:-1]
    except UnicodeError:
        return False
    return bool(ascii_host) and all(
        1 <= len(label) <= 63 and label[0] != "-" and label[-1] != "-"
        and all(c.isascii() and (c.isalnum() or c == "-") for c in label)
        for label in ascii_host.split("."))


def _doctor_reject_constant(_value):
    # Python's JSON parser otherwise accepts non-JSON NaN/Infinity values.
    raise ValueError


def _doctor_install_status():
    """Compare installed distribution metadata against the running code.

    Local-only and static: never prints paths, environment names or exception
    text. Covers both the PyPI name and the deprecated portal-remote alias.
    Running from a source checkout without an installed distribution is
    normal info; stale, mismatched or unreadable installs fail so the user
    can fix the environment. This is not a security audit.
    """
    import importlib.metadata
    import re
    wanted = {"remotepaw", "portal-remote"}
    names = set()
    versions = set()
    try:
        for dist in importlib.metadata.distributions():
            try:
                name = re.sub(r"[-_.]+", "-", (dist.metadata["Name"] or "").strip().lower())
            except Exception:
                continue
            if name in wanted:
                # Repeated sys.path entries may expose the same metadata twice.
                # Distinct distributions can overlap even when versions match.
                names.add(name)
                versions.add(str(getattr(dist, "version", None) or ""))
    except Exception:
        return "fail", "无法读取已安装发行包元数据；请手动检查当前 Python 环境。"
    if not names:
        return "info", "以源码方式运行，未检测到已安装的发行包；首次安装可正常继续。"
    if len(names) > 1:
        return "fail", "同时检测到 remotepaw 和旧版 portal-remote 发行包。请在独立环境中仅安装 remotepaw。"
    if versions != {VERSION}:
        return "fail", "已安装发行包版本与正在运行的代码不一致；请在同一环境重新安装并清理旧环境。"
    return "ok", "已安装发行包版本与正在运行的代码一致。"


def _doctor_python_status():
    """Report the running interpreter as a local, static check.

    RemotePaw supports Python >=3.8 and recommends a maintained 3.12/3.13
    installation. Older-but-supported interpreters are info, not failure; the
    message only contains the public version tuple, never paths or environment
    names. This is not a compatibility or security certification beyond the
    declared support floor.
    """
    vi = sys.version_info
    label = "{}.{}".format(vi[0], vi[1])
    if vi[:2] >= (3, 12):
        return "ok", "正在使用受推荐的维护中 Python {}。".format(label)
    if vi[:2] >= (3, 8):
        return "info", "正在使用 Python {}；建议使用维护中的 3.12/3.13 以获得最佳兼容性。".format(label)
    return "fail", "正在使用不受支持的 Python {}；RemotePaw 需要 >=3.8。".format(label)


def doctor_report() -> dict:
    """Read only RemotePaw's own local files, installed distribution metadata
    and the running interpreter version, then return static, redacted checks.

    Unknown configuration keys are ignored. No values (even target names or
    exception types) may flow into check IDs/messages. Remote health is outside
    this report's scope; the existing ping command is the explicit opt-in probe.
    """
    checks = []

    def check(check_id, status, message):
        checks.append({"id": check_id, "status": status, "message": message})

    def read_file(path, check_id, label):
        state, text = _doctor_read_utf8(path)
        messages = {
            "missing": ("info", label + "缺失；首次安装可正常继续。"),
            "unreadable": ("fail", label + "无法读取；请手动检查本地文件权限或类型。"),
            "oversized": ("fail", label + "超过诊断读取上限；未解析文件内容。"),
            "encoding": ("fail", label + "不是有效 UTF-8；请手动修复。"),
        }
        if state != "ok":
            status, message = messages[state]
            check(check_id, status, message)
        return text

    check("scope", "info", "始终仅做本地只读诊断；不联系目标，不读取 AI 客户端配置。远端探测请显式运行 ping。")
    text = read_file(CONF_FILE, "config", "本地配置文件")
    if text is not None:
        try:
            cfg = json.loads(text, parse_constant=_doctor_reject_constant)
        except (ValueError, RecursionError):
            check("config", "fail", "本地配置不是有效 JSON；请手动修复。")
        else:
            if not isinstance(cfg, dict) or not isinstance(cfg.get("targets", {}), dict):
                check("config", "fail", "本地配置结构无效；配置和目标集合必须是对象。")
            else:
                check("config", "ok", "本地配置可读取且基本结构有效。")
                targets = cfg.get("targets", {})
                default = cfg.get("default")
                if default is not None and (not isinstance(default, str) or default not in targets):
                    check("default", "fail", "默认目标无效；必须为空或指向已登记目标。")
                else:
                    check("default", "ok", "默认目标引用有效或未设置。")
                invalid = False
                for target in targets.values():
                    if not isinstance(target, dict):
                        invalid = True
                        continue
                    port = target.get("port", 8765)
                    if (not _doctor_host_is_valid(target.get("host")) or
                            not isinstance(port, int) or isinstance(port, bool) or
                            not 1 <= port <= 65535 or
                            (target.get("cwd") is not None and not isinstance(target["cwd"], str))):
                        invalid = True
                    if not _token_is_header_safe(target.get("token")):
                        invalid = True
                if invalid:
                    check("targets", "fail", "目标字段无效；请手动检查主机、端口、令牌及工作目录类型。")
                elif not targets:
                    check("targets", "info", "尚未登记目标；首次安装可正常继续。")
                else:
                    check("targets", "ok", "已登记目标的本地字段格式有效；未验证远端可用性。")

    token = read_file(TOKEN_FILE, "server_token", "本地服务端令牌文件")
    if token is not None:
        token = token.strip()
        if len(token) < MIN_TOKEN_LEN or not _token_is_header_safe(token):
            check("server_token", "fail", "本地服务端令牌格式无效；需足够长度且可安全用于请求头。")
        else:
            check("server_token", "ok", "本地服务端令牌格式有效；未显示或发送令牌。")
    status, message = _doctor_install_status()
    check("install", status, message)
    status, message = _doctor_python_status()
    check("python", status, message)
    return {"schema_version": 1, "version": VERSION,
            "ok": not any(c["status"] == "fail" for c in checks), "checks": checks}


def cmd_doctor(args) -> int:
    report = doctor_report()
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=True))
    else:
        print("remotepaw doctor (always local / 始终本地只读)")
        for item in report["checks"]:
            print("  [{}] {}: {}".format(item["status"].upper(), item["id"], item["message"]))
    return 0 if report["ok"] else 1


def cmd_selftest(args) -> int:
    """本机起一个临时服务端，把所有链路跑一遍。不需要第二台机器。"""
    import tempfile as _tf

    srv = PortalServer(("127.0.0.1", 0), Handler, "selftest", "utf-8", False, False)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t = {"name": "selftest", "host": "127.0.0.1", "port": port,
         "token": "selftest", "cwd": None}
    results = []

    def check(name, fn):
        try:
            detail = fn()
            results.append((True, name, detail or ""))
        except Exception as e:
            results.append((False, name, f"{type(e).__name__}: {e}"))

    def soft(name, fn):
        """没有交互桌面的机器上跳过，不算失败。"""
        try:
            results.append((True, name, fn() or ""))
        except Exception as e:
            results.append((None, name, f"跳过（{e}）"))

    def expect(cond, msg):
        if not cond:
            raise AssertionError(msg)

    tmp = Path(_tf.mkdtemp(prefix="remotepaw_selftest_"))
    # 自检里不要硬编码 `python`：Linux 上可能只有 python3，CI 会挂
    PYQ = f'"{sys.executable}"'
    try:
        check("/info 可达", lambda: rpc(t, "/info", {}, timeout=10)["hostname"])

        def _exec_basic():
            code, out, _ = collect_exec(t, "echo hello-remotepaw")
            expect(code == 0, f"退出码 {code}")
            expect("hello-remotepaw" in out, f"输出不对: {out!r}")
            return "echo 正常"
        check("exec 基本执行", _exec_basic)

        def _exec_code():
            code, _, _ = collect_exec(t, f'{PYQ} -c "import sys;sys.exit(7)"')
            expect(code == 7, f"期望 7，实际 {code}")
            return "退出码透传"
        check("exec 退出码", _exec_code)

        def _exec_multiline():
            code, out, _ = collect_exec(t, "echo 第一行\necho 第二行中文")
            expect(code == 0, f"退出码 {code}")
            expect("第二行中文" in out, f"多行中文不对: {out!r}")
            return "多行 + 中文"
        check("exec 多行中文", _exec_multiline)

        def _exec_stdin():
            b64 = base64.b64encode(b"payload-123\n").decode("ascii")
            code, out, _ = collect_exec(
                t, f'{PYQ} -c "import sys;print(sys.stdin.read().strip())"',
                stdin_b64=b64)
            expect("payload-123" in out, f"stdin 没传到: {out!r}")
            return "stdin 透传"
        check("exec --stdin", _exec_stdin)

        def _file_roundtrip():
            p = str(tmp / "rt.txt")
            b64 = base64.b64encode("中文往返\n".encode("utf-8")).decode("ascii")
            rpc(t, "/write", {"path": p, "data": b64})
            r = rpc(t, "/read", {"path": p})
            expect("中文往返" in r["data"], f"读回不一致: {r['data']!r}")
            return "写入/读回一致"
        check("文件读写", _file_roundtrip)

        def _tar():
            src = tmp / "src"
            (src / "sub").mkdir(parents=True, exist_ok=True)
            (src / "a.txt").write_text("AAA", "utf-8")
            (src / "sub" / "b.txt").write_text("中文BBB", "utf-8")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for root, _dirs, names in os.walk(src):
                    for n in names:
                        full = os.path.join(root, n)
                        tf.add(full, arcname=os.path.relpath(full, src))
            data = base64.b64encode(buf.getvalue()).decode("ascii")
            dest = str(tmp / "dst")
            r = rpc(t, "/tar", {"dest": dest, "data": data})
            expect(r["files"] == 2, f"文件数 {r['files']}")
            got = rpc(t, "/read", {"path": str(Path(dest) / "sub" / "b.txt")})
            expect("中文BBB" in got["data"], "目录内容不对")
            return f"{r['files']} 个文件"
        check("目录打包传输", _tar)

        def _tail():
            p = tmp / "t.log"
            p.write_text("第1行\n第2行\n第3行\n", "utf-8")
            r = rpc(t, "/tail", {"path": str(p), "offset": 0})
            expect("第3行" in r["data"], f"尾部不对: {r['data']!r}")
            r2 = rpc(t, "/tail", {"path": str(p), "offset": r["offset"]})
            expect(r2["data"] == "", f"增量应为空，实际 {r2['data']!r}")
            return "首次读尾部 + 增量为空"
        check("tail", _tail)

        def _job():
            r = rpc(t, "/job/start", {"cmd": "echo job-started", "name": "selftest"})
            jid = r["job"]["id"]
            for _ in range(50):
                lg = rpc(t, "/job/logs", {"id": jid, "since": 0})
                if "job-started" in (lg.get("text") or ""):
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("等不到任务输出")
            rpc(t, "/job/stop", {"id": jid})
            return f"任务 {jid} 启动/取日志/停止"
        check("后台任务", _job)

        def _auth():
            try:
                rpc({"host": "127.0.0.1", "port": port, "token": "wrong"}, "/info", {})
            except PortalError as e:
                expect("401" in str(e) or "令牌" in str(e), f"错误信息不对: {e}")
                return "错误令牌被拒绝"
            raise AssertionError("错误令牌竟然通过了")
        check("令牌校验", _auth)

        def _screen():
            r = rpc(t, "/screen", {"scale": 0.25}, timeout=120)
            png = base64.b64decode(r["data"])
            expect(png[:8] == b"\x89PNG\r\n\x1a\n", "返回的不是 PNG")
            expect(r["width"] > 0 and r["height"] > 0, "尺寸为 0")
            return f"{r['width']}x{r['height']}，{len(png) // 1024} KB"
        soft("屏幕截图", _screen)

        def _windows():
            r = rpc(t, "/win", {"action": "list"})
            expect(isinstance(r.get("windows"), list), "返回格式不对")
            return f"{len(r['windows'])} 个可见窗口"
        soft("窗口枚举", _windows)

        def _gif():
            w, h = 64, 48
            frame = bytes([(i * 7) % 256 for i in range(w * h * 3)])
            g = _gif_encode([frame, frame], w, h, 50)
            expect(g[:6] == b"GIF89a", "文件头不对")
            expect(g[-1] == 0x3B, "缺结束符")
            expect(g.count(b"\x21\xF9\x04") == 2, "帧数不对")
            idx = _map_to_palette(bytes([0, 0, 0, 255, 255, 255]),
                                  [(0, 0, 0), (255, 255, 255)], {})
            expect(list(idx) == [0, 1], "调色板映射不对")
            return f"{len(g)} 字节，2 帧"
        check("GIF 编码", _gif)

        def _uia():
            r = rpc(t, "/uia", {"action": "tree", "depth": 1, "max": 5}, timeout=120)
            expect(isinstance(r.get("elements"), list), "控件树格式不对")
            return f"{r.get('count', 0)} 个控件（{r.get('window') or '前台窗口'}）"
        soft("控件树", _uia)
    finally:
        with JOBS_LOCK:
            for j in JOBS.values():
                kill_tree(j["proc"])
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"remotepaw selftest  (临时服务 127.0.0.1:{port})")
    print("=" * 60)
    for st, name, detail in results:
        tag = "OK" if st is True else ("SKIP" if st is None else "FAIL")
        print(f"  [{tag:<4}] {name}: {detail}")
    print("=" * 60)
    bad = [r for r in results if r[0] is False]
    passed = len([r for r in results if r[0] is True])
    if bad:
        print(f"{len(bad)} 项失败。这是本机环境问题，把上面的输出发给开发者。")
        return 1
    print(f"{passed} 项通过，这个工具在本机工作正常。")
    return 0


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    # 子命令也能带 -t，且不覆盖顶层已给的 -t（SUPPRESS 是关键）
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-t", "--target", default=argparse.SUPPRESS,
                        help="目标名，或 host:port")

    p = argparse.ArgumentParser(
        prog="remotepaw", description="RemotePaw（远程爪）—— 让你的 AI，操作另一台电脑",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""常用例子:
  B 端:  python remotepaw.py serve
  A 端:  python remotepaw.py add b 192.168.1.20:8765 --token=VALUE
         python remotepaw.py -t b exec "npm test"
         python remotepaw.py exec -t b --cwd /srv/app "git status"
         python remotepaw.py -t b push ./dist /srv/app
         python remotepaw.py -t b sh
""")
    p.add_argument("-t", "--target", default=None,
                   help="目标名，或 host:port（配合 REMOTEPAW_TOKEN，兼容 PORTAL_TOKEN）")
    p.add_argument("--version", action="version", version="remotepaw " + VERSION)
    sub = p.add_subparsers(dest="cmd")

    def sp(name, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    s = sp("serve", help="在 B 端启动服务")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--token", default=None)
    s.add_argument("--cwd", default=None, help="服务端默认工作目录")
    s.add_argument("--encoding", default=None, help="子进程输出编码，默认 utf-8")
    s.add_argument("--no-chcp", action="store_true", help="不自动 chcp 65001（老系统兼容）")
    s.add_argument("-v", "--verbose", action="store_true")

    a = sp("add", help="登记一个目标")
    a.add_argument("name")
    a.add_argument("addr", help="IP:端口，例如 192.168.1.20:8765")
    a.add_argument("--token", default=None)
    a.add_argument("--cwd", default=None)

    r = sp("rm", help="删除目标")
    r.add_argument("name")
    u = sp("use", help="设为默认目标")
    u.add_argument("name")
    sp("targets", help="列出目标")
    sp("ping", help="测试连通性")

    e = sp("exec", help="在 B 上执行命令（流式输出）")
    e.add_argument("--cwd", default=None)
    e.add_argument("--timeout", type=float, default=0)
    e.add_argument("--shell", default=None, help="cmd / powershell / sh")
    e.add_argument("--json", action="store_true", help="把输出打包成 JSON 返回")
    e.add_argument("--stdin", default=None, metavar="FILE|-",
                   help="把本地文件或标准输入喂给远端命令")
    e.add_argument("command", nargs=argparse.REMAINDER)

    c = sp("cd", help="切换 B 上的会话目录")
    c.add_argument("path", nargs="?", default="~")
    sp("pwd", help="显示会话目录")
    sp("info", help="查看 B 的系统信息")

    l = sp("ls", help="列目录")
    l.add_argument("path", nargs="?", default=".")

    rd = sp("read", help="读取远端文本文件")
    rd.add_argument("path")
    rd.add_argument("-o", "--output", default=None)

    tl = sp("tail", help="看远端文件末尾，-f 实时跟随（看日志用）")
    tl.add_argument("path")
    tl.add_argument("-f", "--follow", action="store_true")
    tl.add_argument("--interval", type=float, default=1.0, help="轮询间隔秒数")

    w = sp("write", help="把本地文件写到远端")
    w.add_argument("local")
    w.add_argument("remote")

    sc = sp("screen", help="截取 B 的屏幕（需要 B 有交互桌面）")
    sc.add_argument("-o", "--output", default=None)
    sc.add_argument("--region", default=None, metavar="x,y,w,h", help="只截一块")
    sc.add_argument("--all", action="store_true", help="截所有显示器（默认只截主屏）")
    sc.add_argument("--scale", type=float, default=1.0, help="缩小比例（0~1），省流量")

    rc = sp("record", help="录一段屏幕 GIF（需要 B 有交互桌面）")
    rc.add_argument("-o", "--output", default=None)
    rc.add_argument("--seconds", type=float, default=5)
    rc.add_argument("--fps", type=int, default=2, help="帧率，1~10")
    rc.add_argument("--scale", type=float, default=0.5)
    rc.add_argument("--region", default=None, metavar="x,y,w,h")
    rc.add_argument("--all", action="store_true")

    ms = sp("mouse", help="鼠标：move / click / down / up / scroll")
    ms.add_argument("action", choices=["move", "click", "down", "up", "scroll"])
    ms.add_argument("coords", nargs="*", type=int, help="x y（scroll 时是格数）")
    ms.add_argument("--at", default=None, metavar="x,y", help="click 时指定坐标")
    ms.add_argument("--button", default="left", choices=["left", "right", "middle"])
    ms.add_argument("--count", type=int, default=1)

    kk = sp("key", help="发送组合键，例如 ctrl+s、alt+f4、win+d")
    kk.add_argument("combo")
    kk.add_argument("--repeat", type=int, default=1)

    ty = sp("type", help="输入文本（支持中文，走 Unicode 不受键盘布局影响）")
    ty.add_argument("text")
    ty.add_argument("--delay", type=int, default=0, help="每个字符后等待毫秒")

    wn = sp("win", help="窗口：list 列出 / focus 切到前台")
    wn.add_argument("action", choices=["list", "focus"])
    wn.add_argument("title", nargs="?", default=None)

    ui = sp("ui", help="控件树：按名字找控件、点击、填值（比坐标点稳）")
    uisub = ui.add_subparsers(dest="ui_cmd")

    def uip(name, help_text):
        q = uisub.add_parser(name, parents=[common], help=help_text)
        q.add_argument("--title", default=None, help="目标窗口标题的一部分")
        q.add_argument("--id", default=None, help="按 AutomationId 精确定位")
        q.add_argument("--type", default=None, help="限定控件类型，如 Button / Edit")
        q.add_argument("--exact", action="store_true", help="名字完全匹配")
        return q

    ut = uisub.add_parser("tree", parents=[common], help="打印控件树")
    ut.add_argument("--title", default=None, help="目标窗口标题的一部分")
    ut.add_argument("--depth", type=int, default=4)
    ut.add_argument("--max", type=int, default=400)
    uf = uip("find", "按名字搜控件")
    uf.add_argument("text")
    uc = uip("click", "按名字点控件")
    uc.add_argument("text")
    uc.add_argument("--index", type=int, default=0, help="匹配到多个时点第几个")
    us = uip("set", "给输入框填值")
    us.add_argument("text")
    us.add_argument("value")
    ur = uip("read", "读控件的值/文本")
    ur.add_argument("text")
    uo = uip("focus", "把焦点给某个控件")
    uo.add_argument("text")
    up = uip("patterns", "看控件支持哪些操作（诊断用）")
    up.add_argument("text")

    pu = sp("push", help="上传文件/目录到 B")
    pu.add_argument("local")
    pu.add_argument("dest")
    pu.add_argument("--all", action="store_true", help="包含 node_modules/.git 等")

    pl = sp("pull", help="从 B 下载文件/目录")
    pl.add_argument("remote")
    pl.add_argument("local", nargs="?", default=None,
                    help="省略用远端同名；文件可指定已有目录；目录合并内容到此路径")
    pl.add_argument("--all", action="store_true")

    sh = sp("sh", help="交互式 shell")
    sh.add_argument("--shell", default=None)

    j = sp("job", help="后台任务（跑 dev server 等）")
    jsub = j.add_subparsers(dest="job_cmd")
    js = jsub.add_parser("start", parents=[common])
    js.add_argument("--cwd", default=None)
    js.add_argument("--name", default=None)
    js.add_argument("--shell", default=None)
    js.add_argument("command", nargs=argparse.REMAINDER)
    jsub.add_parser("list", parents=[common])
    jl = jsub.add_parser("logs", parents=[common])
    jl.add_argument("id")
    jl.add_argument("--follow", "-f", action="store_true")
    jst = jsub.add_parser("stop", parents=[common])
    jst.add_argument("id")

    sp("mcp", help="以 MCP 服务器模式运行（给支持 MCP 的 Agent 当原生工具）")

    au = sp("autostart", help="Windows 当前用户登录自启（不是系统服务）")
    au.add_argument("action", choices=["install", "remove", "status"])
    au.add_argument("--cwd", default=None, help="自启时的工作目录")
    au.add_argument("--port", type=int, default=8765)

    doctor = sp("doctor", help="始终本地只读诊断（always local，不探测远端）",
                description="始终仅检查本地 RemotePaw 配置和令牌（always local）。"
                            "即使指定 -t 也不会联系目标；远端连通性请显式运行 ping。"
                            "不读取 AI 客户端配置，不修改文件、权限或状态。")
    doctor.add_argument("--json", action="store_true", help="输出版本化的脱敏 JSON 报告")
    sp("selftest", help="主动自检：会执行命令，Windows 含桌面操作")

    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return 0

    table = {
        "serve": cmd_serve, "add": cmd_add, "rm": cmd_rm, "use": cmd_use,
        "targets": cmd_targets, "ping": cmd_ping, "exec": cmd_exec,
        "cd": cmd_cd, "pwd": cmd_pwd, "info": cmd_info, "ls": cmd_ls,
        "read": cmd_read, "tail": cmd_tail, "write": cmd_write,
        "push": cmd_push, "pull": cmd_pull, "sh": cmd_sh, "job": cmd_job,
        "screen": cmd_screen, "mouse": cmd_mouse, "key": cmd_key,
        "type": cmd_type, "win": cmd_win, "ui": cmd_ui, "record": cmd_record,
        "mcp": cmd_mcp, "autostart": cmd_autostart, "doctor": cmd_doctor,
        "selftest": cmd_selftest,
    }
    fn = table.get(args.cmd)
    if not fn:
        parser.print_help()
        return 2
    try:
        return fn(args) or 0
    except PortalError as e:
        die(str(e))


def cli() -> None:
    """console_scripts 入口（pip 安装后的 `remotepaw` 命令走这里）。"""
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    cli()
