"""Rich terminal dashboard for otop — dark "Strata-style" look."""
from __future__ import annotations

import os
import sys
import time
from collections import deque

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .core import Keys

# Palette ------------------------------------------------------------
GREEN = "#3ddc97"       # primary mint green
AMBER = "#e8c468"
RED = "#e06c60"
CYAN = "#5fd7d0"
FG = "#d8dee4"          # main text
FG_DIM = "#7d8590"      # muted text
BORDER = "#3a4149"      # tile border

SPARK = "▁▂▃▄▅▆▇█"
VIEWS = ["Overview", "Serving", "Requests", "Engine", "Hardware", "Logs",
         "Connect"]


class Spark:
    def __init__(self, width: int = 40) -> None:
        self.width = width
        self.vals: deque = deque(maxlen=width)

    def push(self, value) -> None:
        try:
            self.vals.append(max(0.0, float(value or 0)))
        except (TypeError, ValueError):
            self.vals.append(0.0)

    def render(self, color: str = GREEN) -> Text:
        if not self.vals:
            return Text("─" * self.width, style=FG_DIM)
        vals = list(self.vals)
        top = max(vals) or 1.0
        out = Text()
        for v in vals:
            idx = min(len(SPARK) - 1, int(v / top * (len(SPARK) - 1)))
            out.append(SPARK[idx], style=color)
        # pad to full width so tiles line up
        pad = self.width - len(vals)
        if pad > 0:
            out.append(" " * pad)
        return out


def meter(value, total, width: int = 34, color: str = GREEN) -> Text:
    if not total:
        return Text("─" * width, style=FG_DIM)
    filled = max(0, min(width, int(value / total * width)))
    out = Text()
    out.append("█" * filled, style=color)
    out.append("░" * (width - filled), style=BORDER)
    return out


def _tile(title: str, value: Text, sub: Text, spark: Text = None) -> Table:
    """One metric card: label, big value, sub-line, sparkline."""
    body = Text()
    body.append_text(value).append("\n")
    body.append_text(sub).append("\n")
    if spark is not None:
        body.append_text(spark)
    panel = Panel(
        body,
        title=f" {title} ",
        title_align="left",
        border_style=BORDER,
        box=box.ROUNDED,
        padding=(0, 1),
    )
    outer = Table(box=None, show_header=False, padding=(0, 1), expand=True)
    outer.add_column(ratio=1)
    outer.add_row(panel)
    return outer


class Dashboard:
    def __init__(self, mon, hw, tap, cache, refresh: int = 4) -> None:
        self.mon, self.hw, self.tap, self.cache = mon, hw, tap, cache
        self.console = Console(force_terminal=True)
        self.refresh = refresh
        self.view = 0
        self.frozen = False
        self.sp = {k: Spark() for k in
                   ("speed", "gpu", "vram", "power", "cpu", "disk")}

    # ---------------------------------------------------------------- header

    def header(self, busy: bool) -> Table:
        tabs = Text()
        for i, name in enumerate(VIEWS):
            active = i == self.view
            tabs.append(f"[{i + 1}]",
                        style=f"bold {GREEN if active else FG_DIM}")
            tabs.append(f" {name}",
                        style=f"bold {FG if active else FG}")
            tabs.append("   ")

        status = Text()
        if busy:
            status.append("● Generating a reply", style=f"bold {GREEN}")
        else:
            status.append("○ idle", style=FG_DIM)
        status.append("     ")
        if self.frozen:
            status.append("[FROZEN]", style=f"bold {AMBER}")
        else:
            status.append("[LIVE]", style=f"bold {GREEN}")

        host = self.mon.public_host
        shown_host = "0.0.0.0" if host == "0.0.0.0" else host
        port = self.mon.public_port
        base = f"http://{shown_host}:{port}"

        head = Text()
        head.append("Otop Monitor", style=f"bold {FG}")
        head.append("  ·  ", style=FG_DIM)
        head.append("Ollama Usage Monitor", style=FG_DIM)

        links = Text()
        links.append("Ollama Access Link: ", style=FG_DIM)
        links.append(base, style=f"{GREEN} link {base}")
        links.append("   ", style=FG_DIM)
        links.append("Dashboard Link: ", style=FG_DIM)
        links.append(f"{base}/otop", style=f"bold {CYAN} link {base}/otop")

        # Same engine line as the web dashboard: version + loaded models.
        version, models = self.cache.read()
        engine = Text()
        if models:
            engine.append(f"ollama {version or '?'} · loaded: ",
                          style=FG_DIM)
            engine.append(
                ", ".join(str(m.get("name") or m.get("model") or "?")
                          for m in models),
                style=f"bold {CYAN}")
        else:
            engine.append(f"ollama {version or 'unreachable'} · "
                          "no models loaded", style=FG_DIM)

        out = Table(box=None, show_header=False, padding=(0, 0))
        out.add_row(head)
        out.add_row(links)
        out.add_row(tabs)
        out.add_row(status)
        out.add_row(engine)
        return out

    # --------------------------------------------------------------- views

    def overview(self, snap) -> Table:
        active, totals, recent = snap
        hw = self.hw.read()
        nv = hw["nv"]
        speed = self.mon.rate(active)
        width = self.console.width or 80
        per_row = 4 if width >= 100 else 2
        spark_w = max(12, (width // per_row) - 8)

        temp = nv.get("temp")
        temp_color = RED if (temp or 0) > 80 else (
            AMBER if (temp or 0) > 65 else GREEN)

        tiles = [
            ("Speed",
             Text(f"{speed:.1f} tok/s" if speed else "—",
                  style=f"bold {FG}"),
             Text("now", style=FG_DIM),
             self.sp["speed"].render(GREEN)),
            ("GPU load",
             Text(f"{nv.get('gpu') or 0:.0f} %", style=f"bold {FG}"),
             Text((nv.get("name") or "no NVIDIA GPU")[:24], style=FG_DIM),
             self.sp["gpu"].render(GREEN)),
            ("VRAM",
             Text(
                 f"{nv['mem_used'] / 1024:.1f} / "
                 f"{nv['mem_total'] / 1024:.0f} GB"
                 if nv.get("mem_total") else "n/a",
                 style=f"bold {FG}"),
             Text("nvidia-smi", style=FG_DIM),
             self.sp["vram"].render(GREEN)),
            ("GPU temp",
             Text(f"{temp:.0f} °C" if temp is not None else "n/a",
                  style=f"bold {temp_color}"),
             meter(temp or 0, 100, min(26, spark_w), temp_color),
             None),
            ("Power",
             Text(f"{nv['power']:.0f} W" if nv.get("power") else "n/a",
                  style=f"bold {FG}"),
             Text(f"of {nv['power_limit']:.0f} W limit"
                  if nv.get("power_limit") else "", style=FG_DIM),
             self.sp["power"].render(AMBER)),
            ("PCIe",
             Text(f"Gen{nv.get('pcie_gen') or '?'}"
                  f" x{nv.get('pcie_width') or '?'}",
                  style=f"bold {FG}"),
             Text("MB/s needs DCGM", style=FG_DIM),
             None),
            ("CPU",
             Text(f"{hw['cpu_pct']:.0f} %", style=f"bold {FG}"),
             Text(hw["cpu_label"], style=FG_DIM),
             self.sp["cpu"].render(GREEN)),
            ("Disk read",
             Text(f"{hw['disk_read']:.1f} MB/s", style=f"bold {FG}"),
             Text(f"write {hw['disk_write']:.1f} MB/s", style=FG_DIM),
             self.sp["disk"].render(GREEN)),
        ]
        # adapt sparkline width to terminal
        for key, w in (("speed", spark_w), ("gpu", spark_w),
                       ("vram", spark_w), ("power", spark_w),
                       ("cpu", spark_w), ("disk", spark_w)):
            self.sp[key].width = w

        out = Table(box=None, show_header=False, padding=(0, 0))
        for i in range(0, len(tiles), per_row):
            row = Table(box=None, expand=True, padding=(0, 0))
            for _ in range(per_row):
                row.add_column(ratio=1)
            cells = [_tile(*t) for t in tiles[i:i + per_row]]
            row.add_row(*cells)
            out.add_row(row)

        # Bottom: memory panel + recent requests
        left = Table(box=None, show_header=False, padding=(0, 1),
                     expand=True)
        left.add_column(ratio=1)

        ram = Text()
        ram.append("System RAM  ", style=FG_DIM)
        ram.append(f"{hw['ram_used'] / 2**30:.1f} / "
                   f"{hw['ram_total'] / 2**30:.0f} GB", style=f"bold {FG}")
        left.add_row(Panel(
            Group(
                ram,
                meter(hw["ram_used"], hw["ram_total"],
                      min(40, width - 4), GREEN),
                Text(),
                Text("ollama RSS  ", style=FG_DIM)
                + Text(f"{hw['ollama_rss'] / 2**30:.2f} GiB",
                       style=f"bold {FG}"),
            ),
            border_style=BORDER, box=box.ROUNDED, padding=(0, 1)))

        hist = Panel(
            self._history_table(recent, width),
            title=" Recent requests ", title_align="left",
            border_style=BORDER, box=box.ROUNDED, padding=(0, 1))

        if width >= 90:
            grid = Table(box=None, expand=True, padding=(0, 0))
            grid.add_column(ratio=2)
            grid.add_column(ratio=3)
            grid.add_row(left, hist)
            out.add_row(grid)
        else:
            out.add_row(left)
            out.add_row(hist)
        return out

    def _history_table(self, recent, width: int = 80) -> Table:
        cols = ["TIME", "STATUS", "PROMPT", "REUSED", "OUTPUT", "TOK/S",
                "DURATION"]
        if width < 70:
            cols = ["TIME", "STATUS", "PROMPT", "OUTPUT", "TOK/S"]
        elif width < 85:
            cols = ["TIME", "STATUS", "PROMPT", "REUSED", "OUTPUT", "TOK/S"]

        t = Table(box=None, show_header=True, padding=(0, 1))
        for c in cols:
            t.add_column(c, justify="right" if c not in ("TIME", "STATUS")
                         else "left")
        rows = list(recent)[-6:][::-1]
        for r in rows:
            status = str(r["status"])
            sstyle = f"bold {GREEN}" if status == "200" else f"bold {RED}"
            full = [r["time"], Text(status, style=sstyle),
                    f"{r['prompt']:,}", f"{r['reused'] or 0:,}",
                    f"{r['completion']:,}", f"{r['rate']:.1f}",
                    f"{r['duration']:.1f} s"]
            values = dict(zip(
                ["TIME", "STATUS", "PROMPT", "REUSED", "OUTPUT", "TOK/S",
                 "DURATION"], full))
            t.add_row(*[values[c] for c in cols])
        if not rows:
            t.add_row(*["—" if c != "STATUS" else "waiting" for c in cols])
        return t

    def serving(self, snap) -> Table:
        active = snap[0]
        t = Table(box=None, show_header=True, padding=(0, 2))
        for i, col in enumerate(("ID", "PATH", "MODEL", "ELAPSED", "CHARS",
                                 "EST TOK", "TOK/S")):
            t.add_column(col, style=FG_DIM if i == 0 else FG)
        now = time.time()
        for rid, rec in sorted(active.items(),
                               key=lambda x: x[1]["started"]):
            elapsed = max(0.1, now - rec["started"])
            est = rec.get("est", 0)
            t.add_row(rid[:8], rec["path"], (rec.get("model") or "")[:22],
                      f"{elapsed:.1f} s", f"{rec.get('chars', 0):,}",
                      f"{est:,}", f"{est / elapsed:.1f}" if est else "—")
        if not active:
            t.add_row("—", "no requests in flight", "", "", "", "", "")
        return Panel(t, title=" Serving ", title_align="left",
                     border_style=BORDER, box=box.ROUNDED, padding=(0, 1))

    def requests(self, snap) -> Table:
        _, totals, recent = snap
        t = Table(box=None, show_header=True, padding=(0, 2))
        for col in ("TIME", "PATH", "STATUS", "PROMPT", "REUSED", "OUTPUT",
                    "TOK/S", "DURATION"):
            t.add_column(col)
        for r in list(recent)[-30:][::-1]:
            status = str(r["status"])
            sstyle = f"bold {GREEN}" if status == "200" else f"bold {RED}"
            t.add_row(r["time"], r["path"], Text(status, style=sstyle),
                      f"{r['prompt']:,}", f"{r['reused'] or 0:,}",
                      f"{r['completion']:,}", f"{r['rate']:.1f}",
                      f"{r['duration']:.1f} s")
        if not recent:
            t.add_row("—", "no requests yet", "", "", "", "", "", "")
        rate = (totals["total_tokens"] / totals["duration"]
                if totals["duration"] else 0.0)
        return Panel(
            t, title=" Requests ", title_align="left",
            border_style=BORDER, box=box.ROUNDED, padding=(0, 1),
            subtitle=(Text(f"session: {totals['requests']} req · "
                           f"{totals['total_tokens']:,} tokens · "
                           f"~{rate:.1f} tok/s", style=FG_DIM)))

    def engine(self) -> Table:
        version, models = self.cache.read()
        body = Table(box=None, show_header=True, padding=(0, 2))
        for col in ("MODEL", "NAME", "SIZE", "VRAM", "EXPIRES"):
            body.add_column(col)
        for m in models:
            body.add_row(
                (m.get("name") or "")[:32], str(m.get("model") or ""),
                f"{(m.get('size') or 0) / 2**30:.1f} GiB",
                f"{(m.get('vram') or 0) / 2**30:.1f} GiB",
                str(m.get("expires_at") or "")[:19])
        if not models:
            body.add_row("—", "no models loaded", "", "", "")
        head = Text()
        head.append(f"ollama version: {version or 'unreachable'}\n\n",
                    style=f"bold {FG}")
        return Panel(Group(head, body), title=" Engine ",
                     title_align="left", border_style=BORDER,
                     box=box.ROUNDED, padding=(0, 1))

    def hardware(self) -> Table:
        hw = self.hw.read()
        nv = hw["nv"]
        rows = [
            ("GPU", nv.get("name", "n/a")),
            ("GPU util", f"{nv.get('gpu')} %" if nv.get("gpu") is not None
             else "n/a"),
            ("VRAM", f"{nv.get('mem_used')} / {nv.get('mem_total')} MiB"
             if nv.get("mem_total") else "n/a"),
            ("Temp", f"{nv.get('temp')} °C" if nv.get("temp") is not None
             else "n/a"),
            ("Power", f"{nv.get('power')} / {nv.get('power_limit')} W"
             if nv.get("power") else "n/a"),
            ("PCIe", f"Gen{nv.get('pcie_gen')} x{nv.get('pcie_width')}"),
            ("CPU", f"{hw['cpu_pct']:.0f} % · {hw['cpu_label']}"),
            ("RAM", f"{hw['ram_used'] / 2**30:.1f} / "
                    f"{hw['ram_total'] / 2**30:.0f} GB"),
            ("Disk r/w", f"{hw['disk_read']:.1f} / "
                         f"{hw['disk_write']:.1f} MB/s"),
            ("ollama RSS", f"{hw['ollama_rss'] / 2**30:.2f} GiB"),
        ]
        t = Table(box=None, show_header=False, padding=(0, 2))
        for key, val in rows:
            line = Text()
            line.append(f"{key:<12}", style=FG_DIM)
            line.append(str(val), style=f"bold {FG}")
            t.add_row(line)
        return Panel(t, title=" Hardware ", title_align="left",
                     border_style=BORDER, box=box.ROUNDED, padding=(0, 1))

    def logs(self) -> Table:
        body = Text("\n".join(self.tap.tail(24)), style=FG_DIM)
        return Panel(body, title=" Logs (ollama stdout) ",
                     title_align="left", border_style=BORDER,
                     box=box.ROUNDED, padding=(0, 1))

    def stub(self, name: str) -> Table:
        return Panel(
            Text(f"{name}\n\nNot implemented yet.\n"
                 "Connect would need peer-connection tracking.",
                 style=FG_DIM),
            title=f" {name} ", title_align="left",
            border_style=BORDER, box=box.ROUNDED)

    # ---------------------------------------------------------------- render

    def render(self):
        snap = self.mon.snapshot()
        body = {
            0: lambda: self.overview(snap),
            1: lambda: self.serving(snap),
            2: lambda: self.requests(snap),
            3: self.engine,
            4: self.hardware,
            5: self.logs,
        }.get(self.view, lambda: self.stub(VIEWS[self.view]))()

        foot = Text()
        foot.append("1-7 views", style=FG)
        foot.append("   /   ", style=FG_DIM)
        foot.append("Space freeze", style=FG)
        foot.append("   /   ", style=FG_DIM)
        foot.append("r refresh", style=FG)
        foot.append("   /   ", style=FG_DIM)
        foot.append("? help", style=FG)
        foot.append("   /   ", style=FG_DIM)
        foot.append("q quit", style=FG)
        return Group(self.header(bool(snap[0])), body, foot)

    def push_sparks(self) -> None:
        active = self.mon.snapshot()[0]
        hw = self.hw.read()
        nv = hw["nv"]
        self.sp["speed"].push(self.mon.rate(active))
        self.sp["gpu"].push(nv.get("gpu"))
        self.sp["vram"].push(nv.get("mem_used"))
        self.sp["power"].push(nv.get("power"))
        self.sp["cpu"].push(hw["cpu_pct"])
        self.sp["disk"].push(hw["disk_read"])

    def refresh_dimensions(self) -> None:
        """Re-measure the terminal so the layout adapts to resizes."""
        self.console.width = None
        self.console._width = None
        self.console._size = None

    def run(self) -> None:
        # Some terminals (e.g. macOS Terminal.app) keep the shell's old
        # scrollback offset when entering the alternate screen, which hides
        # the top of the dashboard. Scroll to the bottom first so the whole
        # screen is visible.
        if sys.stdout.isatty():
            sys.stdout.write("\n")
            sys.stdout.flush()
        keys = Keys()
        keys.start()
        # macOS Terminal.app ignores the alternate-screen top-home and keeps
        # a stale scroll offset, cutting off the dashboard's top rows. Send
        # the DECSTBM reset (scroll region = whole screen) after entering the
        # alternate buffer to force the view back to the top.
        try:
            fd = sys.stdout.fileno()
            if os.isatty(fd):
                os.write(fd, b"\033[?1049h\033[r")
        except Exception:
            pass
        try:
            with Live(self.render(), console=self.console,
                      refresh_per_second=self.refresh, screen=True) as live:
                while True:
                    k = keys.poll()
                    if k:
                        if k.isdigit() and 1 <= int(k) <= len(VIEWS):
                            self.view = int(k) - 1
                        elif k == " ":
                            self.frozen = not self.frozen
                        elif k == "?":
                            self.view = 6
                        elif k in ("q", "Q"):
                            break
                        elif k in ("\x03", "\x1a"):  # Ctrl-C / Ctrl-Z
                            break
                    if not self.frozen:
                        self.refresh_dimensions()
                        self.push_sparks()
                        live.update(self.render())
                    time.sleep(0.25)
        finally:
            keys.stop()