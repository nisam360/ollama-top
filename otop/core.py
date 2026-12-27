"""Shared state: request monitor, log tap, hardware sampler, model cache, keys."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field


def lan_ip() -> str:
    """Best-guess local LAN address for this machine."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


@dataclass
class Monitor:
    """Thread-safe tally of requests passing through the proxy."""

    public_port: int = 11434
    public_host: str = "127.0.0.1"
    active: dict = field(default_factory=dict)
    totals: dict = field(default_factory=lambda: {
        "requests": 0, "prompt": 0, "completion": 0,
        "total_tokens": 0, "duration": 0.0,
    })
    recent: deque = field(default_factory=lambda: deque(maxlen=64))
    lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, rid: str, path: str, model: str) -> None:
        with self.lock:
            self.active[rid] = {
                "path": path, "model": model,
                "started": time.time(), "chars": 0, "est": 0,
            }

    def progress(self, rid: str, chars: int) -> None:
        with self.lock:
            rec = self.active.get(rid)
            if rec is None:
                return
            rec["chars"] = chars
            rec["est"] = max(1, chars // 4)

    def finish(self, rid: str, status, prompt, completion, duration,
               reused=None) -> None:
        with self.lock:
            rec = self.active.pop(rid, None) or {}
            self.totals["requests"] += 1
            self.totals["prompt"] += prompt or 0
            self.totals["completion"] += completion or 0
            self.totals["total_tokens"] += (prompt or 0) + (completion or 0)
            self.totals["duration"] += duration
            rate = (completion / duration) if (completion and duration) else 0.0
            self.recent.append({
                "time": time.strftime("%H:%M:%S"),
                "path": rec.get("path", ""),
                "status": status,
                "prompt": prompt or 0,
                "reused": reused,
                "completion": completion or 0,
                "rate": rate,
                "duration": duration,
            })

    def snapshot(self):
        with self.lock:
            return dict(self.active), dict(self.totals), list(self.recent)

    def rate(self, active: dict) -> float:
        now = time.time()
        best = 0.0
        for rec in active.values():
            elapsed = now - rec["started"]
            if elapsed > 0 and rec.get("est"):
                best = max(best, rec["est"] / elapsed)
        return best


class LogTap:
    """Parses ollama stdout for prefix-cache hits, which the HTTP API omits."""

    CACHE = re.compile(r'msg="cache hit"\s+total=(\d+)\s+matched=(\d+)')

    def __init__(self) -> None:
        self.hits: deque = deque(maxlen=32)
        self.lines: deque = deque(maxlen=400)
        self.lock = threading.Lock()

    def feed(self, line: str) -> None:
        if not line.strip():
            return
        with self.lock:
            self.lines.append(line.rstrip("\n"))
            m = self.CACHE.search(line)
            if m:
                self.hits.append((time.time(), int(m.group(1)), int(m.group(2))))

    def last_hit(self, within: float = 3.0):
        now = time.time()
        with self.lock:
            while self.hits and now - self.hits[0][0] > within:
                self.hits.popleft()
            return self.hits[-1][2] if self.hits else None

    def tail(self, count: int = 24):
        with self.lock:
            return list(self.lines)[-count:]


class ModelCache:
    """Polls ollama's /api/ps and /api/version so the Engine view has data."""

    def __init__(self, upstream: str, interval: float = 5.0) -> None:
        self.upstream = upstream.rstrip("/")
        self.interval = interval
        self.models: list = []
        self.version = None
        self.lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        while True:
            try:
                with urllib.request.urlopen(
                        f"{self.upstream}/api/version", timeout=2) as r:
                    self.version = json.load(r).get("version")
            except Exception:
                self.version = None
            try:
                with urllib.request.urlopen(
                        f"{self.upstream}/api/ps", timeout=2) as r:
                    self.models = json.load(r).get("models", [])
            except Exception:
                self.models = []
            time.sleep(self.interval)

    def read(self):
        with self.lock:
            return self.version, list(self.models)


NVIDIA_QUERY = (
    "name,utilization.gpu,memory.used,memory.total,temperature.gpu,"
    "power.draw,power.limit,pcie.link.gen.current,pcie.link.width.current"
)


def nvidia_fields() -> dict:
    """One nvidia-smi call. Returns {} when there is no NVIDIA GPU."""
    if not shutil.which("nvidia-smi"):
        return {}
    try:
        out = subprocess.run(
            ["nvidia-smi", f"--query-gpu={NVIDIA_QUERY}",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip()
    except Exception:
        return {}
    if not out:
        return {}
    parts = [p.strip() for p in out.split(",")]

    def num(i):
        try:
            return float(parts[i])
        except (IndexError, ValueError):
            return None

    return {
        "name": parts[0], "gpu": num(1), "mem_used": num(2),
        "mem_total": num(3), "temp": num(4), "power": num(5),
        "power_limit": num(6), "pcie_gen": num(7), "pcie_width": num(8),
    }


def wait_for_port(port: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.25)
    return False


@dataclass
class Hardware:
    proc_pid: int | None = None
    nv: dict = field(default_factory=dict)
    cpu_pct: float = 0.0
    cpu_label: str = ""
    ram_used: int = 0
    ram_total: int = 0
    disk_read: float = 0.0
    disk_write: float = 0.0
    ollama_rss: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    _last_io: tuple | None = field(default=None, repr=False)

    def start_pump(self, interval: float = 1.0) -> None:
        import psutil
        psutil.cpu_percent(interval=None)
        threading.Thread(target=self._pump, args=(interval,), daemon=True).start()

    def _pump(self, interval: float) -> None:
        while True:
            self.sample()
            time.sleep(interval)

    def sample(self) -> None:
        import psutil

        nv = nvidia_fields() or {}
        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()

        try:
            io = psutil.disk_io_counters()
            now = time.time()
            if self._last_io:
                dt = max(1e-6, now - self._last_io[0])
                self.disk_read = (io.read_bytes - self._last_io[1]) / dt / 1e6
                self.disk_write = (io.write_bytes - self._last_io[2]) / dt / 1e6
            self._last_io = (now, io.read_bytes, io.write_bytes)
        except Exception:
            pass

        rss = 0
        if self.proc_pid:
            try:
                p = psutil.Process(self.proc_pid)
                if p.is_running():
                    rss = p.memory_info().rss
            except Exception:
                rss = 0

        with self.lock:
            if nv:
                self.nv = nv
            self.cpu_pct = cpu
            self.cpu_label = self._cpu_label()
            self.ram_used, self.ram_total = vm.used, vm.total
            self.ollama_rss = rss

    @staticmethod
    def _cpu_label() -> str:
        import psutil
        try:
            vc = psutil.cpu_count(logical=False) or 0
            lc = psutil.cpu_count(logical=True) or 0
            return f"{vc} cores · {lc} threads"
        except Exception:
            return ""

    def read(self) -> dict:
        with self.lock:
            return {
                "nv": dict(self.nv), "cpu_pct": self.cpu_pct,
                "cpu_label": self.cpu_label, "ram_used": self.ram_used,
                "ram_total": self.ram_total, "disk_read": self.disk_read,
                "disk_write": self.disk_write, "ollama_rss": self.ollama_rss,
            }


class Keys:
    """Non-blocking key reader so the Rich loop stays on the main thread."""

    def __init__(self) -> None:
        self.q: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._fd = None
        self._old = None

    def start(self) -> None:
        if os.name == "nt":
            threading.Thread(target=self._nt_loop, daemon=True).start()
            return
        try:
            import termios
            import tty
            self._fd = sys.stdin.fileno()
            self._old = termios.tcgetattr(self._fd)
            tty.setraw(self._fd)
            # setraw also turns off output post-processing, so "\n" stops
            # returning the cursor to column 0 and every dashboard line
            # wraps onto a second row. Turn it back on; only input needs
            # to be raw.
            attrs = termios.tcgetattr(self._fd)
            attrs[1] |= termios.OPOST
            termios.tcsetattr(self._fd, termios.TCSADRAIN, attrs)
        except Exception:
            self._fd = None
            return
        threading.Thread(target=self._posix_loop, daemon=True).start()

    def _posix_loop(self) -> None:
        import select
        while not self._stop.is_set():
            try:
                if select.select([self._fd], [], [], 0.2)[0]:
                    ch = sys.stdin.read(1)
                    if ch:
                        self.q.put(ch)
            except Exception:
                return

    def _nt_loop(self) -> None:
        import msvcrt
        while not self._stop.is_set():
            try:
                if msvcrt.kbhit():
                    self.q.put(msvcrt.getch().decode(errors="ignore"))
            except Exception:
                return
            time.sleep(0.05)

    def poll(self):
        try:
            return self.q.get_nowait()
        except queue.Empty:
            return None

    def stop(self) -> None:
        self._stop.set()
        if self._fd is not None and self._old is not None:
            try:
                import termios
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)
            except Exception:
                pass