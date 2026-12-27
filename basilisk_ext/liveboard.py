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
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = ["open_liveboard", "Layers", "build_map_html"]


# ── asset lookup (mirrors basilisk._asset_paths, without importing it) ──

def _here() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _asset_dirs() -> List[str]:
    """Every place the Leaflet bundle may live, most-specific first.

    The board must work from a plain install (~/.local/share/basilisk, flat):
    install.sh copies `assets/app/liveboard/` to `${INSTALL_DIR}/liveboard/`,
    which is the first entry below.  The repo layout (`assets/app/liveboard`)
    is what a dev checkout and the wheel use.
    """
    root = os.path.dirname(_here())
    dirs = [
        os.path.expanduser("~/.local/share/basilisk/liveboard"),
        os.path.join(root, "assets", "app", "liveboard"),
        os.path.join(root, "liveboard"),
        os.path.join(_here(), "liveboard"),
        os.path.expanduser("~/.local/share/basilisk"),
        os.path.join(root, "assets", "app"),
        os.path.join(root, "assets"),
    ]
    try:
        import basilisk_assets                                  # type: ignore
        p = os.path.dirname(os.path.abspath(basilisk_assets.__file__))
        dirs.insert(1, os.path.join(p, "liveboard"))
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
                "were not found. Re-run install.sh (it copies "
                "assets/app/liveboard/ to ~/.local/share/basilisk/liveboard/), "
                "or copy them there by hand.</p></body>")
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
:root{
  --bg:#05070c; --glass:rgba(10,16,26,.72); --line:rgba(120,180,255,.22);
  --ink:#dbe9ff; --dim:#6f86a8; --acc:#39d0ff; --acc2:#ff4d6d; --ok:#41f59b;
  --warn:#ffc247;
}
html,body{margin:0;height:100%;background:var(--bg);color:var(--ink);
  font-family:"JetBrains Mono",ui-monospace,"Cascadia Code",Consolas,
    system-ui,sans-serif;overflow:hidden;user-select:none}
#map{position:absolute;inset:0;background:#04060a}
#map.flir{filter:invert(1) hue-rotate(180deg) saturate(.4) contrast(1.35) brightness(1.05)}
#map.nvg{filter:sepia(1) hue-rotate(65deg) saturate(4) contrast(1.25) brightness(1.1)}
#map.crt{filter:contrast(1.2) saturate(1.3) brightness(1.05)}
#map.red{filter:sepia(1) hue-rotate(-45deg) saturate(5) contrast(1.3)}
#scan{position:absolute;inset:0;z-index:500;pointer-events:none;opacity:0;
  transition:opacity .25s;background:
  repeating-linear-gradient(0deg,rgba(0,0,0,.16) 0 1px,transparent 1px 3px)}
#scan.on{opacity:1}
#scan:after{content:"";position:absolute;left:0;right:0;height:120px;
  background:linear-gradient(180deg,transparent,rgba(57,208,255,.08),transparent);
  animation:sweep 7s linear infinite}
@keyframes sweep{0%{top:-120px}100%{top:100%}}
#hud{position:absolute;z-index:900;left:14px;top:14px;bottom:14px;width:252px;
  display:flex;flex-direction:column;gap:10px;pointer-events:none}
#hud > *{pointer-events:auto}
.brand{display:flex;align-items:center;gap:10px;padding:10px 12px;
  background:var(--glass);border:1px solid var(--line);border-radius:14px;
  backdrop-filter:blur(14px)}
.brand .dot{width:9px;height:9px;border-radius:50%;background:var(--acc);
  box-shadow:0 0 12px var(--acc);animation:pulse 1.8s ease-in-out infinite}
@keyframes pulse{50%{opacity:.35}}
.brand b{font-size:13px;letter-spacing:.16em;font-weight:700}
.brand small{display:block;color:var(--dim);font-size:10px;letter-spacing:.1em}
#search{width:100%;box-sizing:border-box;background:rgba(9,14,22,.86);
  border:1px solid var(--line);color:var(--ink);border-radius:12px;
  padding:9px 12px;font:inherit;font-size:12px;outline:none}
#search:focus{border-color:var(--acc);box-shadow:0 0 0 2px rgba(57,208,255,.16)}
#layers{display:flex;flex-direction:column;gap:5px;overflow:auto;flex:1;
  padding:2px}
.chip{display:flex;align-items:center;gap:9px;background:var(--glass);
  border:1px solid var(--line);border-radius:11px;padding:8px 11px;
  font-size:12px;letter-spacing:.03em;cursor:pointer;transition:.16s;
  backdrop-filter:blur(12px)}
.chip:hover{border-color:rgba(120,180,255,.5);transform:translateX(2px)}
.chip .ic{width:8px;height:8px;border-radius:50%;background:#3b4a60;
  flex:0 0 auto;transition:.2s}
.chip.on{border-color:var(--acc);background:rgba(15,42,60,.72);
  box-shadow:0 0 18px rgba(57,208,255,.14)}
.chip.on .ic{background:var(--acc);box-shadow:0 0 9px var(--acc)}
.chip .n{margin-left:auto;color:var(--dim);font-size:11px;
  font-variant-numeric:tabular-nums}
.chip.on .n{color:var(--acc)}
.chip.spin .ic{animation:pulse .7s ease-in-out infinite}

#modes,#bases{display:flex;gap:5px}
#layers{flex:1 1 auto;min-height:0}
#hud{display:grid;grid-template-rows:auto auto 1fr auto auto;gap:10px;
  align-content:start}
#hud > .brand{}
.mode{flex:1;text-align:center;font-size:10px;letter-spacing:.08em;
  padding:7px 0;border-radius:9px;border:1px solid var(--line);
  background:var(--glass);color:var(--dim);cursor:pointer;transition:.15s}
.mode:hover{color:var(--ink)}
.mode.on{color:#04121a;background:var(--acc);border-color:var(--acc);
  font-weight:700}
.dayin{width:104px;background:rgba(6,11,20,.8);color:var(--ink);
  border:1px solid var(--line);border-radius:8px;padding:5px 7px;
  font:600 10px/1 ui-monospace,monospace;letter-spacing:.05em;outline:none}
.dayin:focus{border-color:var(--acc)}
.dayin::placeholder{color:var(--dim);opacity:.7}
.shotwrap{margin:2px 0 8px;border:1px solid var(--line);border-radius:6px;
  overflow:hidden;background:#000}
.shot{display:block;width:100%;max-height:220px;object-fit:cover}

#topright{position:absolute;z-index:900;right:14px;top:14px;text-align:right;
  font-size:11px;color:var(--dim);letter-spacing:.08em;pointer-events:none;
  text-shadow:0 0 6px #000;line-height:1.6}
#topright b{color:var(--ink)}
#status{position:absolute;z-index:900;bottom:14px;left:50%;transform:translateX(-50%);
  background:var(--glass);border:1px solid var(--line);border-radius:999px;
  padding:7px 16px;font-size:11px;color:var(--dim);letter-spacing:.04em;
  backdrop-filter:blur(12px);max-width:46%;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;pointer-events:none}
#panel{position:absolute;z-index:950;right:14px;bottom:58px;width:308px;
  max-height:52%;overflow:auto;background:rgba(8,13,21,.93);
  border:1px solid var(--line);border-radius:16px;padding:14px 16px;
  display:none;font-size:12px;backdrop-filter:blur(16px);
  box-shadow:0 18px 48px rgba(0,0,0,.55)}
#panel h3{margin:0 0 10px;font-size:13px;letter-spacing:.08em;
  color:var(--acc);text-transform:uppercase}
#panel .kv{display:flex;justify-content:space-between;gap:12px;padding:4px 0;
  border-bottom:1px dashed rgba(120,180,255,.14)}
#panel .kv span:first-child{color:var(--dim);font-size:10px;
  letter-spacing:.06em;text-transform:uppercase}
#panel .kv span:last-child{text-align:right;word-break:break-word}
#panel .close{float:right;cursor:pointer;color:var(--dim);font-size:14px}
#panel a{color:var(--acc)}
.leaflet-control-attribution{background:rgba(0,0,0,.45)!important;
  color:#5d7396!important;font-size:9px!important}
.leaflet-control-attribution a{color:var(--acc)!important}
.leaflet-bar a{background:#0b121c!important;color:var(--ink)!important;
  border-color:var(--line)!important}
.mk{width:100%;height:100%;border-radius:50%;box-shadow:0 0 10px currentColor;
  background:currentColor;border:1.5px solid rgba(0,0,0,.6)}
.mk-plane{color:#39d0ff}.mk-mil{color:#ff4d6d}.mk-sat{color:#ffd166}
.mk-quake{color:#ff8c42}.mk-fire{color:#ff3b1f}.mk-radio{color:#b388ff}
.mk-cam{color:#41f59b}.mk-launch{color:#ff9de2}.mk-cyc{color:#ffd23f}
.mk-lock{color:#fff;box-shadow:0 0 0 2px var(--acc),0 0 16px var(--acc)}
</style></head>
<body>
<div id="map"></div>
<div id="scan"></div>
<div id="hud">
  <div class="brand"><span class="dot"></span>
    <div><b>GOD'S EYE</b><small>LIVE SPATIAL INTEL</small></div></div>
  <input id="search" placeholder="Search place or lat,lon…" />
  <div id="layers">
    <div class="chip" data-layer="flights"><span class="ic"></span>FLIGHTS <span class="n"></span></div>
    <div class="chip" data-layer="military"><span class="ic"></span>MILITARY <span class="n"></span></div>
    <div class="chip" data-layer="satellites"><span class="ic"></span>SATELLITES <span class="n"></span></div>
    <div class="chip" data-layer="quakes"><span class="ic"></span>QUAKES <span class="n"></span></div>
    <div class="chip" data-layer="fires"><span class="ic"></span>FIRES <span class="n"></span></div>
    <div class="chip" data-layer="launches"><span class="ic"></span>LAUNCHES <span class="n"></span></div>
    <div class="chip" data-layer="weather"><span class="ic"></span>WEATHER <span class="n"></span></div>
    <div class="chip" data-layer="cameras"><span class="ic"></span>CAMERAS <span class="n"></span></div>
    <div class="chip" data-layer="radio"><span class="ic"></span>RADIO <span class="n"></span></div>
  </div>
  <div id="modes">
    <div class="mode on" data-mode="normal">OPTIC</div>
    <div class="mode" data-mode="nvg">NVG</div>
    <div class="mode" data-mode="flir">FLIR</div>
    <div class="mode" data-mode="red">IR</div>
  </div>
  <div id="bases">
    <div class="mode on" data-base="dark">DARK</div>
    <div class="mode" data-base="sat">SAT</div>
    <div class="mode" data-base="live">LIVE</div>
    <div class="mode" data-base="vector">VEC</div>
    <input id="liveday" class="dayin" type="text" placeholder="YYYY-MM-DD" title="satellite day (blank = latest)">
  </div>
</div>
<div id="topright"><b id="clock">--:--:--</b> UTC<br><span id="coords">--</span></div>
<div id="status">Ready — click a layer to load it.</div>
<div id="panel"><span class="close" onclick="LB.hidePanel()">✕</span>
  <h3 id="ptitle"></h3><div id="pbody"></div></div>
<script>__LEAFLET_JS__</script>
<script>
L.Icon.Default.imagePath = "__IMG_BASE__/";
const map = L.map('map', {worldCopyJump: true, zoomControl: false,
                          attributionControl: true,
                          preferCanvas: true}).setView([20, 0], 2);
L.control.zoom({position:'bottomright'}).addTo(map);
// Keyless, unwatermarked basemaps.  Esri's Canvas Dark Gray is the default
// (dark cockpit look), Esri satellite for imagery, Wikimedia's osm-intl as
// a clean vector fallback.  CARTO and the OSM tile server now serve
// "API KEY REQUIRED"/403 tiles to non-browser clients, so they are gone.
// NASA GIBS daily true-colour (VIIRS SNPP) — the latest available day comes
// from the no-date "default" path; a real day (YYYY-MM-DD) shows the archive.
function gibsLayer(day){
  const d = day ? day + '/' : '';
  return L.tileLayer(
    'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_SNPP_CorrectedReflectance_TrueColor/default/'
      + d + 'GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpg',
    {maxZoom: 9, minZoom: 0, maxNativeZoom: 9, attribution: '© NASA GIBS / NOAA VIIRS'});
}
const BASE = {
  dark: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 16, attribution: '© Esri'
  }),
  sat: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 18, attribution: '© Esri, Maxar, Earthstar'
  }),
  live: gibsLayer(''),
  vector: L.tileLayer('https://maps.wikimedia.org/osm-intl/{z}/{x}/{y}.png', {
    maxZoom: 18, attribution: '© OpenStreetMap contributors, Wikimedia'
  }),
};
let baseLayer = BASE.dark.addTo(map);
let liveDay = '';
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}', {
  maxZoom: 16, opacity: .9, pane: 'overlayPane'
}).addTo(map);
function setBase(name){
  const next = BASE[name] || BASE.dark;
  if(next === baseLayer) return;
  map.removeLayer(baseLayer);
  baseLayer = next.addTo(map);
}
function setLiveDay(day){
  // reload the live satellite tiles for a given day (YYYY-MM-DD) or latest ('')
  liveDay = day || '';
  BASE.live = gibsLayer(liveDay);
  if (lastLive) { map.removeLayer(lastLive); lastLive = null; }
  if (baseLayer === lastLive || lastLiveShown) {
    baseLayer = BASE.live.addTo(map); lastLive = baseLayer; lastLiveShown = true;
  }
  window.LB && LB.status(liveDay ? 'satellite tiles: ' + liveDay : 'satellite tiles: latest available day');
}
let lastLive = null, lastLiveShown = false;
function setBaseTrack(name){
  if (lastLive) { map.removeLayer(lastLive); lastLive = null; lastLiveShown = false; }
  setBase(name);
  if (BASE[name] === BASE.live) { lastLive = baseLayer; lastLiveShown = true; }
}
// exposed on window.LB once it is created below (setBase/setLiveDay live in
// closures that LB.setBase/LB.setLiveDay call at the end of this script)

const groups = {}, layerData = {}, locked = {};
let lockedMarker = null, lockedTrail = null, lockedKey = null;
function groupFor(name){
  if(!groups[name]) groups[name]=L.layerGroup().addTo(map);
  return groups[name];
}
const CLS = {'flights':'mk-plane','military':'mk-mil','satellites':'mk-sat',
  'quakes':'mk-quake','fires':'mk-fire','radio':'mk-radio','cameras':'mk-cam',
  'launches':'mk-launch','weather':'mk-cyc'};
function iconFor(kind, size, isLocked){
  const cls = (CLS[kind] || 'mk-plane') + (isLocked ? ' mk-lock' : '');
  const px = Math.round(size || 9);
  return L.divIcon({className:'', iconSize:[px,px],
    html:"<div class='mk "+cls+"' style='width:"+px+"px;height:"+px+"px'></div>"});
}
function setCount(name, n){
  const el = document.querySelector('.chip[data-layer="'+name+'"] .n');
  if(el) el.textContent = n ? String(n) : '';
}
function esc(s){
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;',
    '>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
const LABELS = {altitude_ft:'Alt ft', ground_speed_kt:'GS kt', track_deg:'Heading',
  mag:'Magnitude', depth_km:'Depth km', place:'Place', time:'Time',
  temp_c:'Temp °C', wind_kmh:'Wind km/h', humidity:'Humidity %',
  altitude_km:'Alt km', summary:'Conditions', operator:'Operator',
  provider:'Provider', vehicle:'Vehicle', pad:'Pad', net:'NET', status:'Status',
  nationality:'Nationality', purpose:'Purpose', url:'URL', city:'City',
  country:'Country', codec:'Codec', bitrate:'Bitrate', language:'Language',
  squawk:'Squawk', hex:'ICAO', flight:'Callsign', vertical_rate_fpm:'V/S fpm'};
function row(k, v){
  const key = LABELS[k] || k.replace(/_/g,' ');
  let val = esc(v);
  if(/^https?:\\/\\//.test(String(v)))
    val = "<a href='"+esc(v)+"' target='_blank' rel='noopener'>link</a>";
  return "<div class='kv'><span>"+esc(key)+"</span><span>"+val+"</span></div>";
}
function fmtTime(v){
  // USGS/launch feeds carry epoch milliseconds; show a readable UTC stamp.
  if(typeof v === 'number' && v > 1e11){
    const d = new Date(v);
    return d.toISOString().replace('T',' ').slice(0,19) + ' UTC';
  }
  return v;
}
function popupHtml(kind, props){
  let h = '';
  // a camera (or anything with a picture) shows what it sees, live
  const img = props.image || props.thumbnail;
  if (img && /^https?:\\/\\//.test(String(img)))
    h += "<div class='shotwrap'><img class='shot' src='"+esc(img)+"' alt=''></div>"
       + "<div class='kv'><span>image</span><span><a href='"+esc(img)
       + "' target='_blank' rel='noopener'>open full</a></span></div>";
  for(const [k,v] of Object.entries(props)){
    if(k === 'image' || k === 'thumbnail') continue;
    if(v===null||v===undefined||v===''||typeof v==='object') continue;
    h += row(k, fmtTime(v));
  }
  return h || "<div class='kv'><span>no details</span><span>"+esc(kind)+"</span></div>";
}
function titleOf(kind, f){
  return f.name || f.flight || f.title || f.place || (f.hex ? 'ICAO '+f.hex : kind);
}
function lockOn(kind, f, props, marker){
  if(lockedMarker){ lockedMarker.setIcon(locked.marker_icon); }
  lockedKey = kind + ':' + (f.hex || f.id || f.name || f.lat+','+f.lon);
  locked.marker_icon = marker.options.icon;
  marker.setIcon(iconFor(kind, kind==='quakes' ? Math.max(9, Math.min(24, 6+(f.mag||0)*2.6)) : 12, true));
  lockedMarker = marker;
  if(lockedTrail){ map.removeLayer(lockedTrail); lockedTrail = null; }
  lockedTrail = L.circle([f.lat, f.lon], {radius: 26000, color:'#39d0ff',
    weight:1.5, fill:false, dashArray:'4 6', opacity:.85}).addTo(map);
  map.setView([f.lat, f.lon], Math.max(map.getZoom(), 6), {animate:true});
  document.getElementById('ptitle').textContent = titleOf(kind, f);
  document.getElementById('pbody').innerHTML = popupHtml(kind, props);
  document.getElementById('panel').style.display = 'block';
}
window.LB = {
  setBase(name){ setBaseTrack(name); },
  setLiveDay(day){ setLiveDay(day); },
  setView(lat, lon, z){ map.setView([lat, lon], z || map.getZoom()); },
  clearLayer(name){
    if(groups[name]) groups[name].clearLayers();
    layerData[name] = [];
    locked[name] = {};
    setCount(name, 0);
  },
  setLayer(name, features){
    this.clearLayer(name);
    const g = groupFor(name);
    layerData[name] = features;
    for(const f of features){
      if(f.lat===null || f.lat===undefined || f.lon===null || f.lon===undefined) continue;
      const size = name==='quakes' ? Math.max(6, Math.min(22, 4 + (f.mag||0)*2.5)) : 9;
      const m = L.marker([f.lat, f.lon], {icon: iconFor(name, size), keyboard:false});
      const props = Object.assign({}, f); delete props.lat; delete props.lon;
      m.on('click', () => lockOn(name, f, props, m));
      m.bindTooltip(esc(titleOf(name, f)), {direction:'top', offset:[0,-8],
        className:'lb-tt'});
      m.addTo(g);
    }
    setCount(name, features.length);
  },
  status(msg){ document.getElementById('status').textContent = msg; },
  hidePanel(){ document.getElementById('panel').style.display='none';
    if(lockedMarker){ lockedMarker.setIcon(locked.marker_icon); lockedMarker=null; }
    if(lockedTrail){ map.removeLayer(lockedTrail); lockedTrail=null; } },
  setChip(name, on){
    const el = document.querySelector('.chip[data-layer="'+name+'"]');
    if(el){ el.classList.toggle('on', !!on); el.classList.remove('spin'); }
  },
  setBusy(name, on){
    const el = document.querySelector('.chip[data-layer="'+name+'"]');
    if(el) el.classList.toggle('spin', !!on);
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
  window.webkit.messageHandlers.lb.postMessage(JSON.stringify({type:'layer', name}));
});
LB.bindSearch(q => {
  window.webkit.messageHandlers.lb.postMessage(JSON.stringify({type:'search', q}));
});
document.querySelectorAll('.mode[data-mode]').forEach(el => {
  el.addEventListener('click', () => {
    document.querySelectorAll('.mode[data-mode]').forEach(x => x.classList.remove('on'));
    el.classList.add('on');
    const m = el.dataset.mode;
    const mp = document.getElementById('map');
    mp.className = (m === 'normal') ? '' : m;
    document.getElementById('scan').classList.toggle('on',
      m === 'flir' || m === 'nvg');
    window.webkit.messageHandlers.lb.postMessage(JSON.stringify({type:'mode', mode:m}));
  });
});
document.querySelectorAll('.mode[data-base]').forEach(el => {
  el.addEventListener('click', () => {
    document.querySelectorAll('.mode[data-base]').forEach(x => x.classList.remove('on'));
    el.classList.add('on');
    LB.setBase(el.dataset.base);
  });
});
const _dayin = document.getElementById('liveday');
if (_dayin) {
  _dayin.addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      const v = _dayin.value.trim();
      if (!v || /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(v)) {
        LB.setLiveDay(v);
        if (v) {
          document.querySelectorAll('.mode[data-base]').forEach(x =>
            x.classList.toggle('on', x.dataset.base === 'live'));
          LB.setBase('live');
        }
      }
    }
  });
}
function sendCenter(){
  const c = map.getCenter();
  window.webkit.messageHandlers.lb.postMessage(JSON.stringify(
    {type:'center', lat:c.lat, lon:c.lng, z:map.getZoom()}));
}
map.on('moveend zoomend', sendCenter);
setTimeout(sendCenter, 300);
function tick(){
  const d = new Date();
  document.getElementById('clock').textContent =
    String(d.getUTCHours()).padStart(2,'0') + ':' +
    String(d.getUTCMinutes()).padStart(2,'0') + ':' +
    String(d.getUTCSeconds()).padStart(2,'0');
  const c = map.getCenter();
  document.getElementById('coords').textContent =
    c.lat.toFixed(3) + '°, ' + ((c.lng+540)%360-180).toFixed(3) + '°  z' + map.getZoom();
  setTimeout(tick, 1000);
}
tick();
</script>
</body></html>
"""


class Layers:
    """Which layer chips are currently ON, and the label→layer mapping."""

    NAMES = ("flights", "military", "satellites", "quakes", "fires",
             "radio", "cameras", "weather", "launches")

    def __init__(self):
        self.active: Dict[str, bool] = {n: False for n in self.NAMES}
        self.center: Tuple[float, float, int] = (20.0, 0.0, 2)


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
    # Tie the board to the running application (and its parent window), or
    # the window is orphaned: Gtk.Application has no live window, so the
    # main loop can return the moment the opening callback ends.
    try:
        app = None
        if parent is not None:
            try:
                app = parent.get_application()
            except Exception:
                app = None
            if isinstance(app, Gtk.Application):
                win.set_application(app)
            try:
                win.set_transient_for(parent)
            except Exception:
                pass
        else:
            app = Gtk.Application.get_default()
            if app is not None:
                win.set_application(app)
    except Exception:
        pass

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
            wv.evaluate_javascript(code, len(code.encode("utf-8")),
                                   None, None, None, None, None)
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
                    c = _center_of(wv, js, state) or (20.0, 0.0)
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
                    # California DOT live cameras across the districts, fetched
                    # in parallel (6 sequential catalogs took >12 s before).
                    regs = ("caltrans_d3", "caltrans_d4", "caltrans_d5",
                            "caltrans_d7", "caltrans_d8", "caltrans_d11")
                    from concurrent.futures import ThreadPoolExecutor
                    def _one(reg):
                        return _live.cameras(reg, fetch=fetcher, limit=120)
                    with ThreadPoolExecutor(max_workers=len(regs)) as pool:
                        rrs = list(pool.map(_one, regs))
                    for rr in rrs:
                        if rr.get("ok"):
                            features += rr.get("cameras", [])
                elif name == "weather":
                    # A weather layer: active cyclones (points) + queried
                    # forecast at the map centre if the host asked for a
                    # point; the cyclones are the globe-scale weather layer.
                    c = _center_of(wv, js, state) or (20.0, 0.0)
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
            # WebKitGTK 6.0 hands the JSCValue itself (no .get_js_value()
            # wrapper as WebKit2 4.x/Gtk3 did); accept either form.
            raw = None
            for attr in ("get_js_value",):
                fn = getattr(message, attr, None)
                if callable(fn):
                    raw = fn()
                    break
            if raw is None:
                raw = message
            s = raw.to_string() if hasattr(raw, "to_string") else str(raw)
            data = json.loads(s)
        except Exception:
            return
        kind = data.get("type")
        if kind == "center":
            try:
                st = state["layers"]
                st.center = (float(data.get("lat", 20.0)),
                             float(data.get("lon", 0.0)),
                             int(data.get("z", 2)))
            except Exception:
                pass
            return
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
                    js(f"LB.setBusy({json.dumps(name)}, true);")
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
    # Without the expand flags GTK4 gives the WebView its natural (zero)
    # height and the map area collapses to a thin strip.
    wv.set_hexpand(True)
    wv.set_vexpand(True)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.set_hexpand(True)
    box.set_vexpand(True)
    box.append(wv)
    toolbar.set_content(box)
    toolbar.set_vexpand(True)
    win.set_content(toolbar)

    # Load the page from the bundled assets.  The base URL must be a real
    # directory that holds the Leaflet bundle (images/ is what the CSS and
    # L.Icon.Default.imagePath fetch), so resolve the bundle directory instead
    # of assuming this module lives one level under assets/app/ — an installed
    # copy lives in ~/.local/share/basilisk/basilisk_ext/, where dirname(_here())
    # is NOT an existing directory.
    html = build_map_html()
    _leaflet_js = _find("leaflet.js")
    _base_dir = os.path.dirname(_leaflet_js) if _leaflet_js else _here()
    wv.load_html(html, "file://" + os.path.abspath(_base_dir) + "/")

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


def _center_of(wv, js, state=None):
    """The current map centre as (lat, lon).

    The page pushes its centre up on every moveend/zoomend through the `lb`
    message handler, so this is the last position the user looked at — the
    flights and weather layers fetch around where they are actually looking,
    not around a fixed equator point.  Falls back to the world view."""
    if state:
        try:
            lat, lon, _z = state["layers"].center
            return (float(lat), float(lon))
        except Exception:
            pass
    return None
