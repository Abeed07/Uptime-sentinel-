"""
Uptime Sentinel - dashboard.py
Optional Flask web dashboard.
Enabled by setting dashboard.enabled = true in config.json.

Routes:
  GET /          → HTML status page
  GET /api/status  → JSON current status for all services
  GET /api/logs    → JSON recent check logs
  GET /api/stats/<name> → uptime % + response time trend for one service
"""

import logging
from datetime import datetime, timezone

logger = logging.getLogger("sentinel.dashboard")


def create_app(db, monitor):
    """
    Application factory.
    Accepts the shared Database and ServiceMonitor instances so the dashboard
    can serve live data without its own polling loop.
    """
    try:
        from flask import Flask, jsonify, render_template_string
    except ImportError:
        raise ImportError("Flask is required for the dashboard. Install it: pip install flask")

    app = Flask(__name__)

    # ── API endpoints ──────────────────────────────────────────────────────

    @app.route("/api/status")
    def api_status():
        """JSON: current status snapshot for all services."""
        states = monitor.get_all_states()
        payload = []
        for s in states:
            result = s.last_check_result
            trend = monitor.get_response_time_trend(s.name)
            payload.append({
                "name": s.name,
                "type": s.service_type.value,
                "target": s.target,
                "status": s.current_status.value,
                "consecutive_failures": s.consecutive_failures,
                "response_time_ms": result.response_time_ms if result else None,
                "last_checked": result.checked_at.isoformat() if result else None,
                "trend": trend,
            })
        return jsonify({"services": payload, "generated_at": datetime.now(timezone.utc).isoformat()})

    @app.route("/api/logs")
    def api_logs():
        """JSON: last 200 check log rows across all services."""
        logs = db.get_recent_logs(limit=200)
        return jsonify({"logs": logs})

    @app.route("/api/logs/<service_name>")
    def api_service_logs(service_name: str):
        """JSON: last 100 check log rows for a specific service."""
        logs = db.get_recent_logs(service_name=service_name, limit=100)
        return jsonify({"service": service_name, "logs": logs})

    @app.route("/api/stats/<service_name>")
    def api_stats(service_name: str):
        """JSON: uptime statistics and response time series for one service."""
        stats_1h = db.get_uptime_stats(service_name, hours=1)
        stats_24h = db.get_uptime_stats(service_name, hours=24)
        stats_7d = db.get_uptime_stats(service_name, hours=168)
        series = db.get_response_time_series(service_name, hours=6)
        incidents = db.get_incident_history(service_name, limit=10)
        return jsonify({
            "service": service_name,
            "uptime_1h": stats_1h,
            "uptime_24h": stats_24h,
            "uptime_7d": stats_7d,
            "response_time_series": series,
            "recent_incidents": incidents,
        })

    # ── HTML dashboard ─────────────────────────────────────────────────────

    DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>Uptime Sentinel</title>
  <style>
    :root {
      --bg: #0d1117; --surface: #161b22; --border: #30363d;
      --green: #3fb950; --red: #f85149; --yellow: #d29922;
      --blue: #58a6ff; --text: #c9d1d9; --muted: #8b949e;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { background: var(--bg); color: var(--text); font-family: 'Segoe UI', system-ui, sans-serif; padding: 24px; }
    h1 { color: var(--blue); margin-bottom: 8px; font-size: 1.6rem; }
    .subtitle { color: var(--muted); font-size: 0.85rem; margin-bottom: 28px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 16px; }
    .card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 20px; }
    .card-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; }
    .service-name { font-weight: 700; font-size: 1.05rem; }
    .badge { padding: 3px 10px; border-radius: 20px; font-size: 0.78rem; font-weight: 700; }
    .badge-up { background: rgba(63,185,80,.15); color: var(--green); border: 1px solid var(--green); }
    .badge-down { background: rgba(248,81,73,.15); color: var(--red); border: 1px solid var(--red); }
    .badge-unknown { background: rgba(139,148,158,.15); color: var(--muted); border: 1px solid var(--muted); }
    .meta { font-size: 0.8rem; color: var(--muted); margin-bottom: 4px; }
    .meta span { color: var(--text); }
    .rt-bar-wrap { background: #21262d; border-radius: 4px; height: 6px; margin-top: 10px; overflow: hidden; }
    .rt-bar { height: 100%; border-radius: 4px; transition: width .5s; }
    #last-updated { color: var(--muted); font-size: 0.8rem; margin-top: 20px; text-align: right; }
  </style>
</head>
<body>
  <h1>🛡️ Uptime Sentinel</h1>
  <p class="subtitle">Auto-refreshes every 15 seconds</p>
  <div id="grid" class="grid"></div>
  <p id="last-updated"></p>

<script>
async function fetchStatus() {
  try {
    const r = await fetch('/api/status');
    const data = await r.json();
    renderCards(data.services);
    document.getElementById('last-updated').textContent =
      'Last updated: ' + new Date(data.generated_at).toLocaleTimeString();
  } catch(e) {
    console.error(e);
  }
}

function renderCards(services) {
  const grid = document.getElementById('grid');
  grid.innerHTML = '';
  services.forEach(s => {
    const statusClass = s.status === 'UP' ? 'up' : s.status === 'DOWN' ? 'down' : 'unknown';
    const rt = s.response_time_ms != null ? s.response_time_ms.toFixed(1) + ' ms' : '—';
    const avgRt = s.trend && s.trend.avg_ms ? s.trend.avg_ms.toFixed(1) + ' ms' : '—';
    const maxRt = s.trend && s.trend.max_ms ? s.trend.max_ms : 2000;
    const barPct = s.response_time_ms ? Math.min((s.response_time_ms / maxRt) * 100, 100) : 0;
    const barColor = s.response_time_ms < 500 ? '#3fb950' : s.response_time_ms < 1500 ? '#d29922' : '#f85149';
    const lastChecked = s.last_checked ? new Date(s.last_checked).toLocaleTimeString() : '—';

    grid.innerHTML += `
      <div class="card">
        <div class="card-header">
          <span class="service-name">${s.name}</span>
          <span class="badge badge-${statusClass}">${s.status}</span>
        </div>
        <p class="meta">🌐 <span>${s.target}</span></p>
        <p class="meta">📡 Type: <span>${s.type.toUpperCase()}</span></p>
        <p class="meta">⏱️ Last RT: <span>${rt}</span></p>
        <p class="meta">📊 Avg RT (window): <span>${avgRt}</span></p>
        <p class="meta">❌ Consecutive failures: <span>${s.consecutive_failures}</span></p>
        <p class="meta">🕐 Last check: <span>${lastChecked}</span></p>
        <div class="rt-bar-wrap">
          <div class="rt-bar" style="width:${barPct}%;background:${barColor}"></div>
        </div>
      </div>`;
  });
}

fetchStatus();
setInterval(fetchStatus, 15000);
</script>
</body>
</html>
"""

    @app.route("/")
    def index():
        return render_template_string(DASHBOARD_HTML)

    return app
