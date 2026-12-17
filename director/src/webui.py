"""Mini-WebUI: Now-Playing-Seite mit Live-Title-Tag (M0.4.7).

Die Seite haengt an der Director-API (:8010, Route "/") und setzt den
Browser-Tab-Titel live auf den aktuellen Song. Zwei Quellen, bewusst
getrennt:

  /live          echtes ICY-Metadata vom Icecast (status-json.xsl).
                 Das ist die Wahrheit: Der Plan kann driften, das
                 Playout nie - was im Titel-Tag steht, laeuft wirklich.
  /now-playing   Plan-Basis (Show, next Tracks) aus now_playing.json.

Alles same-origin (kein CORS), keine Abhaengigkeiten jenseits FastAPI;
der Icecast-Fetch nutzt stdlib urllib mit hartem Timeout und wirft nie.
"""

import html
import json
import os
import urllib.request

MOUNT_HINT = os.environ.get("MOUNT_NAME", "radiomatically")
_ICECAST_URL = "http://{}:{}/status-json.xsl".format(
    os.environ.get("ICECAST_HOST", "icecast"),
    os.environ.get("ICECAST_PORT", "8000"))


def extract_source(stats: dict, mount_hint: str = MOUNT_HINT):
    """Aktuellen Mount aus icecast status-json.xsl herausfiltern.

    "source" ist je nach Anzahl der Mounts ein dict ODER eine Liste.
    Treffer = listenurl enthaelt mount_hint; sonst der erste Mount.
    """
    sources = (stats or {}).get("icestats", {}).get("source") or []
    if isinstance(sources, dict):
        sources = [sources]
    hint = (mount_hint or "").lower()
    for src in sources:
        if hint and hint in str(src.get("listenurl", "")).lower():
            return src
    return sources[0] if sources else None


def icecast_now_playing(timeout: float = 2.0) -> dict:
    """ICY-Title des laufenden Mounts (Best-Effort, wirft nie).

    Icecast liefert den Titel HTML-escapt (status-json.xsl macht aus
    jedem Nicht-ASCII-Zeichen eine numerische Referenz: auf dem Sender
    stand "&#39640;...&" statt "高中正義"). Deshalb html.unescape()
    hier: Truth-Matching und Tab-Titel brauchen die echten Zeichen.
    """
    try:
        with urllib.request.urlopen(_ICECAST_URL, timeout=timeout) as resp:
            stats = json.loads(resp.read().decode("utf-8", "replace"))
        src = extract_source(stats)
        if not src:
            return {"title": None, "listeners": 0,
                    "error": "kein Mount verbunden"}
        title = html.unescape(src.get("title") or "")
        return {"title": title or None,
                "listeners": src.get("listeners", 0), "error": None}
    except Exception as exc:  # noqa: BLE001 - Best-Effort-Endpoint
        return {"title": None, "listeners": 0, "error": str(exc)}


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Radiomatically</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:flex; flex-direction:column;
         align-items:center; justify-content:center; gap:1.1rem; padding:2rem 0;
         font-family:system-ui,-apple-system,"Segoe UI",sans-serif;
         background:#0b0d10; color:#e8eaed; }
  .live { display:flex; align-items:center; gap:.55rem; font-size:.78rem;
          letter-spacing:.22em; text-transform:uppercase; color:#9aa0a6; }
  .dot { width:.55rem; height:.55rem; border-radius:50%; background:#f44336;
         animation:pulse 2s infinite; }
  @keyframes pulse { 50% { opacity:.3; } }
  h1 { margin:0; font-size:clamp(1.5rem,6vw,3.2rem); font-weight:800;
       text-align:center; max-width:90vw; overflow-wrap:anywhere; }
  .sub { margin:0; color:#9aa0a6; font-size:1.05rem; text-align:center;
         max-width:90vw; overflow-wrap:anywhere; }
  .next { max-width:min(92vw,34rem); width:100%; color:#9aa0a6;
          font-size:.92rem; line-height:1.75; overflow-wrap:anywhere; }
  .next b { color:#e8eaed; font-weight:600; }
</style>
</head>
<body>
  <div class="live"><span class="dot"></span><span id="show">Radiomatically</span></div>
  <h1 id="title">&#8942;</h1>
  <p class="sub" id="artist">&nbsp;</p>
  <div class="next" id="next"></div>
<script>
  const $ = (id) => document.getElementById(id);
  function splitTitle(t) {
    // Icecast-Titles sind meist "Artist - Title"
    const i = t ? t.indexOf(" - ") : -1;
    return i > 0 ? [t.slice(0, i), t.slice(i + 3)] : [null, t];
  }
  async function poll() {
    let live = null, plan = null;
    try { live = await (await fetch("/live")).json(); } catch (e) {}
    try { plan = await (await fetch("/now-playing")).json(); } catch (e) {}
    let big = null, sub = null, tab = null;
    if (live && live.title) {           // Wahrheit: ICY vom Playout
      [sub, big] = splitTitle(live.title);
      tab = live.title;
    } else if (plan && plan.now) {      // Fallback: Plan-Position
      big = plan.now.title;
      sub = plan.now.artist;
      tab = plan.now.artist + " - " + plan.now.title;
    }
    document.title = tab ? "\\u266A " + tab : "Radiomatically";
    $("title").textContent = big || "Radiomatically";
    $("artist").textContent = sub || " ";
    const showName = (plan && plan.show && plan.show.show) ? plan.show.show
                                                           : "Radiomatically";
    $("show").textContent = showName + ((live && live.title) ? "  \\u00B7  live" : "");
    if (plan && Array.isArray(plan.next) && plan.next.length) {
      $("next").innerHTML = "Next up:<br>" + plan.next.map((s) =>
        "<b>" + (s.artist || "?") + "</b> \\u2014 " + (s.title || "?")
      ).join("<br>");
    }
  }
  poll();
  setInterval(poll, 10000);
</script>
</body>
</html>
"""
