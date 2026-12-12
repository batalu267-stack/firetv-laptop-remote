"""Real-time laptop keyboard & trackpad remote for Amazon Fire TV & Android TV.

Starts lightweight detached `toybox nc` listeners on the TV for the kernel
virtual mouse (`kcmouse`) and keyboard (`amzkeyboard`), then streams raw Linux
`input_event` frames over LAN TCP (with TCP_NODELAY, SO_KEEPALIVE, heartbeat,
and automatic ADB localhost-forward fallback).
"""

import concurrent.futures
import os
import queue
import re
import select
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

BASE_DIR = Path(__file__).resolve().parent


def load_dotenv(env_path) -> dict:
    """Parse key=value pairs from an optional local .env file without extra deps."""
    env_path = Path(env_path)
    cfg = {}
    if not env_path.is_file():
        return cfg
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def resolve_adb_path(configured: str = "adb") -> str:
    """Locate the `adb` binary from config, PATH, or standard SDK locations."""
    if configured and Path(configured).exists():
        return configured
    found = shutil.which(configured or "adb") or shutil.which("adb")
    if found:
        return found
    home = Path.home()
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = [
        home / "platform-tools" / "adb.exe",
        home / "platform-tools" / "adb",
        local_app / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        Path("/usr/bin/adb"),
        Path("/usr/local/bin/adb"),
    ]
    for p in candidates:
        if str(p) and p.is_file():
            return str(p)
    return configured or "adb"


DOTENV = load_dotenv(BASE_DIR / ".env")
ADB_PATH = resolve_adb_path(os.environ.get("ADB_PATH") or DOTENV.get("ADB_PATH", ""))
CONFIGURED_IP = (os.environ.get("FIRETV_IP") or DOTENV.get("FIRETV_IP", "")).strip()
ADB_PORT = int(os.environ.get("ADB_PORT") or DOTENV.get("ADB_PORT", "5555"))
MOUSE_PORT = int(os.environ.get("MOUSE_PORT") or DOTENV.get("MOUSE_PORT", "19833"))
KBD_PORT = int(os.environ.get("KBD_PORT") or DOTENV.get("KBD_PORT", "19835"))

# Linux input_event types
EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02

SYN_REPORT = 0x00
REL_X = 0x00
REL_Y = 0x01
REL_WHEEL = 0x08

BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112

# Linux KEY_* codes supported by /dev/input/eventX (Generic.kl / amzkeyboard)
KEY_ESC = 1
KEY_1 = 2
KEY_2 = 3
KEY_3 = 4
KEY_4 = 5
KEY_5 = 6
KEY_6 = 7
KEY_7 = 8
KEY_8 = 9
KEY_9 = 10
KEY_0 = 11
KEY_MINUS = 12
KEY_EQUAL = 13
KEY_BACKSPACE = 14
KEY_TAB = 15
KEY_Q = 16
KEY_W = 17
KEY_E = 18
KEY_R = 19
KEY_T = 20
KEY_Y = 21
KEY_U = 22
KEY_I = 23
KEY_O = 24
KEY_P = 25
KEY_LEFTBRACE = 26
KEY_RIGHTBRACE = 27
KEY_ENTER = 28
KEY_LEFTCTRL = 29
KEY_A = 30
KEY_S = 31
KEY_D = 32
KEY_F = 33
KEY_G = 34
KEY_H = 35
KEY_J = 36
KEY_K = 37
KEY_L = 38
KEY_SEMICOLON = 39
KEY_APOSTROPHE = 40
KEY_GRAVE = 41
KEY_LEFTSHIFT = 42
KEY_BACKSLASH = 43
KEY_Z = 44
KEY_X = 45
KEY_C = 46
KEY_V = 47
KEY_B = 48
KEY_N = 49
KEY_M = 50
KEY_COMMA = 51
KEY_DOT = 52
KEY_SLASH = 53
KEY_SPACE = 57
KEY_UP = 103
KEY_PAGEUP = 104
KEY_LEFT = 105
KEY_RIGHT = 106
KEY_DOWN = 108
KEY_PAGEDOWN = 109
KEY_DELETE = 111
KEY_MUTE = 113
KEY_VOLUMEDOWN = 114
KEY_VOLUMEUP = 115
KEY_MENU = 139
KEY_BACK = 158
KEY_PLAYPAUSE = 164
KEY_HOMEPAGE = 172
KEY_SELECT = 0x161
KEY_DPAD_CENTER = 0x60

REMOTE_TCP_KEYS = {
    KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT,
    KEY_BACK, KEY_HOMEPAGE, KEY_MENU, KEY_PLAYPAUSE,
    KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP, KEY_SELECT,
}

ADB_KEYEVENT_MAP = {
    KEY_BACKSPACE: 67,
    KEY_ENTER: 66,
    KEY_TAB: 61,
    KEY_SPACE: 62,
    KEY_DELETE: 112,
    KEY_PAGEUP: 92,
    KEY_PAGEDOWN: 93,
}

CHAR_MAP = {
    "a": (KEY_A, False), "b": (KEY_B, False), "c": (KEY_C, False),
    "d": (KEY_D, False), "e": (KEY_E, False), "f": (KEY_F, False),
    "g": (KEY_G, False), "h": (KEY_H, False), "i": (KEY_I, False),
    "j": (KEY_J, False), "k": (KEY_K, False), "l": (KEY_L, False),
    "m": (KEY_M, False), "n": (KEY_N, False), "o": (KEY_O, False),
    "p": (KEY_P, False), "q": (KEY_Q, False), "r": (KEY_R, False),
    "s": (KEY_S, False), "t": (KEY_T, False), "u": (KEY_U, False),
    "v": (KEY_V, False), "w": (KEY_W, False), "x": (KEY_X, False),
    "y": (KEY_Y, False), "z": (KEY_Z, False),
    "1": (KEY_1, False), "2": (KEY_2, False), "3": (KEY_3, False),
    "4": (KEY_4, False), "5": (KEY_5, False), "6": (KEY_6, False),
    "7": (KEY_7, False), "8": (KEY_8, False), "9": (KEY_9, False),
    "0": (KEY_0, False),
    "!": (KEY_1, True), "@": (KEY_2, True), "#": (KEY_3, True),
    "$": (KEY_4, True), "%": (KEY_5, True), "^": (KEY_6, True),
    "&": (KEY_7, True), "*": (KEY_8, True), "(": (KEY_9, True),
    ")": (KEY_0, True),
    "-": (KEY_MINUS, False), "_": (KEY_MINUS, True),
    "=": (KEY_EQUAL, False), "+": (KEY_EQUAL, True),
    "[": (KEY_LEFTBRACE, False), "{": (KEY_LEFTBRACE, True),
    "]": (KEY_RIGHTBRACE, False), "}": (KEY_RIGHTBRACE, True),
    "\\": (KEY_BACKSLASH, False), "|": (KEY_BACKSLASH, True),
    ";": (KEY_SEMICOLON, False), ":": (KEY_SEMICOLON, True),
    "'": (KEY_APOSTROPHE, False), '"': (KEY_APOSTROPHE, True),
    "`": (KEY_GRAVE, False), "~": (KEY_GRAVE, True),
    ",": (KEY_COMMA, False), "<": (KEY_COMMA, True),
    ".": (KEY_DOT, False), ">": (KEY_DOT, True),
    "/": (KEY_SLASH, False), "?": (KEY_SLASH, True),
    " ": (KEY_SPACE, False), "\n": (KEY_ENTER, False), "\t": (KEY_TAB, False),
}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    CHAR_MAP[_ch.upper()] = (CHAR_MAP[_ch][0], True)

KEYSYM_MAP = {
    "Return": KEY_SELECT,
    "KP_Enter": KEY_SELECT,
    "BackSpace": KEY_BACKSPACE,
    "Escape": KEY_BACK,
    "Up": KEY_UP,
    "Down": KEY_DOWN,
    "Left": KEY_LEFT,
    "Right": KEY_RIGHT,
    "Prior": KEY_PAGEUP,
    "Next": KEY_PAGEDOWN,
    "Delete": KEY_DELETE,
    "space": KEY_SPACE,
}


def pack_event(ev_type: int, code: int, value: int, is_64bit: bool = False) -> bytes:
    """Pack a single Linux input_event struct (16 bytes on 32-bit, 24 bytes on 64-bit)."""
    fmt = "<QQHHi" if is_64bit else "<IIHHi"
    return struct.pack(fmt, 0, 0, ev_type, code, value)


def syn_packet(events, is_64bit: bool = False) -> bytes:
    """Pack a sequence of (type, code, value) tuples terminated by SYN_REPORT."""
    buf = bytearray()
    for t, c, v in events:
        buf += pack_event(t, c, v, is_64bit)
    buf += pack_event(EV_SYN, SYN_REPORT, 0, is_64bit)
    return bytes(buf)


def get_local_subnet_prefix() -> str:
    """Detect the active local IPv4 /24 prefix without sending network traffic."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
        parts = local_ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3])
    except OSError:
        pass
    return "192.168.1"


class FireTVStreamBridge:
    """Maintains low-latency TCP streams with heartbeat and auto-reconnect."""

    def __init__(self, status_cb, initial_ip: str = CONFIGURED_IP):
        self.status_cb = status_cb
        self.preferred_ip = initial_ip.strip()
        self.device_ip = None
        self.device = None
        self.mouse_sock = None
        self.kbd_sock = None
        self.mouse_node = "/dev/input/event3"
        self.kbd_node = "/dev/input/event5"
        self.kbd_is_alphabetic = False
        self.is_64bit = False
        self._adb_shell_proc = None
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.last_io_ts = 0.0
        self.worker = threading.Thread(target=self._run_worker, daemon=True)
        self.worker.start()

    def _adb(self, args, timeout=6):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                [ADB_PATH, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=flags,
            )
            return res.returncode, res.stdout.strip(), res.stderr.strip()
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as exc:
            return 1, "", str(exc)

    def _probe_port(self, ip: str, port: int, timeout: float = 0.35) -> bool:
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return True
        except OSError:
            return False

    def _candidate_ips(self):
        prefix = get_local_subnet_prefix()
        ips = [f"{prefix}.{i}" for i in range(1, 255)]
        if self.preferred_ip:
            ips = [self.preferred_ip] + [ip for ip in ips if ip != self.preferred_ip]
        return ips

    def _find_ips_with_port(self, port: int):
        candidates = self._candidate_ips()
        if self.preferred_ip and self._probe_port(self.preferred_ip, port, timeout=0.45):
            return [self.preferred_ip]

        hits = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
            futs = {ex.submit(self._probe_port, ip, port, 0.35): ip for ip in candidates}
            for f in concurrent.futures.as_completed(futs):
                if f.result():
                    hits.append(futs[f])
        return hits

    def _discover_device_and_nodes(self):
        open_ips = self._find_ips_with_port(ADB_PORT)
        target_ip = None
        for ip in open_ips:
            dev = f"{ip}:{ADB_PORT}"
            self._adb(["connect", dev], timeout=4)
            rc2, boot, _ = self._adb(["-s", dev, "shell", "getprop sys.boot_completed"], timeout=4)
            if rc2 != 0:
                self._adb(["disconnect", dev], timeout=3)
                self._adb(["connect", dev], timeout=4)
                rc2, boot, _ = self._adb(["-s", dev, "shell", "getprop sys.boot_completed"], timeout=4)
            if rc2 == 0 and boot.strip() == "1":
                target_ip = ip
                self.device = dev
                break
        if not target_ip:
            return False

        self.device_ip = target_ip
        rc_arch, arch_out, _ = self._adb(["-s", self.device, "shell", "uname -m"], timeout=4)
        if rc_arch == 0:
            self.is_64bit = any(k in arch_out.lower() for k in ("64", "aarch64"))

        rc, out, _ = self._adb(["-s", self.device, "shell", "cat /proc/bus/input/devices"], timeout=5)
        if rc == 0:
            curr_name = ""
            kbd_candidates = []
            for line in out.splitlines():
                if line.startswith("N: Name="):
                    curr_name = line.lower()
                elif line.startswith("H: Handlers="):
                    m = re.search(r"event\d+", line)
                    if m:
                        node = f"/dev/input/{m.group(0)}"
                        if "kcmouse" in curr_name or "mouse" in curr_name:
                            self.mouse_node = node
                        elif "amzkeyboard" in curr_name:
                            kbd_candidates.insert(0, (0, node))
                        elif "amazon fire tv remote" in curr_name or "fire tv remote" in curr_name:
                            kbd_candidates.append((1, node))
                        elif "keyboard" in curr_name or "remote" in curr_name:
                            kbd_candidates.append((2, node))
            if kbd_candidates:
                kbd_candidates.sort(key=lambda item: item[0])
                best_prio, self.kbd_node = kbd_candidates[0]
                self.kbd_is_alphabetic = best_prio in (0, 2)
            else:
                self.kbd_is_alphabetic = False
        return True

    def _ensure_remote_listeners(self):
        # Kill previous nc -L servers in a separate call so pkill never matches its own launch line
        self._adb(
            [
                "-s",
                self.device,
                "shell",
                f"pkill -f '[{str(MOUSE_PORT)[0]}]{str(MOUSE_PORT)[1:]}' ; "
                f"pkill -f '[{str(KBD_PORT)[0]}]{str(KBD_PORT)[1:]}'",
            ],
            timeout=5,
        )
        cmd = (
            f"nohup toybox nc -s 0.0.0.0 -p {MOUSE_PORT} -L /system/bin/sh -c 'cat >{self.mouse_node}' </dev/null >/dev/null 2>&1 & "
            f"nohup toybox nc -s 0.0.0.0 -p {KBD_PORT} -L /system/bin/sh -c 'cat >{self.kbd_node}' </dev/null >/dev/null 2>&1 &"
        )
        self._adb(["-s", self.device, "shell", cmd], timeout=5)
        time.sleep(0.45)

    def _open_tcp(self, host: str, port: int):
        s = socket.create_connection((host, port), timeout=2.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        s.settimeout(1.5)
        return s

    def _close_sockets(self):
        for s in (self.mouse_sock, self.kbd_sock):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        self.mouse_sock = None
        self.kbd_sock = None

    def _close_adb_shell(self):
        if self._adb_shell_proc is not None:
            try:
                self._adb_shell_proc.terminate()
            except OSError:
                pass
            self._adb_shell_proc = None

    def _adb_shell_cmd(self, cmd: str) -> bool:
        if not self.device:
            return False
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for _ in range(2):
            try:
                if self._adb_shell_proc is None or self._adb_shell_proc.poll() is not None:
                    self._adb_shell_proc = subprocess.Popen(
                        [ADB_PATH, "-s", self.device, "shell"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        creationflags=flags,
                    )
                self._adb_shell_proc.stdin.write(cmd + "\n")
                self._adb_shell_proc.stdin.flush()
                return True
            except OSError:
                self._close_adb_shell()
        return False

    def connect(self):
        self._close_sockets()
        self.status_cb("Scanning network for Fire TV...")

        # Fast-path: connect directly if toybox nc listeners are already active (even if adbd is offline)
        for ip in self._find_ips_with_port(MOUSE_PORT):
            if self._probe_port(ip, KBD_PORT, timeout=0.45):
                try:
                    self.mouse_sock = self._open_tcp(ip, MOUSE_PORT)
                    self.kbd_sock = self._open_tcp(ip, KBD_PORT)
                    syn = pack_event(EV_SYN, SYN_REPORT, 0, self.is_64bit)
                    self.mouse_sock.sendall(syn)
                    self.kbd_sock.sendall(syn)
                    time.sleep(0.25)
                    if self._socket_closed(self.mouse_sock) or self._socket_closed(self.kbd_sock):
                        raise OSError("Remote listener exited immediately")
                    self.device_ip = ip
                    self.device = f"{ip}:{ADB_PORT}"
                    self.last_io_ts = time.monotonic()
                    bits = "64-bit" if self.is_64bit else "32-bit"
                    self.status_cb(f"Connected (Direct TCP, {bits}): {ip}:{MOUSE_PORT}/{KBD_PORT}")
                    return True
                except OSError:
                    self._close_sockets()

        if not shutil.which(ADB_PATH) and not Path(ADB_PATH).exists():
            self.status_cb("ADB not found — set ADB_PATH in .env or add adb to PATH")
            return False

        if not self._discover_device_and_nodes():
            self.status_cb("Disconnected (Enable ADB Debugging on TV or enter TV IP)")
            return False

        self._ensure_remote_listeners()
        transport_label = "LAN TCP"
        try:
            self.mouse_sock = self._open_tcp(self.device_ip, MOUSE_PORT)
            self.kbd_sock = self._open_tcp(self.device_ip, KBD_PORT)
        except OSError:
            self._close_sockets()
            self._adb(["-s", self.device, "forward", f"tcp:{MOUSE_PORT}", f"tcp:{MOUSE_PORT}"])
            self._adb(["-s", self.device, "forward", f"tcp:{KBD_PORT}", f"tcp:{KBD_PORT}"])
            try:
                self.mouse_sock = self._open_tcp("127.0.0.1", MOUSE_PORT)
                self.kbd_sock = self._open_tcp("127.0.0.1", KBD_PORT)
                transport_label = "ADB TCP"
            except OSError as exc:
                self._close_sockets()
                self.status_cb(f"Connect failed: {exc}")
                return False

        self.last_io_ts = time.monotonic()
        bits = "64-bit" if self.is_64bit else "32-bit"
        self.status_cb(f"Connected ({transport_label}, {bits}): {self.device_ip} ({self.mouse_node}, {self.kbd_node})")
        return True

    def _socket_closed(self, sock) -> bool:
        if sock is None:
            return True
        try:
            r, _, _ = select.select([sock], [], [], 0.0)
            if r:
                data = sock.recv(1, socket.MSG_PEEK)
                if not data:
                    return True
        except OSError:
            return True
        return False

    def _ensure_connected(self):
        if self._socket_closed(self.mouse_sock) or self._socket_closed(self.kbd_sock):
            return self.connect()
        return True

    def _send_payload(self, target: str, payload: bytes) -> bool:
        sock = self.mouse_sock if target == "mouse" else self.kbd_sock
        try:
            sock.sendall(payload)
            self.last_io_ts = time.monotonic()
            return True
        except OSError:
            return False

    def _run_worker(self):
        self.connect()
        pending = None
        while not self.stop_event.is_set():
            if pending is not None:
                target, payload_fn = pending
                pending = None
            else:
                try:
                    target, payload_fn = self.q.get(timeout=1.0)
                except queue.Empty:
                    if time.monotonic() - self.last_io_ts >= 3.0:
                        if not self._ensure_connected():
                            time.sleep(2.0)
                            continue
                        hb = pack_event(EV_SYN, SYN_REPORT, 0, self.is_64bit)
                        if not (self._send_payload("mouse", hb) and self._send_payload("kbd", hb)):
                            self.status_cb("Connection lost — reconnecting...")
                            self.connect()
                    continue

            if target == "RECONNECT":
                self.preferred_ip = payload_fn.strip()
                self._close_adb_shell()
                self.connect()
                continue

            if not self._ensure_connected():
                continue

            if target == "kbd_tap":
                keycode, shift, ch = payload_fn
                if not self.kbd_is_alphabetic and keycode not in REMOTE_TCP_KEYS:
                    if keycode in ADB_KEYEVENT_MAP:
                        self._adb_shell_cmd(f"input keyevent {ADB_KEYEVENT_MAP[keycode]}")
                    elif ch:
                        buf = [ch]
                        time.sleep(0.045)
                        while len(buf) < 40:
                            try:
                                t2, p2 = self.q.get_nowait()
                            except queue.Empty:
                                break
                            if (
                                t2 == "kbd_tap"
                                and p2[0] not in REMOTE_TCP_KEYS
                                and p2[0] not in ADB_KEYEVENT_MAP
                                and p2[2]
                            ):
                                buf.append(p2[2])
                            else:
                                pending = (t2, p2)
                                break
                        self._adb_shell_cmd(f"input text {shlex.quote(''.join(buf))}")
                    continue
                eff_code = KEY_DPAD_CENTER if (keycode == KEY_SELECT and not self.kbd_is_alphabetic) else keycode
                payload = self._build_key_tap(eff_code, shift)(self.is_64bit)
                target = "kbd"
            elif target == "adb_text":
                self._adb_shell_cmd(f"input text {shlex.quote(payload_fn)}")
                continue
            else:
                payload = payload_fn(self.is_64bit)

            if not self._send_payload(target, payload):
                self.status_cb("Connection lost — reconnecting...")
                if self.connect():
                    if target == "kbd" and isinstance(payload_fn, tuple):
                        keycode, shift, _ = payload_fn
                        eff_code = KEY_DPAD_CENTER if (keycode == KEY_SELECT and not self.kbd_is_alphabetic) else keycode
                        payload = self._build_key_tap(eff_code, shift)(self.is_64bit)
                    else:
                        payload = payload_fn(self.is_64bit)
                    self._send_payload(target, payload)

    def send_mouse_move(self, dx: int, dy: int):
        events = []
        if dx:
            events.append((EV_REL, REL_X, dx))
        if dy:
            events.append((EV_REL, REL_Y, dy))
        if events:
            self.q.put(("mouse", lambda is64: syn_packet(events, is64)))

    def send_mouse_button(self, btn: int, down: bool):
        val = 1 if down else 0
        self.q.put(("mouse", lambda is64: syn_packet([(EV_KEY, btn, val)], is64)))

    def send_mouse_wheel(self, steps: int):
        if steps:
            self.q.put(("mouse", lambda is64: syn_packet([(EV_REL, REL_WHEEL, steps)], is64)))

    def _build_key_tap(self, keycode: int, shift: bool = False):
        def build(is64: bool) -> bytes:
            if shift:
                return (
                    syn_packet([(EV_KEY, KEY_LEFTSHIFT, 1)], is64)
                    + syn_packet([(EV_KEY, keycode, 1)], is64)
                    + syn_packet([(EV_KEY, keycode, 0)], is64)
                    + syn_packet([(EV_KEY, KEY_LEFTSHIFT, 0)], is64)
                )
            return syn_packet([(EV_KEY, keycode, 1)], is64) + syn_packet([(EV_KEY, keycode, 0)], is64)
        return build

    def send_key_tap(self, keycode: int, shift: bool = False, char: str = ""):
        self.q.put(("kbd_tap", (keycode, shift, char)))

    def type_string(self, text: str):
        if not self.kbd_is_alphabetic:
            for part in text.split("\n"):
                if part:
                    self.q.put(("adb_text", part))
                if "\n" in text:
                    self.send_key_tap(KEY_ENTER)
            return
        for ch in text:
            mapping = CHAR_MAP.get(ch)
            if mapping:
                self.send_key_tap(mapping[0], mapping[1], char=ch)
                time.sleep(0.012)

    def reconnect(self, ip: str = ""):
        self.q.put(("RECONNECT", ip))

    def close(self):
        self.stop_event.set()
        self._close_adb_shell()
        self._close_sockets()


class FireTVRemoteApp:
    """Tkinter desktop controller capturing laptop keyboard and trackpad."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Fire TV Laptop Keyboard & Trackpad")
        self.root.geometry("900x600")
        self.root.configure(bg="#12141a")
        self.root.minsize(760, 500)

        self.mode = tk.StringVar(value="pointer")
        self.sensitivity = tk.DoubleVar(value=1.8)
        self.ip_var = tk.StringVar(value=CONFIGURED_IP)
        self.status_var = tk.StringVar(value="Starting...")

        self.status_q = queue.SimpleQueue()
        self.bridge = FireTVStreamBridge(self.status_q.put, CONFIGURED_IP)

        self.last_xy = None
        self.moved_dist = 0.0
        self.dpad_acc_x = 0.0
        self.dpad_acc_y = 0.0
        self.last_dpad_ts = 0.0

        self._build_ui()
        self._bind_events()
        self.root.after(100, self._poll_status)
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(400, lambda: self.root.attributes("-topmost", False))

    def _poll_status(self):
        while not self.status_q.empty():
            try:
                self.status_var.set(self.status_q.get_nowait())
            except queue.Empty:
                break
        self.root.after(100, self._poll_status)

    def _build_ui(self):
        top = tk.Frame(self.root, bg="#1b1f29", padx=12, pady=8)
        top.pack(fill="x")

        tk.Label(
            top, text="Fire TV Remote", fg="#f3f4f6", bg="#1b1f29", font=("Segoe UI", 12, "bold")
        ).pack(side="left", padx=(0, 12))

        btns = [
            ("Home (F2)", lambda: self.bridge.send_key_tap(KEY_HOMEPAGE)),
            ("Back (Esc)", lambda: self.bridge.send_key_tap(KEY_BACK)),
            ("Select", lambda: self.bridge.send_key_tap(KEY_SELECT)),
            ("Play/Pause (F3)", lambda: self.bridge.send_key_tap(KEY_PLAYPAUSE)),
            ("Menu (F4)", lambda: self.bridge.send_key_tap(KEY_MENU)),
            ("Vol-", lambda: self.bridge.send_key_tap(KEY_VOLUMEDOWN)),
            ("Vol+", lambda: self.bridge.send_key_tap(KEY_VOLUMEUP)),
            ("Paste", self._paste_clipboard),
        ]
        for label, cmd in btns:
            tk.Button(
                top,
                text=label,
                command=cmd,
                bg="#2b3140",
                fg="#e5e7eb",
                activebackground="#3b4254",
                activeforeground="#ffffff",
                relief="flat",
                padx=8,
                pady=4,
                font=("Segoe UI", 9),
                takefocus=0,
            ).pack(side="left", padx=2)

        tk.Label(top, text="TV IP:", fg="#9ca3af", bg="#1b1f29", font=("Segoe UI", 9)).pack(side="left", padx=(10, 3))
        self.ip_entry = tk.Entry(
            top, textvariable=self.ip_var, width=14, bg="#0b0d12", fg="#e5e7eb", insertbackground="#e5e7eb", relief="flat"
        )
        self.ip_entry.pack(side="left", ipady=3)
        tk.Button(
            top,
            text="Connect (F5)",
            command=lambda: (self.pad.focus_set(), self.bridge.reconnect(self.ip_var.get())),
            bg="#374151",
            fg="#f3f4f6",
            activebackground="#4b5563",
            relief="flat",
            padx=8,
            pady=4,
            font=("Segoe UI", 9),
            takefocus=0,
        ).pack(side="left", padx=(4, 0))

        bar = tk.Frame(self.root, bg="#161922", padx=12, pady=6)
        bar.pack(fill="x")

        self.mode_btn = tk.Button(
            bar,
            text="Mode: Pointer Cursor (F1 to switch)",
            command=self._toggle_mode,
            bg="#2563eb",
            fg="#ffffff",
            activebackground="#1d4ed8",
            relief="flat",
            padx=10,
            pady=4,
            font=("Segoe UI", 9, "bold"),
            takefocus=0,
        )
        self.mode_btn.pack(side="left")

        tk.Label(bar, text="Speed:", fg="#cbd5e1", bg="#161922", font=("Segoe UI", 9)).pack(side="left", padx=(16, 4))
        ttk.Scale(
            bar, from_=0.6, to=4.0, variable=self.sensitivity, orient="horizontal", length=140, takefocus=0
        ).pack(side="left")

        tk.Label(
            bar,
            textvariable=self.status_var,
            fg="#93c5fd",
            bg="#161922",
            font=("Segoe UI", 9),
        ).pack(side="right")

        self.pad = tk.Canvas(
            self.root, bg="#0b0d12", highlightthickness=2, highlightbackground="#2d3446", cursor="tcross"
        )
        self.pad.pack(fill="both", expand=True, padx=12, pady=(8, 12))
        self.pad.bind("<Configure>", self._draw_pad_hint)

    def _draw_pad_hint(self, _event=None):
        self.pad.delete("hint")
        w = self.pad.winfo_width()
        h = self.pad.winfo_height()
        if w < 100 or h < 100:
            return
        mode_name = "POINTER CURSOR MODE" if self.mode.get() == "pointer" else "D-PAD SWIPE MODE"
        sub = (
            "Move finger on trackpad to move cursor | Left-click = Click | Right-click = Back | Two-finger scroll = Wheel"
            if self.mode.get() == "pointer"
            else "Swipe Up/Down/Left/Right = D-Pad | Left-click = Select | Right-click = Back"
        )
        self.pad.create_text(w // 2, h // 2 - 22, text=mode_name, fill="#60a5fa", font=("Segoe UI", 16, "bold"), tags="hint")
        self.pad.create_text(w // 2, h // 2 + 12, text=sub, fill="#9ca3af", font=("Segoe UI", 10), tags="hint")
        self.pad.create_text(
            w // 2,
            h // 2 + 40,
            text="Click here and type anywhere (Arrows, Enter, Backspace, Esc=Back, F1=Mode, F2=Home, Ctrl+V=Paste)",
            fill="#6b7280",
            font=("Segoe UI", 9),
            tags="hint",
        )

    def _toggle_mode(self):
        if self.mode.get() == "pointer":
            self.mode.set("dpad")
            self.mode_btn.configure(text="Mode: D-Pad Swipes (F1 to switch)", bg="#059669", activebackground="#047857")
        else:
            self.mode.set("pointer")
            self.mode_btn.configure(text="Mode: Pointer Cursor (F1 to switch)", bg="#2563eb", activebackground="#1d4ed8")
        self._draw_pad_hint()

    def _paste_clipboard(self):
        try:
            clip = self.root.clipboard_get()
        except tk.TclError:
            return
        if clip:
            threading.Thread(target=self.bridge.type_string, args=(clip,), daemon=True).start()

    def _bind_events(self):
        self.root.bind("<KeyPress>", self._on_key_press)
        self.pad.bind("<Enter>", self._on_pad_enter)
        self.pad.bind("<Leave>", self._on_pad_leave)
        self.pad.bind("<Motion>", self._on_pad_motion)
        self.pad.bind("<ButtonPress-1>", self._on_left_down)
        self.pad.bind("<ButtonRelease-1>", self._on_left_up)
        self.pad.bind("<ButtonPress-3>", self._on_right_click)
        self.pad.bind("<ButtonPress-2>", lambda _e: self.bridge.send_key_tap(KEY_HOMEPAGE))
        self.pad.bind("<MouseWheel>", self._on_wheel)
        self.pad.bind("<Button-4>", lambda _e: self._on_linux_wheel(1))
        self.pad.bind("<Button-5>", lambda _e: self._on_linux_wheel(-1))
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_pad_enter(self, event):
        self.last_xy = (event.x, event.y)

    def _on_pad_leave(self, _event):
        self.last_xy = None
        self.dpad_acc_x = 0.0
        self.dpad_acc_y = 0.0

    def _on_pad_motion(self, event):
        if self.last_xy is None:
            self.last_xy = (event.x, event.y)
            return
        raw_dx = event.x - self.last_xy[0]
        raw_dy = event.y - self.last_xy[1]
        self.last_xy = (event.x, event.y)
        self.moved_dist += abs(raw_dx) + abs(raw_dy)

        if self.mode.get() == "pointer":
            scale = self.sensitivity.get()
            dx = int(round(raw_dx * scale))
            dy = int(round(raw_dy * scale))
            if dx or dy:
                self.bridge.send_mouse_move(dx, dy)
        else:
            self.dpad_acc_x += raw_dx
            self.dpad_acc_y += raw_dy
            thresh = max(18.0, 48.0 / self.sensitivity.get())
            now = time.time()
            if now - self.last_dpad_ts >= 0.11 and (abs(self.dpad_acc_x) >= thresh or abs(self.dpad_acc_y) >= thresh):
                if abs(self.dpad_acc_x) > abs(self.dpad_acc_y):
                    self.bridge.send_key_tap(KEY_RIGHT if self.dpad_acc_x > 0 else KEY_LEFT)
                else:
                    self.bridge.send_key_tap(KEY_DOWN if self.dpad_acc_y > 0 else KEY_UP)
                self.dpad_acc_x = 0.0
                self.dpad_acc_y = 0.0
                self.last_dpad_ts = now

    def _on_left_down(self, _event):
        self.pad.focus_set()
        self.moved_dist = 0.0
        if self.mode.get() == "pointer":
            self.bridge.send_mouse_button(BTN_LEFT, True)

    def _on_left_up(self, _event):
        if self.mode.get() == "pointer":
            self.bridge.send_mouse_button(BTN_LEFT, False)
        elif self.moved_dist < 10.0:
            self.bridge.send_key_tap(KEY_SELECT)

    def _on_right_click(self, _event):
        self.bridge.send_key_tap(KEY_BACK)

    def _on_linux_wheel(self, delta: int):
        if self.mode.get() == "pointer":
            self.bridge.send_mouse_wheel(delta)
        else:
            self.bridge.send_key_tap(KEY_UP if delta > 0 else KEY_DOWN)

    def _on_wheel(self, event):
        delta = 1 if event.delta > 0 else -1
        self._on_linux_wheel(delta)

    def _on_key_press(self, event):
        if self.root.focus_get() is self.ip_entry:
            if event.keysym in ("Return", "KP_Enter"):
                self.pad.focus_set()
                self.bridge.reconnect(self.ip_var.get())
                return "break"
            return None

        ks = event.keysym
        if ks == "F1":
            self._toggle_mode()
            return "break"
        if ks == "F2":
            self.bridge.send_key_tap(KEY_HOMEPAGE)
            return "break"
        if ks == "F3":
            self.bridge.send_key_tap(KEY_PLAYPAUSE)
            return "break"
        if ks == "F4":
            self.bridge.send_key_tap(KEY_MENU)
            return "break"
        if ks == "F5":
            self.bridge.reconnect(self.ip_var.get())
            return "break"
        if (event.state & 0x4) and ks.lower() == "v":
            self._paste_clipboard()
            return "break"
        if ks == "Tab":
            self._toggle_mode()
            return "break"

        if (event.state & 0x1) and ks in ("Return", "KP_Enter"):
            self.bridge.send_key_tap(KEY_ENTER)
            return "break"
        if ks in KEYSYM_MAP:
            self.bridge.send_key_tap(KEYSYM_MAP[ks])
            return "break"

        if event.char and event.char in CHAR_MAP:
            code, shift = CHAR_MAP[event.char]
            self.bridge.send_key_tap(code, shift, char=event.char)
            return "break"

    def _on_close(self):
        self.bridge.close()
        self.root.destroy()


if __name__ == "__main__":
    arg_ip = sys.argv[1] if len(sys.argv) > 1 else CONFIGURED_IP
    root = tk.Tk()
    app = FireTVRemoteApp(root)
    if arg_ip and arg_ip != CONFIGURED_IP:
        app.ip_var.set(arg_ip)
        app.bridge.reconnect(arg_ip)
    root.mainloop()
