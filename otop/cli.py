"""otop command line entry point."""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time

import uvicorn

from .core import (Hardware, LogTap, ModelCache, Monitor, lan_ip,
                   wait_for_port)
from .dashboard import Dashboard
from .proxy import create_app


LOOPBACK = "127.0.0.1"


def bind_sockets(host: str, port: int) -> list:
    """Bind the proxy's listening sockets.

    When exposed on one specific LAN address, also listen on loopback so
    local clients (e.g. the ``ollama`` CLI) keep working on the default
    address. Loopback is best-effort: if something else already owns it,
    carry on with the requested host only.
    """
    hosts = [host]
    if host not in (LOOPBACK, "localhost", "0.0.0.0", "::", "::1"):
        hosts.append(LOOPBACK)
    socks = []
    for h in hosts:
        s = socket.socket(socket.AF_INET6 if ":" in h else socket.AF_INET)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((h, port))
        except OSError as exc:
            s.close()
            if h == host:
                for other in socks:
                    other.close()
                sys.exit(f"otop cannot listen on {h}:{port}: {exc}")
            continue
        socks.append(s)
    return socks


def spawn_ollama(port: int, tap: LogTap):
    env = dict(os.environ)
    env["OLLAMA_HOST"] = f"127.0.0.1:{port}"
    proc = subprocess.Popen(
        ["ollama", "serve"], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )

    def pump():
        try:
            for line in iter(proc.stdout.readline, ""):
                tap.feed(line)
        except Exception:
            pass

    threading.Thread(target=pump, daemon=True).start()

    if not wait_for_port(port, timeout=60):
        proc.terminate()
        sys.exit("ollama serve did not become ready within 60s")
    return proc


def headless(mon: Monitor, server) -> None:
    print(f"otop proxying http://127.0.0.1:{mon.public_port} "
          "(no TUI; Ctrl-C to stop)")
    try:
        while not server.started:
            time.sleep(0.05)
        while True:
            _, totals, _ = mon.snapshot()
            rate = (totals["total_tokens"] / totals["duration"]
                    if totals["duration"] else 0.0)
            sys.stdout.write(
                f"\rreq={totals['requests']} "
                f"prompt={totals['prompt']} "
                f"completion={totals['completion']} "
                f"total={totals['total_tokens']} "
                f"~{rate:.1f} tok/s   ")
            sys.stdout.flush()
            time.sleep(1.0)
    except KeyboardInterrupt:
        print()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(
        prog="otop", description="Ollama token monitor with live dashboard")
    ap.add_argument("command", nargs="?", choices=["serve", "attach"],
                    default="serve")
    ap.add_argument("--public-port", type=int, default=11434,
                    help="port clients connect to (default 11434)")
    ap.add_argument("--internal-port", type=int, default=11435,
                    help="port ollama listens on (default 11435)")
    ap.add_argument("--no-tui", action="store_true",
                    help="print running totals instead of the dashboard")
    ap.add_argument("--host", nargs="?", const=lan_ip(), default=None,
                    metavar="IP",
                    help="expose the proxy on this host (default: your "
                    "LAN IP, e.g. --host or --host 192.168.1.50)")
    ap.add_argument("--host-all", action="store_true",
                    help="expose the proxy on all interfaces (0.0.0.0)")
    args = ap.parse_args(argv)

    if args.host_all:
        public_host = "0.0.0.0"
    elif args.host:
        public_host = args.host
    else:
        public_host = "127.0.0.1"

    # Bind before spawning ollama so a port clash exits cleanly.
    socks = bind_sockets(public_host, args.public_port)

    upstream = f"http://127.0.0.1:{args.internal_port}"
    tap = LogTap()
    proc = None
    if args.command == "serve":
        proc = spawn_ollama(args.internal_port, tap)

    mon = Monitor(public_port=args.public_port, public_host=public_host)
    hw = Hardware(proc_pid=proc.pid if proc else None)
    hw.start_pump()
    cache = ModelCache(upstream)
    cache.start()

    app = create_app(mon, tap, upstream, hw=hw, cache=cache)
    server = uvicorn.Server(uvicorn.Config(
        app, host=public_host, port=args.public_port, log_level="warning"))
    threading.Thread(target=server.run, kwargs={"sockets": socks},
                     daemon=True).start()

    shown_host = (lan_ip() if public_host in ("0.0.0.0", "::")
                  else public_host)

    try:
        if args.no_tui:
            print(f"otop listening on http://{shown_host}:{args.public_port}")
            headless(mon, server)
        else:
            Dashboard(mon, hw, tap, cache).run()
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()