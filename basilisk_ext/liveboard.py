# -*- coding: utf-8 -*-
"""
liveboard — the God's-Eye dashboard: a live global map inside Basilisk.

WHAT THIS IS
============
A native GTK4 + WebKit window that renders one dark globe-like map (Leaflet,
bundled locally so it works offline) and overlays the keyless live feeds from
`basilisk_ext.live`: flights, military traffic, satellites, earthquakes,
fires, radio stations, public cameras, weather/cyclones and rocket launches.

It is a thin VIEW over `live.py`: every layer is fetched by calling the
module's build functions with an injected fetcher (the host hands in a
caller that goes through the host's web_read door), parsed into GeoJSON, and
pushed into the page with `evaluate_javascript`.  Click a marker and the
sidebar shows the record; type a place and it centres there (via osint.geocode
when available, or raw lat,lon).

WHY IT LIVES HERE
=================
Same contract as every other module in basilisk_ext:
  * imports NOTHING at module import from basilisk.py / basilisk_core.py /
    basilisk_persona.py.  gi/WebKit are imported lazily inside the window
    builder, so a headless import of this file never needs GTK.
  * The data layer (`live.py`) does the fetching; this file only renders.
  * Every failure is caught: a dead feed shows "load failed" on that layer and
    the map keeps working.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, List, Optional

__all__ = ["open_liveboard", "Layers", "build_map_html"]


# ── asset lookup (mirrors basilisk._asset_paths, without importing it) ──

def _here() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _asset_dirs() -> List[str]:
    root = os.path.dirname(_here())
    dirs = [
        os.path.expanduser("~/.local/share/basilisk/liveboard"),
        os.path.expanduser("~/.local/share/basilisk"),
        os.path.join(root, "assets", "app", "liveboard"),
        os.path.join(root, "assets", "app"),
        os.path.join(_here(), "liveboard"),
    ]
    try:
        import basilisk_assets                                  # type: ignore
        p = os.path.join(os.path.dirname(os.path.abspath(basilisk_assets.__file__)),
                         "liveboard")
        dirs.append(p)
    except Exception:
        pass
    return dirs


def _find(rel: str) -> Optional[str]:
    for d in _asset_dirs():
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
    return None


def build_map_html() -> str:
    """The dashboard page: Leaflet from local assets, a dark basemap, and the
    JS API the host pushes layers into (window.LB.*).  No network is required
    for the page itself; all data arrives via host calls to LB.setLayer()."""
    leaflet_js = _find("leaflet.js")
    leaflet_css = _find("leaflet.css")
    if not leaflet_js or not leaflet_css:
        # A map without Leaflet cannot render; ship a clear message instead
        # of a blank white window.
        return ("<!doctype html><meta charset='utf-8'><body style='background:#0f0f13;"
                "color:#ddd;font-family:sans-serif;padding:24px'>"
                "<h2>Live board assets missing</h2><p>leaflet.js / leaflet.css "
                "were not found under assets/app/liveboard/. Reinstall or copy "
                "them there.</p></body>")
    try:
        js = open(leaflet_js, encoding="utf-8").read()
        css = open(leaflet_css, encoding="utf-8").read()
    except Exception as e:
        return (f"<!doctype html><body style='background:#0f0f13;color:#ddd;"
                f"padding:24px'>Could not read Leaflet assets: {e}</body>")
    images_base = _find("images/marker-icon.png") or ""
    img_dir = os.path.dirname(images_base) if images_base else ""
    img_uri = ("file://" + img_dir) if img_dir else ""
    # The page: dark map on Esri World Imagery (fallback to OSM), custom
    # Leaflet panes and a small control bar drawn over the map.
    return _PAGE_TEMPLATE.replace("__LEAFLET_CSS__", css) \
                          .replace("__LEAFLET_JS__", js) \
                          .replace("__IMG_BASE__", img_uri)


_PAGE_TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Basilisk Live Board</title>
<style>__LEAFLET_CSS__
html,body{margin:0;height:100%;background:#0b0b0f;color:#e6e6e6;
  font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
#map{position:absolute;inset:0;background:#0b0b0f}
#bar{position:absolute;z-index:1000;top:10px;left:10px;right:10px;
  display:flex;gap:8px;align-items:center;flex-wrap:wrap}
#bar .chip{background:rgba(20,20,26,.86);border:1px solid #3a3a46;
  color:#d8d8e0;border-radius:999px;padding:6px 12px;font-size:13px;
  cursor:pointer;user-select:none;backdrop-filter:blur(6px)}
#bar .chip.on{background:#5b2a86;border-color:#8a5ad0;color:#fff}
#bar .chip .n{opacity:.7;margin-left:6px;font-variant-numeric:tabular-nums}
#search{flex:1;min-width:180px;max-width:340px;background:rgba(20,20,26,.9);
  border:1px solid #3a3a46;color:#eee;border-radius:999px;padding:7px 14px;
  font-size:13px;outline:none}
#status{position:absolute;z-index:1000;bottom:10px;left:10px;background:
  rgba(20,20,26,.86);border:1px solid #3a3a46;border-radius:10px;padding:6px 12px;
  font-size:12px;color:#a9a9b8;max-width:60%}
#panel{position:absolute;z-index:1001;right:10px;bottom:10px;width:300px;
  max-height:55%;overflow:auto;background:rgba(16,16,22,.94);border:1px solid
  #3a3a46;border-radius:12px;padding:12px 14px;display:none;font-size:13px}
#panel h3{margin:0 0 6px;font-size:14px;color:#c9a6ff}
#panel .kv{display:flex;justify-content:space-between;gap:10px;padding:2px 0;
  border-bottom:1px dashed #2a2a34}
#panel .kv span:first-child{color:#8d8da0}
#panel .close{float:right;cursor:pointer;color:#888}
#panel a{color:#9ecbff}
.leaflet-control-attribution{background:rgba(0,0,0,.5)!important;color:#999!important}
.leaflet-control-attribution a{color:#9ecbff!important}
.mk-plane{background:#6fd0ff;border:2px solid #0b0b0f;border-radius:50%}
.mk-mil{background:#ff6b6b;border:2px solid #0b0b0f;border-radius:50%}
.mk-sat{background:#ffd166;border:2px solid #0b0b0f;border-radius:50%}
.mk-quake{background:#ff8c42;border:2px solid #0b0b0f;border-radius:50%}
.mk-fire{background:#ff4d2e;border:2px solid #0b0b0f;border-radius:50%}
.mk-radio{background:#b388ff;border:2px solid #0b0b0f;border-radius:50%}
.mk-cam{background:#4dd0a8;border:2px solid #0b0b0f;border-radius:50%}
.mk-launch{background:#ff9de2;border:2px solid #0b0b0f;border-radius:50%}
.mk-cyc{background:#ffd23f;border:2px solid #0b0b0f;border-radius:50%}
</style></head>
<body>
<div id="map"></div>
<div id="bar">
  <input id="search" placeholder="Search place or lat,lon…" />
  <div class="chip" data-layer="flights">✈ Flights <span class="n"></span></div>
  <div class="chip" data-layer="military">🎖 Military <span class="n"></span></div>
  <div class="chip" data-layer="satellites">🛰 Satellites <span class="n"></span></div>
  <div class="chip" data-layer="quakes">🌐 Quakes <span class="n"></span></div>
  <div class="chip" data-layer="fires">🔥 Fires <span class="n"></span></div>
  <div class="chip" data-layer="radio">📻 Radio <span class="n"></span></div>
  <div class="chip" data-layer="cameras">📷 Cameras <span class="n"></span></div>
  <div class="chip" data-layer="weather">🌦 Weather <span class="n"></span></div>
  <div class="chip" data-layer="launches">🚀 Launches <span class="n"></span></div>
</div>
<div id="status">Ready. Click a layer to load it.</div>
<div id="panel"><span class="close" onclick="LB.hidePanel()">✕</span>
  <h3 id="ptitle"></h3><div id="pbody"></div></div>
<script>__LEAFLET_JS__</script>
<script>
L.Icon.Default.imagePath = "__IMG_BASE__/";
const map = L.map('map', {worldCopyJump: true, zoomControl: true,
                          attributionControl: true}).setView([20, 0], 2);
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
  maxZoom: 18, attribution: 'Imagery © Esri, Maxar, Earthstar Geographics'
}).addTo(map);
L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_only_labels/{z}/{x}/{y}{r}.png', {
  maxZoom: 18, subdomains: 'abcd', opacity: .7, pane: 'overlayPane'
}).addTo(map);

const groups = {};
const layerData = {};
function groupFor(name){
  if(!groups[name]){
    groups[name]=L.layerGroup().addTo(map);
  }
  return groups[name];
}
function iconFor(kind, extra){
  const size = extra || 10;
  const cls = ({'flights':'mk-plane','military':'mk-mil','satellites':'mk-sat',
    'quakes':'mk-quake','fires':'mk-fire','radio':'mk-radio','cameras':'mk-cam',
    'launches':'mk-launch','weather':'mk-cyc'})[kind] || 'mk-plane';
  return L.divIcon({className:'', html:
    "<div class='"+cls+"' style='width:"+size+"px;height:"+size+"px'></div>"});
}
function setCount(name, n){
  const el = document.querySelector('.chip[data-layer="'+name+'"] .n');
  if(el) el.textContent = n ? String(n) : '';
}
function popupHtml(kind, props){
  let h = '';
  for(const [k,v] of Object.entries(props)){
    if(v===null||v===undefined||v===''||typeof v==='object') continue;
    let val = String(v);
    if(/^https?:\\/\\//.test(val)) val = "<a href='"+val+"' target='_blank'>"+val+"</a>";
    h += "<div class='kv'><span>"+k+"</span><span>"+val+"</span></div>";
  }
  return "<h3>"+ (props.name||props.flight||props.title||kind) +"</h3>"+h;
}
window.LB = {
  setView(lat, lon, z){
    map.setView([lat, lon], z || map.getZoom());
  },
  clearLayer(name){
    if(groups[name]) groups[name].clearLayers();
    layerData[name] = [];
    setCount(name, 0);
  },
  setLayer(name, features){
    this.clearLayer(name);
    const g = groupFor(name);
    layerData[name] = features;
    for(const f of features){
      if(f.lat===null || f.lat===undefined || f.lon===null || f.lon===undefined) continue;
      const size = name==='quakes' ? Math.max(6, Math.min(22, 4 + (f.mag||0)*2.5)) : 10;
      const m = L.marker([f.lat, f.lon], {icon: iconFor(name, size)});
      const props = Object.assign({}, f); delete props.lat; delete props.lon;
      m.bindPopup(popupHtml(name, props));
      m.on('click', () => {
        document.getElementById('ptitle').textContent = f.name||f.flight||f.title||name;
        document.getElementById('pbody').innerHTML = popupHtml(name, props);
        document.getElementById('panel').style.display = 'block';
      });
      m.addTo(g);
    }
    setCount(name, features.length);
  },
  status(msg){ document.getElementById('status').textContent = msg; },
  hidePanel(){ document.getElementById('panel').style.display='none'; },
  setChip(name, on){
    const el = document.querySelector('.chip[data-layer="'+name+'"]');
    if(el){ if(on) el.classList.add('on'); else el.classList.remove('on'); }
  },
  centerOn(lat, lon, z){ map.setView([lat, lon], z||9); },
  bindSearch(onSearch){ document.getElementById('search').addEventListener('keydown',
    e => { if(e.key==='Enter'){ onSearch(e.target.value.trim()); } }); },
  bindChips(onClick){
    document.querySelectorAll('.chip[data-layer]').forEach(el => {
      el.addEventListener('click', () => onClick(el.dataset.layer));
    });
  }
};
LB.bindChips(name => {
  // Post a message up to the host: it fetches the layer and pushes it back.
  window.webkit.messageHandlers.lb.postMessage(JSON.stringify({type:'layer', name}));
});
LB.bindSearch(q => {
  window.webkit.messageHandlers.lb.postMessage(JSON.stringify({type:'search', q}));
});
</script>
</body></html>
"""


class Layers:
    """Which layer chips are currently ON, and the label→layer mapping."""

    NAMES = ("flights", "military", "satellites", "quakes", "fires",
             "radio", "cameras", "weather", "launches")

    def __init__(self):
        self.active: Dict[str, bool] = {n: False for n in self.NAMES}


def _make_fetcher(host_fetch: Optional[Callable] = None):
    """Return a fetch(url)->{status,text} for live.py.  If the host injected
    its own fetcher (through web_read), use THAT; otherwise a small, keyless
    urllib getter so the dashboard still works standalone inside the app."""
    if host_fetch is not None:
        return host_fetch

    def _fetch(url: str, timeout: int = 25) -> Dict[str, Any]:
        try:
            import urllib.request
            import urllib.error
            req = urllib.request.Request(
                url, headers={"User-Agent": "Basilisk-LiveBoard/1.0",
                              "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if len(raw) > 8 * 1024 * 1024:
                    raw = raw[:8 * 1024 * 1024]
                return {"status": getattr(r, "status", 200),
                        "text": raw.decode("utf-8", "replace")}
        except Exception as e:                          # noqa: BLE001
            return {"status": 0, "text": "", "error": f"{type(e).__name__}: {e}"}
    return _fetch


def open_liveboard(parent=None, host_fetch: Optional[Callable] = None):
    """Open the live dashboard window.  `host_fetch` (optional) lets the host
    route every live feed fetch through its own gated reader; omitted, the
    board uses a plain keyless getter.  Returns the window (or None if GTK or
    WebKit is unavailable)."""
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gtk, Adw, WebKit, GLib     # noqa: F401
    except Exception as e:
        try:
            import sys as _s
            print(f"liveboard: GTK/WebKit unavailable: {e}", file=_s.stderr)
        except Exception:
            pass
        return None
    return _LiveBoardWindow(parent, host_fetch)


def _LiveBoardWindow(parent=None, host_fetch=None):
    """Build and return the Adw.Window holding the map (kept as a factory so
    the gi imports at the top of open_liveboard are in scope)."""
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gtk, Adw, WebKit, GLib         # noqa: F401

    win = Adw.Window()
    win.set_title("Basilisk Live Board")
    win.set_default_size(1200, 800)
    win.set_size_request(720, 520)

    header = Adw.HeaderBar()
    title = Gtk.Label(label="LIVE BOARD")
    title.add_css_class("title")
    header.set_title_widget(title)
    # Adw.Window does not accept set_titlebar(); its own header/toolbar area
    # comes from the content, so put the HeaderBar in a ToolbarView instead.
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(header)

    wv = WebKit.WebView()
    try:
        settings = wv.get_settings()
        settings.set_enable_javascript(True)
        settings.set_enable_svg(True)
        settings.set_enable_developer_extras(False)
        settings.set_enable_page_cache(True)
        settings.set_enable_media_stream(False)
    except Exception:
        pass
    try:
        # allow the local file:// map to fetch Esri tiles + CDN labels.
        wv.get_settings().set_enable_webaudio(False)
    except Exception:
        pass

    ucm = wv.get_user_content_manager()
    ucm.register_script_message_handler("lb")

    fetcher = _make_fetcher(host_fetch)
    state: Dict[str, Any] = {"layers": Layers(), "win": win}

    def js(code: str):
        try:
            wv.evaluate_javascript(code, len(code), None, None, None, None, None)
        except Exception:
            pass

    def set_status(msg: str):
        safe = json.dumps(str(msg))
        js(f"LB.status({safe});")

    def load_layer(name: str):
        """Fetch one layer via live.py, push it into the page as features,
        and report the count.  Runs the (blocking) fetch on a worker thread so
        the UI stays responsive."""
        import threading
        from basilisk_ext import live as _live

        def worker():
            try:
                features: List[Dict[str, Any]] = []
                label = name
                if name == "flights":
                    c = _center_of(wv, js) or (20.0, 0.0)
                    r = _live.flights(c[0], c[1], radius_nm=180,
                                      fetch=fetcher, limit=300)
                    features = r.get("aircraft", []) if r.get("ok") else []
                    label = f"flights ({r.get('source', 'adsb.lol')})"
                elif name == "military":
                    r = _live.military_flights(fetch=fetcher, limit=400)
                    features = r.get("aircraft", []) if r.get("ok") else []
                elif name == "satellites":
                    r = _live.satellites("stations", fetch=fetcher, limit=200,
                                         with_position=True)
                    r2 = _live.satellites("visual", fetch=fetcher, limit=120,
                                          with_position=True)
                    for rr in (r, r2):
                        if rr.get("ok"):
                            features += rr.get("satellites", [])
                elif name == "quakes":
                    r = _live.earthquakes(min_mag=3.0, window="day",
                                          fetch=fetcher, limit=300)
                    features = r.get("quakes", []) if r.get("ok") else []
                elif name == "fires":
                    r = _live.fires(fetch=fetcher, limit=300)
                    features = r.get("fires", []) if r.get("ok") else []
                elif name == "radio":
                    r = _live.radio(limit=300, fetch=fetcher)
                    features = r.get("stations", []) if r.get("ok") else []
                elif name == "cameras":
                    # Load a couple of keyless catalogs for a spread of dots.
                    for reg in ("london_tfl", "singapore", "calgary", "bc"):
                        rr = _live.cameras(reg, fetch=fetcher, limit=150)
                        if rr.get("ok"):
                            features += rr.get("cameras", [])
                elif name == "weather":
                    # A weather layer: active cyclones (points) + queried
                    # forecast at the map centre if the host asked for a
                    # point; the cyclones are the globe-scale weather layer.
                    c = _center_of(wv, js) or (20.0, 0.0)
                    r = _live.weather(c[0], c[1], fetch=fetcher)
                    if r.get("ok"):
                        for cy in r.get("cyclones", []):
                            cy["name"] = cy.get("name") or "cyclone"
                            features.append(cy)
                        cur = r.get("current") or {}
                        features.append({
                            "name": "Weather here", "lat": c[0], "lon": c[1],
                            "summary": cur.get("summary"),
                            "temp_c": cur.get("temp_c"),
                            "wind_kmh": cur.get("wind_kmh"),
                            "humidity": cur.get("humidity"),
                        })
                elif name == "launches":
                    r = _live.launches(limit=50, upcoming=True, fetch=fetcher)
                    features = r.get("launches", []) if r.get("ok") else []
                payload = json.dumps(features, default=str)
                def apply():
                    js(f"LB.setLayer({json.dumps(name)}, {payload});")
                    js(f"LB.setChip({json.dumps(name)}, true);")
                    set_status(f"{label}: {len(features)} records")
                    state["layers"].active[name] = bool(features)
                    return False
                GLib.idle_add(apply)
            except Exception as e:                          # noqa: BLE001
                _emsg = f"{type(e).__name__}: {e}"

                def err(msg=_emsg, _name=name):
                    set_status(f"{_name}: load failed — {msg}")
                    js(f"LB.setChip({json.dumps(_name)}, false);")
                    return False
                GLib.idle_add(err)

        threading.Thread(target=worker, daemon=True).start()

    def on_message(_ucm, message):
        """The page talks to us: layer toggle / search / centre requests."""
        try:
            data = json.loads(message.get_js_value().to_string())
        except Exception:
            return
        kind = data.get("type")
        if kind == "layer":
            name = data.get("name")
            if name in Layers.NAMES:
                active = state["layers"].active.get(name, False)
                if active:
                    js(f"LB.clearLayer({json.dumps(name)});"
                       f"LB.setChip({json.dumps(name)}, false);")
                    state["layers"].active[name] = False
                    set_status(f"{name} hidden")
                else:
                    set_status(f"loading {name}…")
                    load_layer(name)
        elif kind == "search":
            q = (data.get("q") or "").strip()
            if not q:
                return

            def do_search():
                try:
                    lat = lon = None
                    parts = q.replace(",", " ").split()
                    if len(parts) == 2:
                        try:
                            lat, lon = float(parts[0]), float(parts[1])
                        except ValueError:
                            lat = lon = None
                    if lat is None:
                        from basilisk_ext import osint as _osint
                        r = _osint.geocode(q, fetch=fetcher, limit=1)
                        best = (r.get("results") or r.get("best")
                                if isinstance(r, dict) else None)
                        if isinstance(best, list) and best:
                            best = best[0]
                        if isinstance(best, dict):
                            lat = best.get("lat")
                            lon = best.get("lon")
                    if lat is not None and lon is not None:
                        def go():
                            js(f"LB.centerOn({float(lat)}, {float(lon)}, 9);")
                            set_status(f"centred on {q}")
                            return False
                        GLib.idle_add(go)
                    else:
                        def nope():
                            set_status(f"could not locate {q!r}")
                            return False
                        GLib.idle_add(nope)
                except Exception as e:                      # noqa: BLE001
                    _emsg = f"{type(e).__name__}: {e}"

                    def er(msg=_emsg):
                        set_status(f"search failed: {msg}")
                        return False
                    GLib.idle_add(er)

            import threading
            threading.Thread(target=do_search, daemon=True).start()

    ucm.connect("script-message-received::lb", on_message)

    def on_load(_wv, event):
        try:
            if event == WebKit.LoadEvent.FINISHED:
                set_status("Ready — click a layer to load it.")
        except Exception:
            pass
    wv.connect("load-changed", on_load)

    # The window content: the map fills it; the page draws its own control bar.
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(wv)
    toolbar.set_content(box)
    win.set_content(toolbar)

    # Load the page from the bundled assets.
    html = build_map_html()
    wv.load_html(html, "file://" + os.path.dirname(_here()) + "/")

    # Keep a reference and make sure closing the window doesn't crash anything.
    def on_close(*_a):
        state["closed"] = True
        return False
    try:
        win.connect("close-request", on_close)
    except Exception:
        pass

    def present():
        try:
            win.present()
        except Exception:
            pass
    GLib.idle_add(lambda: (present(), False)[1])
    return win


def _center_of(wv, js):
    """Best-effort current map centre.  We cannot synchronously read it back
    from JS here without a callback, so return a sensible default centre
    (world view → equator).  The flights layer fetches around this point; a
    future version can round-trip the centre via a message handler."""
    return None
