"""Web dashboard: a single self-contained HTML page served at /otop."""
from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Otop Monitor · Ollama Usage Monitor</title>
<style>
  :root {
    --bg: #16191d;
    --panel: #1e2328;
    --border: #333a41;
    --green: #3ddc97;
    --amber: #e8c468;
    --red: #e06c60;
    --fg: #d8dee4;
    --fg-dim: #7d8590;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg);
    color: var(--fg);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    padding: 16px;
  }
  header { display: flex; align-items: baseline; gap: 16px; margin-bottom: 6px; }
  header h1 { font-size: 18px; }
  .tagline { font-size: 13px; color: var(--fg-dim); }
  .links { font-size: 12px; color: var(--fg-dim); margin-bottom: 14px; }
  .links a { color: var(--green); text-decoration: none; margin-right: 16px; }
  .links a:hover { text-decoration: underline; }
  #status { font-size: 13px; }
  #status.busy { color: var(--green); font-weight: bold; }
  #status.idle { color: var(--fg-dim); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-bottom: 12px; }
  .tile { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
  .tile .label { font-size: 11px; color: var(--fg-dim); text-transform: uppercase; letter-spacing: .05em; }
  .tile .value { font-size: 22px; font-weight: bold; margin: 4px 0 2px; }
  .tile .sub { font-size: 11px; color: var(--fg-dim); }
  .value.warn { color: var(--amber); }
  .value.hot { color: var(--red); }
  .panel { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; }
  .panel h2 { font-size: 12px; color: var(--fg-dim); text-transform: uppercase; letter-spacing: .05em; margin-bottom: 8px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { text-align: left; color: var(--fg-dim); font-weight: normal; padding: 4px 8px; border-bottom: 1px solid var(--border); }
  td { padding: 4px 8px; }
  td.num, th.num { text-align: right; }
  tr:hover td { background: rgba(255,255,255,.03); }
  .ok { color: var(--green); }
  .err { color: var(--red); }
  .meter { height: 6px; background: var(--border); border-radius: 3px; overflow: hidden; margin-top: 6px; }
  .meter > div { height: 100%; background: var(--green); }
  pre { font-size: 11px; color: var(--fg-dim); max-height: 200px; overflow-y: auto; white-space: pre-wrap; }
  footer { font-size: 11px; color: var(--fg-dim); margin-top: 8px; }
</style>
</head>
<body>
<header>
  <h1>Otop Monitor</h1>
  <span class="tagline">Ollama Usage Monitor</span>
  <span id="status" class="idle">&#9675; idle</span>
</header>
<div class="links">
  Ollama Access Link: <a id="url"></a>
  Dashboard Link: <a id="dash"></a>
</div>

<div class="grid" id="tiles"></div>

<div class="panel">
  <h2>Session</h2>
  <div class="grid" id="session" style="margin-bottom:0"></div>
</div>

<div class="panel">
  <h2>In flight</h2>
  <table>
    <thead><tr>
      <th>ID</th><th>PATH</th><th>MODEL</th><th class="num">ELAPSED</th>
      <th class="num">CHARS</th><th class="num">EST TOK</th><th class="num">TOK/S</th>
    </tr></thead>
    <tbody id="active"><tr><td colspan="7">none</td></tr></tbody>
  </table>
</div>

<div class="panel">
  <h2>Recent requests</h2>
  <table>
    <thead><tr>
      <th>TIME</th><th>STATUS</th><th class="num">PROMPT</th>
      <th class="num">REUSED</th><th class="num">OUTPUT</th>
      <th class="num">TOK/S</th><th class="num">DURATION</th>
    </tr></thead>
    <tbody id="recent"></tbody>
  </table>
</div>

<div class="panel">
  <h2>Engine</h2>
  <div id="engine" style="font-size:13px;color:var(--fg-dim)">loading…</div>
</div>

<div class="panel">
  <h2>Logs (ollama stdout)</h2>
  <pre id="logs">—</pre>
</div>

<footer>otop · refreshes every second · served from the otop proxy</footer>

<script>
const $ = (id) => document.getElementById(id);

function tile(label, value, sub, cls) {
  return `<div class="tile">
    <div class="label">${label}</div>
    <div class="value ${cls || ''}">${value}</div>
    <div class="sub">${sub || ''}</div>
  </div>`;
}

function fmt(n) { return (n ?? 0).toLocaleString(); }

function statusCell(s) {
  s = String(s);
  return `<span class="${s === '200' ? 'ok' : 'err'}">${s}</span>`;
}

async function refresh() {
  let d;
  try {
    d = await fetch('/otop/stats').then(r => r.json());
  } catch (e) { return; }

  const hw = d.hw || {};
  const nv = hw.nv || {};
  $('url').textContent = $('url').href = location.origin;
  $('dash').textContent = $('dash').href = location.origin + '/otop';
  const st = $('status');
  if (d.busy) { st.textContent = '\u25CF Generating a reply'; st.className = 'busy'; }
  else { st.textContent = '\u25CB idle'; st.className = 'idle'; }

  const gibs = (x) => x ? (x / 2**30).toFixed(1) : null;

  $('tiles').innerHTML =
    tile('Speed', d.speed ? d.speed.toFixed(1) + ' tok/s' : '—', 'now') +
    tile('CPU', (hw.cpu_pct ?? 0).toFixed(0) + ' %', hw.cpu_label) +
    tile('RAM', hw.ram_total ? gibs(hw.ram_used) + ' / ' + gibs(hw.ram_total) + ' GiB' : 'n/a',
         'system memory') +
    tile('Disk', (hw.disk_read ?? 0).toFixed(1) + ' MB/s',
         'write ' + (hw.disk_write ?? 0).toFixed(1) + ' MB/s') +
    tile('GPU', nv.name || 'n/a',
         nv.gpu != null ? nv.gpu.toFixed(0) + ' % util' : 'no NVIDIA GPU') +
    tile('VRAM', nv.mem_total ? (nv.mem_used/1024).toFixed(1) + ' / ' + (nv.mem_total/1024).toFixed(0) + ' GB' : 'n/a',
         'nvidia-smi') +
    tile('Temp', nv.temp != null ? nv.temp.toFixed(0) + ' \u00B0C' : 'n/a', '',
         nv.temp > 80 ? 'hot' : nv.temp > 65 ? 'warn' : '') +
    tile('Power', nv.power ? nv.power.toFixed(0) + ' W' : 'n/a',
         nv.power_limit ? 'of ' + nv.power_limit.toFixed(0) + ' W limit' : '') +
    tile('ollama RSS', (hw.ollama_rss ? gibs(hw.ollama_rss) + ' GiB' : '—'), 'host memory');

  $('session').innerHTML =
    tile('Requests', fmt(d.totals.requests), 'session total') +
    tile('Prompt tokens', fmt(d.totals.prompt), 'evaluated') +
    tile('Output tokens', fmt(d.totals.completion), 'generated') +
    tile('All tokens', fmt(d.totals.total_tokens),
         d.totals.duration ? '~' + (d.totals.total_tokens / d.totals.duration).toFixed(1) + ' tok/s avg' : '');

  $('active').innerHTML = d.active.length ? d.active.map(r =>
    `<tr><td>${r.id}</td><td>${r.path}</td><td>${r.model}</td>
     <td class="num">${r.elapsed.toFixed(1)} s</td>
     <td class="num">${fmt(r.chars)}</td>
     <td class="num">${fmt(r.est)}</td>
     <td class="num">${r.est && r.elapsed > 0 ? (r.est / r.elapsed).toFixed(1) : '—'}</td>
    </tr>`).join('')
    : '<tr><td colspan="7">no requests in flight</td></tr>';

  $('recent').innerHTML = d.recent.length ? d.recent.map(r =>
    `<tr><td>${r.time}</td><td>${statusCell(r.status)}</td>
     <td class="num">${fmt(r.prompt)}</td>
     <td class="num">${fmt(r.reused || 0)}</td>
     <td class="num">${fmt(r.completion)}</td>
     <td class="num">${r.rate.toFixed(1)}</td>
     <td class="num">${r.duration.toFixed(1)} s</td>
    </tr>`).join('')
    : '<tr><td colspan="7">no requests yet</td></tr>';

  $('engine').textContent = d.models && d.models.length
    ? 'ollama ' + (d.version || '?') + ' \u00B7 loaded: ' +
      d.models.map(m => m.name || m.model).join(', ')
    : 'ollama ' + (d.version || 'unreachable') + ' \u00B7 no models loaded';

  $('logs').textContent = (d.logs || []).join('\n') || '—';
}

refresh();
setInterval(refresh, 1000);
</script>
</body>
</html>
"""