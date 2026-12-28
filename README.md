# otop

**A token monitor and live dashboard for [Ollama](https://ollama.com).**

`otop` sits between your AI clients and `ollama serve` as a lightweight
reverse proxy, so you can watch token throughput, in-flight requests,
prompt-cache hits, and hardware load in real time — in your terminal or
in the browser.

```
┌──────────┐     ┌───────────────────┐     ┌───────────────┐
│  clients │ ──▶ │  otop proxy :11434 │ ──▶ │ ollama :11435 │
└──────────┘     └────────┬──────────┘     └───────────────┘
                          │
              ┌───────────┴───────────┐
              │  Rich TUI  /  web UI  │
              └───────────────────────┘
```

## Screenshots

Terminal dashboard:

![otop terminal dashboard](Screenshot_terminal_output.png)

Web dashboard:

![otop web dashboard](Screenshot_Dashboard.png)

## Features

- **Live token throughput** — tok/s while a reply is generating, plus
  session totals for prompt / output / total tokens.
- **In-flight request view** — every active request with elapsed time,
  character count, and an estimated token count mid-stream.
- **Prefix-cache hit tracking** — the `REUSED` column counts how many
  prompt tokens were served from Ollama's prefix cache (parsed from
  `ollama serve` logs, since the HTTP API doesn't expose it).
- **Dual interfaces** — a Rich terminal dashboard *and* a browser
  dashboard served from the same process.
- **Hardware panel** — CPU, RAM, disk I/O, ollama RSS, and GPU metrics
  (utilization, VRAM, temp, power, PCIe link) when `nvidia-smi` is
  available.
- **Zero client reconfiguration** — in `serve` mode the proxy binds the
  default Ollama port, so existing clients just work.

## Install

With [pipx](https://pipx.pypa.io) (recommended — installs the `otop`
command globally in an isolated environment):

```bash
pipx install git+https://github.com/nisam360/ollama-top.git
```

Or from a clone, for development:

```bash
git clone https://github.com/nisam360/ollama-top.git
cd ollama-top
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Requires Python ≥ 3.10 and the [`ollama`](https://ollama.com/download)
binary on your `PATH`.

## Run

```bash
otop serve          # spawns ollama on :11435, proxy + dashboard on :11434
otop attach         # proxy an ollama that is already running
otop serve --no-tui # print running totals instead of the dashboard
```

### Options

| flag | default | description |
| --- | --- | --- |
| `--public-port` | `11434` | port clients connect to |
| `--internal-port` | `11435` | port ollama listens on (`serve` mode only) |
| `--no-tui` | off | print running totals instead of the dashboard |
| `--host [IP]` | your LAN IP | expose the proxy to the local network |
| `--host-all` | off | expose the proxy on all interfaces (`0.0.0.0`) |

Point clients at `http://127.0.0.1:11434`. In `serve` mode that is the
default Ollama port, so nothing needs reconfiguring.

### Exposing to the local network

By default otop binds to `127.0.0.1` (this machine only). To let other
laptops on your LAN reach it:

```bash
otop serve --host        # auto-detects your LAN IP, e.g. 192.168.1.50
otop serve --host 192.168.1.50   # or pick the interface explicitly
otop serve --host-all    # bind 0.0.0.0 — every interface
```

Clients on other machines then use `http://<your-mac-ip>:11434` (the
address otop prints on startup and in the dashboard header). The ollama
child process always stays on `127.0.0.1`; only the otop proxy is
exposed, so monitoring and access stay unified.

With `--host`, otop also keeps listening on `127.0.0.1`, so local tools
such as `ollama ls` work without setting `OLLAMA_HOST`.

> ⚠️ **There is no authentication.** Anyone who can reach the port can
> use your ollama and view the dashboard and logs. Only use `--host` /
> `--host-all` on trusted networks.

> **Already running ollama?** Don't run `otop serve` — it wants the
> default port for itself. Use `otop attach` instead to monitor an
> existing `ollama serve` without disturbing it.

## Web dashboard

While otop is running, open **`http://127.0.0.1:11434/otop`** in a
browser for the same data as a live web page (auto-refreshes every
second):

- token speed, CPU, RAM, disk, GPU/VRAM/power (when `nvidia-smi` exists)
- session totals, in-flight requests, recent request history
- loaded models and tail of ollama's stdout

A raw JSON feed is also available at
`http://127.0.0.1:11434/otop/stats` — handy for scripting or piping into
your own tools.

## Terminal keys

| key | action |
| --- | --- |
| `1`-`7` | switch view (Overview, Serving, Requests, Engine, Hardware, Logs, Connect) |
| `Space` | freeze / unfreeze the display |
| `q` | quit (stops otop and the spawned ollama) |
| `?` | help |

Note: `Ctrl+C` / `Ctrl+Z` also quit — but they don't suspend, because the
dashboard takes over the keyboard. Press `q` to exit, or run
`otop serve --no-tui` if you want normal Ctrl-C / Ctrl-Z behavior.

## How it works

- otop spawns `ollama serve` with `OLLAMA_HOST=127.0.0.1:11435` and runs
  a FastAPI reverse proxy on `127.0.0.1:11434`.
- All methods and paths are forwarded transparently. Streaming responses
  are **not buffered** — bytes are relayed as they arrive while otop
  scans them for token counts in the background.
- Token counts come from Ollama's own response fields
  (`prompt_eval_count` / `eval_count` on `/api/*`, or `usage` on
  `/v1/*`). For OpenAI-compatible requests otop automatically injects
  `"stream_options": {"include_usage": true}` so streaming responses
  include exact counts.
- Mid-generation estimates use `chars // 4`, which is clearly labelled
  as an estimate.
- On exit, otop terminates the child ollama process it spawned.

## Limitations

- The `REUSED` (prefix-cache) column is parsed from `ollama serve`
  stdout, because the HTTP API does not expose cache hits. It is always
  `0` in `attach` mode, where otop has no access to that log.
- GPU metrics require `nvidia-smi`. AMD and Intel GPUs are not
  collected — those tiles render `n/a` and everything else keeps
  working. On macOS there is no GPU telemetry yet.
- Token estimates for `/v1/*` completions rely on the OpenAI-style
  streaming format; unusual payloads may show `0` until the request
  finishes.
- There is **no authentication**. otop binds to `127.0.0.1` by default;
  only use `--host` / `--host-all` on networks you trust.

## Troubleshooting

| symptom | fix |
| --- | --- |
| `address already in use` on startup | something else owns port 11434 — stop it, or pass `--public-port` |
| dashboard won't quit / Ctrl-C does nothing | press `q`; raw-mode key capture disables shell signals |
| GPU tiles all say `n/a` | expected without an NVIDIA GPU + `nvidia-smi` |
| `REUSED` always `0` | only populated in `serve` mode (see Limitations) |
| `otop serve did not become ready within 60s` | check that the `ollama` binary is on your `PATH` |

## Project layout

```
ollama-top/
├── pyproject.toml
├── README.md
├── LICENSE
└── otop/
    ├── __init__.py
    ├── __main__.py
    ├── cli.py        # spawn ollama, wire samplers, run TUI or headless
    ├── core.py       # Monitor, LogTap, ModelCache, Hardware, Keys
    ├── dashboard.py  # Rich terminal views and sparklines
    ├── proxy.py      # FastAPI reverse proxy
    └── web.py        # browser dashboard (served at /otop)
```

The hardware collector and the proxy are independent — swapping
`nvidia_fields()` for `rocm-smi` or `intel_gpu_top` touches `core.py`
only.

## Roadmap

- [ ] macOS GPU telemetry (Metal / `powermetrics`)
- [ ] AMD (`rocm-smi`) and Intel GPU support
- [ ] Token-usage history persistence and charts
- [ ] Per-model breakdown and cost estimation
- [ ] `q` = detach dashboard while keeping the proxy alive

## Contributing

Contributions are welcome! Some ground rules:

1. Fork and branch from `main`.
2. Keep the proxy transparent — never buffer or modify responses unless
   the user opted in (the `stream_options` injection is the only
   exception).
3. Don't fabricate metrics Ollama doesn't expose; omit them or label
   them clearly as estimates.
4. Test with at least one streaming and one non-streaming request before
   opening a PR.

Report bugs and request features in
[GitHub issues](https://github.com/nisam360/ollama-top/issues).

## License

MIT — see [LICENSE](LICENSE) for details.