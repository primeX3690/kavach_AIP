(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var token = null, me = null, es = null, clockOffset = 0;
  var entities = {}, zones = [], events = [], trails = {}, selected = null, serverTrail = [];
  var intLayers = { swaths: [], geoint_alerts: [], socmint_reports: [] };
  var replayMode = false, replayData = null, replayFrac = 1.0;
  var layerOn = { SEA: true, AIR: true, LAND: true, INTEL: true, ORBITAL_SATELLITE: true, HIGH_ALTITUDE_TELEMETRY: true };
  var AFF_COLOR = { FRIEND: '#38bdf8', HOSTILE: '#ef4444', SUSPECT: '#f59e0b', NEUTRAL: '#22c55e', UNKNOWN: '#cbd5e1' };

  function toMgrsQuick(lat, lon) {
    if (lat < -80 || lat > 84) return 'UPS';
    var bands = 'CDEFGHJKLMNPQRSTUVWX';
    var zone = Math.max(1, Math.min(60, Math.floor((lon + 180) / 6) + 1));
    var band = bands.charAt(Math.max(0, Math.min(19, Math.floor((lat + 80) / 8))));
    var lon0 = (zone - 1) * 6 - 180 + 3;
    var r = Math.PI / 180, a = 6378137.0, e2 = 0.00669437999;
    var phi = lat * r, dl = (lon - lon0) * r;
    var N = a / Math.sqrt(1 - e2 * Math.sin(phi) * Math.sin(phi));
    var east = Math.round(500000 + 0.9996 * N * Math.cos(phi) * dl);
    var north = Math.round(0.9996 * (a * (1 - e2 / 4) * phi));
    if (north < 0) north += 10000000;
    var eStr = String(Math.abs(east % 100000)).padStart(5, '0').slice(0, 4);
    var nStr = String(Math.abs(north % 100000)).padStart(5, '0').slice(0, 4);
    return (zone < 10 ? '0' : '') + zone + band + ' ' + eStr + ' ' + nStr;
  }
  var TILE_URL = window.KAVACH_TILE_URL || 'http://127.0.0.1:8090/tiles/{z}/{x}/{y}.png';
  var tileCache = {}, view = { lat: 18.7, lon: 72.6, zoom: 9 };
  if (window.KAVACH_TILE_METADATA_URL) {
    fetch(window.KAVACH_TILE_METADATA_URL).then(function (r) { return r.ok ? r.json() : null; }).then(function (m) {
      if (!m) return;
      var label = $('mapAttribution');
      if (label) label.textContent = 'Basemap: ' + (m.name || 'offline') + (m.attribution ? ' — ' + m.attribution : '');
    }).catch(function () { /* grid-only mode is expected when no offline tile set is mounted */ });
  }
  var canvas = $('map'), ctx = canvas.getContext('2d');

  function api(method, path, body) {
    var opts = { method: method, headers: { 'Content-Type': 'application/json' } };
    if (token) opts.headers.Authorization = 'Bearer ' + token;
    if (body) opts.body = JSON.stringify(body);
    return fetch(path, opts).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, status: r.status, data: j }; }); });
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function fmtT(ts) { return new Date(ts * 1000).toISOString().substr(11, 8) + 'Z'; }
  function nowS() { return Date.now() / 1000 + clockOffset; }
  function layerOf(e) {
    return (e.domain === 'SEA' || e.domain === 'AIR' || e.domain === 'LAND' ||
      e.domain === 'ORBITAL_SATELLITE' || e.domain === 'HIGH_ALTITUDE_TELEMETRY') ? e.domain : 'INTEL';
  }

  // ---------- projection (Web Mercator) ----------
  function worldPx(lat, lon, z) {
    var s = 256 * Math.pow(2, z), x = (lon + 180) / 360 * s;
    var sin = Math.sin(lat * Math.PI / 180); sin = Math.max(-0.9999, Math.min(0.9999, sin));
    return { x: x, y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * s };
  }
  function toScreen(lat, lon) {
    var c = worldPx(view.lat, view.lon, view.zoom), p = worldPx(lat, lon, view.zoom);
    return { x: p.x - c.x + canvas.width / 2, y: p.y - c.y + canvas.height / 2 };
  }
  function toLatLon(x, y) {
    var c = worldPx(view.lat, view.lon, view.zoom), s = 256 * Math.pow(2, view.zoom);
    var wx = c.x + x - canvas.width / 2, wy = c.y + y - canvas.height / 2;
    var lon = wx / s * 360 - 180, n = Math.PI - 2 * Math.PI * wy / s;
    return { lat: 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n))), lon: lon };
  }
  function resize() { var r = canvas.parentNode.getBoundingClientRect(); canvas.width = r.width; canvas.height = r.height; draw(); }

  // ---------- drawing ----------
  function drawTiles() {
    if (!TILE_URL) return;
    var z = Math.round(view.zoom), n = Math.pow(2, z), scale = Math.pow(2, view.zoom - z);
    var c = worldPx(view.lat, view.lon, z), tl = { x: c.x - canvas.width / 2 / scale, y: c.y - canvas.height / 2 / scale };
    for (var tx = Math.floor(tl.x / 256); tx <= Math.floor((tl.x + canvas.width / scale) / 256); tx++) {
      for (var ty = Math.floor(tl.y / 256); ty <= Math.floor((tl.y + canvas.height / scale) / 256); ty++) {
        if (ty < 0 || ty >= n) continue;
        var key = z + '/' + ((tx % n + n) % n) + '/' + ty, img = tileCache[key];
        if (!img) { img = new Image(); img.onload = draw; img.src = TILE_URL.replace('{z}', z).replace('{x}', (tx % n + n) % n).replace('{y}', ty); tileCache[key] = img; }
        if (img.complete && img.naturalWidth) ctx.drawImage(img, (tx * 256 - tl.x) * scale, (ty * 256 - tl.y) * scale, 256 * scale, 256 * scale);
      }
    }
  }
  function drawGrid() {
    ctx.strokeStyle = '#16222f'; ctx.fillStyle = '#4b6074'; ctx.font = '11px sans-serif'; ctx.lineWidth = 1;
    var tl = toLatLon(0, 0), br = toLatLon(canvas.width, canvas.height);
    var step = view.zoom >= 10 ? 0.1 : view.zoom >= 8 ? 0.5 : view.zoom >= 6 ? 2 : 5;
    for (var la = Math.ceil(br.lat / step) * step; la <= tl.lat; la += step) { var y = toScreen(la, view.lon).y; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(canvas.width, y); ctx.stroke(); ctx.fillText(la.toFixed(1) + '\u00b0N', 4, y - 2); }
    for (var lo = Math.ceil(tl.lon / step) * step; lo <= br.lon; lo += step) { var x = toScreen(view.lat, lo).x; ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, canvas.height); ctx.stroke(); ctx.fillText(lo.toFixed(1) + '\u00b0E', x + 3, canvas.height - 14); }
  }
  function drawZones() {
    if (!$('showZones').checked) return;
    zones.forEach(function (z) {
      ctx.beginPath();
      z.polygon.forEach(function (p, i) { var s = toScreen(p[0], p[1]); if (i) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y); });
      ctx.closePath();
      var col = z.kind === 'RESTRICTED' ? '239,68,68' : z.kind === 'PORT' ? '56,189,248' : '245,158,11';
      ctx.fillStyle = 'rgba(' + col + ',0.10)'; ctx.fill(); ctx.strokeStyle = 'rgba(' + col + ',0.8)'; ctx.setLineDash([6, 4]); ctx.stroke(); ctx.setLineDash([]);
      var s0 = toScreen(z.polygon[0][0], z.polygon[0][1]); ctx.fillStyle = 'rgba(' + col + ',0.95)'; ctx.fillText(z.name, s0.x + 4, s0.y + 12);
    });
  }
  var critical = {};
  function symbol(e, s) {
    ctx.save(); ctx.translate(s.x, s.y);
    var age = nowS() - e.last_ts, faded = e.status === 'LOST' || age > 120;
    ctx.globalAlpha = faded ? 0.35 : 1;
    ctx.fillStyle = e.status === 'TENTATIVE' ? '#94a3b8' :
      (AFF_COLOR[e.affiliation] && e.affiliation !== 'UNKNOWN' ? AFF_COLOR[e.affiliation] :
        (e.domain === 'AIR' ? '#a3e635' : e.domain === 'SEA' ? '#38bdf8' : e.domain === 'LAND' ? '#fbbf24' :
          e.domain === 'ORBITAL_SATELLITE' ? '#e879f9' : e.domain === 'HIGH_ALTITUDE_TELEMETRY' ? '#fb7185' : '#c084fc'));
    ctx.strokeStyle = '#04202e'; ctx.lineWidth = 1;
    ctx.beginPath();
    if (e.domain === 'SEA') { ctx.moveTo(0, -7); ctx.lineTo(6, 0); ctx.lineTo(0, 7); ctx.lineTo(-6, 0); }
    else if (e.domain === 'AIR') { ctx.rotate((e.course_deg || 0) * Math.PI / 180); ctx.moveTo(0, -8); ctx.lineTo(6, 6); ctx.lineTo(0, 3); ctx.lineTo(-6, 6); }
    else if (e.domain === 'ORBITAL_SATELLITE') {
      ctx.moveTo(0, -6); ctx.lineTo(5, 0); ctx.lineTo(0, 6); ctx.lineTo(-5, 0); ctx.closePath(); ctx.fill(); ctx.stroke();
      ctx.fillRect(-10, -3, 4, 6); ctx.strokeRect(-10, -3, 4, 6); ctx.fillRect(6, -3, 4, 6); ctx.strokeRect(6, -3, 4, 6);
    }
    else {
      if (e.domain === 'HIGH_ALTITUDE_TELEMETRY') { ctx.moveTo(0, -9); ctx.lineTo(5, 6); ctx.lineTo(0, 3); ctx.lineTo(-5, 6); }
      else if (e.domain === 'LAND') { ctx.rect(-5, -5, 10, 10); } else { ctx.arc(0, 0, 6, 0, 7); }
      ctx.closePath(); ctx.fill(); ctx.stroke();
    }
    ctx.restore();
    if (critical[e.entity_id] && nowS() - critical[e.entity_id] < 600) {
      ctx.strokeStyle = '#ef4444'; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(s.x, s.y, 12 + 3 * Math.sin(Date.now() / 250), 0, 7); ctx.stroke();
    }
    if (selected === e.entity_id) { ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(s.x, s.y, 16, 0, 7); ctx.stroke(); }
  }
  function drawIntLayers() {
    var geointEl = $('showGeoint'), socmintEl = $('showSocmint');
    if (geointEl && geointEl.checked) {
      (intLayers.swaths || []).forEach(function (sw) {
        if (!sw.polygon || sw.polygon.length < 3) return;
        ctx.beginPath();
        sw.polygon.forEach(function (p, i) { var s = toScreen(p[0], p[1]); if (i) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y); });
        ctx.closePath();
        ctx.fillStyle = 'rgba(232,121,249,0.08)'; ctx.fill();
        ctx.strokeStyle = 'rgba(232,121,249,0.6)'; ctx.setLineDash([4, 4]); ctx.stroke(); ctx.setLineDash([]);
      });
      (intLayers.geoint_alerts || []).forEach(function (al) {
        var s = toScreen(al.lat, al.lon);
        ctx.strokeStyle = '#e879f9'; ctx.lineWidth = 2;
        ctx.strokeRect(s.x - 6, s.y - 6, 12, 12);
        if (view.zoom >= 8) { ctx.fillStyle = '#f0abfc'; ctx.font = '10px sans-serif'; ctx.fillText('GEOINT: ' + al.category, s.x + 8, s.y + 3); }
      });
    }
    if (socmintEl && socmintEl.checked) {
      (intLayers.socmint_reports || []).forEach(function (rp) {
        var s = toScreen(rp.lat, rp.lon);
        ctx.fillStyle = 'rgba(34,197,94,0.85)';
        ctx.beginPath(); ctx.arc(s.x, s.y, 4, 0, 7); ctx.fill();
        if (view.zoom >= 8) { ctx.fillStyle = '#86efac'; ctx.font = '10px sans-serif'; ctx.fillText('SOC: ' + (rp.categories ? rp.categories[0] : 'REPORT'), s.x + 6, s.y + 3); }
      });
    }
  }
  function draw() {
    ctx.fillStyle = '#0b1118'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    drawTiles(); drawGrid(); drawZones(); drawIntLayers();
    var showTent = $('showTent').checked, predEl = $('showPred');
    var showPred = !predEl || predEl.checked;
    Object.keys(entities).forEach(function (id) {
      var e = entities[id];
      if (!layerOn[layerOf(e)] || (e.status === 'TENTATIVE' && !showTent && selected !== id)) return;
      if ($('showTrails').checked && trails[id] && trails[id].length > 1) {
        ctx.strokeStyle = e.domain === 'ORBITAL_SATELLITE' ? 'rgba(232,121,249,0.75)' :
          e.domain === 'HIGH_ALTITUDE_TELEMETRY' ? 'rgba(251,113,133,0.7)' : 'rgba(148,163,184,0.45)';
        ctx.lineWidth = e.domain === 'ORBITAL_SATELLITE' ? 2 : 1; ctx.beginPath();
        trails[id].forEach(function (p, i) { var s = toScreen(p[0], p[1]); if (i) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y); }); ctx.stroke();
      }
      var lat = e.lat, lon = e.lon;
      if (replayMode && replayData && replayData.tracks) {
        var rt = replayData.tracks.filter(function (t) { return t.entity_id === id; })[0];
        if (rt && rt.points && rt.points.length) {
          var idx = Math.max(0, Math.min(rt.points.length - 1, Math.floor(replayFrac * (rt.points.length - 1))));
          lat = rt.points[idx].lat; lon = rt.points[idx].lon;
        }
      }
      var s = toScreen(lat, lon);
      if (s.x < -20 || s.y < -20 || s.x > canvas.width + 20 || s.y > canvas.height + 20) return;
      if (showPred && e.predicted_waypoints && e.predicted_waypoints.length && !replayMode) {
        ctx.strokeStyle = 'rgba(56,189,248,0.65)'; ctx.setLineDash([4, 3]); ctx.lineWidth = 1; ctx.beginPath();
        ctx.moveTo(s.x, s.y);
        e.predicted_waypoints.forEach(function (wp) { var ws = toScreen(wp.lat, wp.lon); ctx.lineTo(ws.x, ws.y); });
        ctx.stroke(); ctx.setLineDash([]);
      }
      if (e.speed_mps > 0.5) { var L = Math.min(40, 6 + e.speed_mps * 1.2), a = e.course_deg * Math.PI / 180; ctx.strokeStyle = 'rgba(214,226,238,0.6)'; ctx.beginPath(); ctx.moveTo(s.x, s.y); ctx.lineTo(s.x + Math.sin(a) * L, s.y - Math.cos(a) * L); ctx.stroke(); }
      symbol(e, s);
      if (view.zoom >= 9 || selected === id) { ctx.fillStyle = '#9fb3c8'; ctx.font = '11px sans-serif'; ctx.fillText(e.identifiers.mmsi || e.identifiers.icao || e.identifiers.callsign || e.track_id.slice(0, 8), s.x + 10, s.y - 8); }
    });
    if (serverTrail.length > 1 && selected) {
      ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 2; ctx.beginPath();
      serverTrail.forEach(function (p, i) { var s = toScreen(p.lat, p.lon); if (i) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y); }); ctx.stroke();
    }
  }
  setInterval(function () { $('clock').textContent = new Date(nowS() * 1000).toISOString().substr(0, 19) + 'Z'; draw(); }, 1000);

  // ---------- interaction ----------
  var drag = null;
  canvas.addEventListener('mousedown', function (ev) { drag = { x: ev.offsetX, y: ev.offsetY, lat: view.lat, lon: view.lon, moved: false }; canvas.style.cursor = 'grabbing'; });
  window.addEventListener('mouseup', function () { canvas.style.cursor = 'grab'; });
  canvas.addEventListener('mousemove', function (ev) {
    var ll = toLatLon(ev.offsetX, ev.offsetY); $('coords').textContent = ll.lat.toFixed(4) + ', ' + ll.lon.toFixed(4) + '  |  MGRS ' + toMgrsQuick(ll.lat, ll.lon) + '  z' + view.zoom.toFixed(1);
    if (!drag || !(ev.buttons & 1)) return;
    var dx = ev.offsetX - drag.x, dy = ev.offsetY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    var c = worldPx(drag.lat, drag.lon, view.zoom), n = toLatLonFrom(c.x - dx, c.y - dy); view.lat = n.lat; view.lon = n.lon; draw();
  });
  function toLatLonFrom(wx, wy) { var s = 256 * Math.pow(2, view.zoom), n = Math.PI - 2 * Math.PI * wy / s; return { lat: 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n))), lon: wx / s * 360 - 180 }; }
  canvas.addEventListener('mouseup', function (ev) { if (drag && !drag.moved) pick(ev.offsetX, ev.offsetY); drag = null; });
  canvas.addEventListener('wheel', function (ev) { ev.preventDefault(); view.zoom = Math.max(3, Math.min(15, view.zoom + (ev.deltaY < 0 ? 0.5 : -0.5))); draw(); }, { passive: false });
  function pick(x, y) {
    var best = null, bd = 16;
    Object.keys(entities).forEach(function (id) { var e = entities[id]; if (!layerOn[layerOf(e)]) return; var s = toScreen(e.lat, e.lon), d = Math.hypot(s.x - x, s.y - y); if (d < bd) { bd = d; best = id; } });
    select(best);
  }
  function fit() {
    var ids = Object.keys(entities); if (!ids.length) return;
    var la = ids.map(function (i) { return entities[i].lat; }), lo = ids.map(function (i) { return entities[i].lon; });
    view.lat = (Math.min.apply(null, la) + Math.max.apply(null, la)) / 2; view.lon = (Math.min.apply(null, lo) + Math.max.apply(null, lo)) / 2;
    var span = Math.max(Math.max.apply(null, la) - Math.min.apply(null, la), (Math.max.apply(null, lo) - Math.min.apply(null, lo)) * 0.6, 0.02);
    view.zoom = Math.max(4, Math.min(12, Math.log2(360 / span) - 1.4)); draw();
  }
  $('fit').onclick = fit;
  document.querySelectorAll('[data-dom]').forEach(function (c) { c.onchange = function () { layerOn[c.getAttribute('data-dom')] = c.checked; draw(); }; });
  ['showZones', 'showTrails', 'showTent', 'showPred', 'showOsint', 'showGeoint', 'showSocmint'].forEach(function (i) { if ($(i)) $(i).onchange = draw; });
  document.querySelectorAll('#tabs button').forEach(function (b) { b.onclick = function () { showTab(b.getAttribute('data-tab')); }; });
  function showTab(name) {
    document.querySelectorAll('#tabs button').forEach(function (b) { b.classList.toggle('active', b.getAttribute('data-tab') === name); });
    document.querySelectorAll('.tab').forEach(function (t) { t.classList.add('hidden'); });
    if ($('tab-' + name)) $('tab-' + name).classList.remove('hidden');
    if (name === 'actions') loadActions();
    if (name === 'graph' && selected) loadGraph(selected);
  }
  function loadGraph(eid) {
    var box = $('graphBody'); if (!box) return;
    clear(box); box.appendChild(el('div', 'muted', 'Loading multi-hop links for ' + eid + '...'));
    api('GET', '/api/graph/' + encodeURIComponent(eid) + '?hops=2').then(function (r) {
      clear(box);
      if (!r.ok || !r.data.nodes || !r.data.nodes.length) { box.appendChild(el('div', 'muted', 'No linked entities found.')); return; }
      box.appendChild(el('div', 'small muted', r.data.nodes.length + ' nodes, ' + r.data.edges.length + ' edges (2-hop)'));
      r.data.nodes.forEach(function (n) {
        box.appendChild(el('div', 'graphNode', '[hop ' + n.depth + '] ' + n.kind + ' — ' + (n.label || n.id) + ' (' + n.id + ')'));
      });
      if (r.data.edges.length) {
        box.appendChild(el('h4', null, 'Relationships'));
        r.data.edges.forEach(function (ed) {
          box.appendChild(el('div', 'graphEdge', ed.src + ' --[' + ed.type + ']--> ' + ed.dst));
        });
      }
    });
  }
  function loadIntLayers() {
    api('GET', '/api/layers/int').then(function (r) { if (r.ok) { intLayers = r.data; draw(); } });
  }
  if ($('exportCot')) {
    $('exportCot').onclick = function () {
      fetch('/api/cot', { headers: token ? { Authorization: 'Bearer ' + token } : {} })
        .then(function (r) { return r.text(); })
        .then(function (xml) {
          var blob = new Blob([xml], { type: 'application/xml' });
          var a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'kavach_cop.cot.xml'; a.click();
        });
    };
  }
  if ($('replayToggle')) {
    $('replayToggle').onclick = function () {
      replayMode = !replayMode;
      $('replayToggle').textContent = replayMode ? 'Live' : 'Replay';
      if (replayMode) {
        api('GET', '/api/replay?since_s=3600').then(function (r) { if (r.ok) { replayData = r.data; draw(); } });
      } else {
        $('replayLabel').textContent = 'LIVE'; draw();
      }
    };
  }
  if ($('replaySlider')) {
    $('replaySlider').oninput = function () {
      replayFrac = Number($('replaySlider').value) / 100;
      if (replayMode) { $('replayLabel').textContent = Math.round(replayFrac * 100) + '%'; draw(); }
    };
  }
  if ($('genSitrep')) {
    $('genSitrep').onclick = function () {
      var out = $('askOut'); clear(out);
      api('GET', '/api/sitrep?since_s=3600' + (selected ? '&focus=' + encodeURIComponent(selected) : '')).then(function (r) {
        if (!r.ok) { out.appendChild(el('div', 'card', r.data.error || 'SITREP unavailable')); return; }
        out.appendChild(el('div', 'small muted', 'Source: ' + r.data.source));
        out.appendChild(el('pre', 'sitrep', r.data.sitrep));
      });
    };
  }
  if ($('pbDark')) {
    $('pbDark').onclick = function () {
      if (!selected) return;
      api('POST', '/api/playbooks/trigger', { playbook_id: 'DARK_VESSEL_RF_RESPONSE', entity_id: selected, justification: 'Commander initiated from COP' })
        .then(function (r) { toast(r.ok ? 'Playbook queued: ' + r.data.created_action_ids.length + ' approval(s) required.' : (r.data.error || 'failed')); });
    };
  }
  if ($('pbSwarm')) {
    $('pbSwarm').onclick = function () {
      if (!selected) return;
      api('POST', '/api/playbooks/trigger', { playbook_id: 'SWARM_JAMMING_RESPONSE', entity_id: selected, justification: 'Commander initiated from COP' })
        .then(function (r) { toast(r.ok ? 'Playbook queued: ' + r.data.created_action_ids.length + ' approval(s) required.' : (r.data.error || 'failed')); });
    };
  }

  // ---------- panels ----------
  function select(id) {
    selected = id; serverTrail = []; draw(); renderEntity();
    if (id) { showTab('entity'); var e = entities[id]; api('GET', '/api/history/' + encodeURIComponent(e.entity_id) + '?since_s=86400').then(function (r) { if (r.ok && selected === id) { serverTrail = r.data; draw(); } }); }
  }
  function renderEntity() {
    var body = $('entityBody'); clear(body); var form = $('actionForm');
    var e = selected && entities[selected];
    if (!e) { body.textContent = 'Select a contact on the map.'; form.classList.add('hidden'); return; }
    var t = el('table'), rows = [['Entity', e.entity_id], ['Affiliation', e.affiliation || 'UNKNOWN'],
      ['Identity', Object.keys(e.identifiers).map(function (k) { return k + ': ' + e.identifiers[k]; }).join(', ') || 'unidentified'],
      ['Type', e.kind], ['Domain / owner', e.domain + ' / ' + e.unit], ['Status', e.status + ' (conf ' + e.confidence + ')'],
      ['Position', e.lat.toFixed(4) + ', ' + e.lon.toFixed(4)], ['MGRS Grid', e.mgrs || toMgrsQuick(e.lat, e.lon)],
      ['Speed / course', e.speed_mps + ' m/s / ' + e.course_deg + '\u00b0'], ['Sensors', e.sensors.join(', ')], ['Classification', e.classification], ['Last update', fmtT(e.last_ts)]];
    if (e.altitude_km !== undefined && e.altitude_km !== null) rows.splice(8, 0, ['Altitude', e.altitude_km.toFixed(2) + ' km']);
    if (e.velocity_kms !== undefined && e.velocity_kms !== null) rows.splice(9, 0, ['Velocity', e.velocity_kms.toFixed(3) + ' km/s']);
    rows.forEach(function (r) { var tr = el('tr'); tr.appendChild(el('td', null, r[0])); tr.appendChild(el('td', null, r[1])); t.appendChild(tr); }); body.appendChild(t);
    var rel = events.filter(function (v) { return (v.entity_ids || []).indexOf(e.entity_id) >= 0; }).slice(0, 6);
    if (rel.length) { body.appendChild(el('h4', null, 'Recent alerts')); rel.forEach(function (v) { body.appendChild(alertNode(v, false)); }); }
    var canAct = me.roles.indexOf('ANALYST') >= 0 || me.roles.indexOf('COMMANDER') >= 0 || me.roles.indexOf('SENSOR_OPERATOR') >= 0;
    form.classList.toggle('hidden', !canAct);
    if ($('playbookBox')) $('playbookBox').classList.toggle('hidden', !canAct);
  }
  function alertNode(v, clickable) {
    var d = el('div', 'alert ' + v.severity); d.appendChild(el('b', null, v.type.replace(/_/g, ' '))); d.appendChild(el('span', null, v.summary)); d.appendChild(el('div', 't', fmtT(v.ts) + '  ' + v.severity));
    if (clickable !== false) d.onclick = function () { var id = (v.entity_ids || [])[0]; if (v.details && v.details.lat !== undefined) { view.lat = v.details.lat; view.lon = v.details.lon; if (view.zoom < 9) view.zoom = 10; } if (id && entities[id]) select(id); else draw(); };
    return d;
  }
  function renderAlerts() { var box = $('alerts'); clear(box); events.slice(0, 80).forEach(function (v) { box.appendChild(alertNode(v)); }); }
  function addEvent(v) {
    if (events.some(function (x) { return x.event_id === v.event_id; })) return;
    events.unshift(v); events.sort(function (a, b) { return b.ts - a.ts; }); renderAlerts();
    if (v.severity === 'CRITICAL') { (v.entity_ids || []).forEach(function (id) { critical[id] = v.ts; }); toast(v.type.replace(/_/g, ' ') + ': ' + v.summary); }
  }
  function toast(msg) { var t = el('div', 'toastItem', msg); $('toast').appendChild(t); setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 9000); }
  function counts() {
    var c = {}; Object.keys(entities).forEach(function (i) { var l = layerOf(entities[i]); c[l] = (c[l] || 0) + 1; });
    $('counts').textContent = Object.keys(entities).length + ' contacts  ' + Object.keys(c).map(function (k) { return k + ' ' + c[k]; }).join(' | ');
  }
  function upsert(e) {
    var old = entities[e.entity_id]; entities[e.entity_id] = e;
    var tr = trails[e.entity_id] = trails[e.entity_id] || [];
    if (!old || old.lat !== e.lat || old.lon !== e.lon) { tr.push([e.lat, e.lon]); if (tr.length > 60) tr.shift(); }
    if (selected === e.entity_id) renderEntity();
  }

  $('actionForm').onsubmit = function (ev) {
    ev.preventDefault(); var e = entities[selected]; if (!e) return;
    api('POST', '/api/actions', { kind: $('aKind').value, entity_id: e.entity_id, justification: $('aWhy').value }).then(function (r) {
      $('aMsg').textContent = r.ok ? 'Request ' + r.data.id + ' submitted: awaiting approval.' : (r.data.error || 'failed'); if (r.ok) $('aWhy').value = '';
    });
  };
  function loadActions() {
    api('GET', '/api/actions').then(function (r) {
      var box = $('actionList'); clear(box); if (!r.ok) return;
      if (!r.data.length) box.appendChild(el('div', 'muted', 'No action requests.'));
      var canApprove = me.roles.indexOf('COMMANDER') >= 0 || me.roles.indexOf('DUTY_OFFICER') >= 0;
      r.data.forEach(function (a) {
        var c = el('div', 'card'); c.appendChild(el('b', null, a.kind + '  [' + a.status + ']'));
        c.appendChild(el('div', 'small', 'Target ' + a.target + ' | requested by ' + a.requester + ' | approvals: ' + (a.approvals.join(', ') || 'none')));
        c.appendChild(el('div', null, a.justification));
        if (canApprove && a.status === 'PENDING') {
          var row = el('div', 'row'), ok = el('button', null, 'Approve'), no = el('button', 'danger', 'Reject');
          ok.onclick = function () { api('POST', '/api/actions/' + a.id + '/approve').then(function (x) { if (!x.ok) toast(x.data.error || 'failed'); loadActions(); }); };
          no.onclick = function () { api('POST', '/api/actions/' + a.id + '/reject', { reason: 'rejected by ' + me.user }).then(loadActions); };
          row.appendChild(ok); row.appendChild(no); c.appendChild(row);
        }
        box.appendChild(c);
      });
    });
  }
  $('askForm').onsubmit = function (ev) {
    ev.preventDefault(); var out = $('askOut'); clear(out);
    api('POST', '/api/query', { q: $('q').value }).then(function (r) {
      var d = r.data; out.appendChild(el('div', 'card', d.summary || d.error || 'error'));
      if (d.intent) out.appendChild(el('div', 'small muted', 'Interpreted as: ' + JSON.stringify(d.intent) + ' [' + (d.planner || 'rules') + ']'));
      (d.examples || []).forEach(function (x) { out.appendChild(el('div', 'small muted', 'try: ' + x)); });
      (d.results || []).slice(0, 100).forEach(function (row) {
        var c = el('div', 'card');
        if (row.severity) { out.appendChild(alertNode(row)); return; }
        if (row.group !== undefined) { c.textContent = row.group + ': ' + row.count; }
        else if (row.entity_id) { c.textContent = (row.identifiers.mmsi || row.identifiers.icao || row.entity_id) + '  ' + row.kind + '  ' + row.status + '  ' + row.lat.toFixed(3) + ',' + row.lon.toFixed(3); c.style.cursor = 'pointer'; c.onclick = function () { view.lat = row.lat; view.lon = row.lon; if (entities[row.entity_id]) select(row.entity_id); }; }
        else { c.textContent = fmtT(row.ts) + '  ' + row.lat.toFixed(4) + ', ' + row.lon.toFixed(4); }
        out.appendChild(c);
      });
    });
  };

  // ---------- session ----------
  function connect() {
    if (es) es.close();
    es = new EventSource('/api/stream?token=' + encodeURIComponent(token));
    es.onopen = function () { $('conn').textContent = 'live'; $('conn').className = 'pill on'; };
    es.onerror = function () { $('conn').textContent = 'reconnecting'; $('conn').className = 'pill off'; };
    es.addEventListener('track', function (m) { upsert(JSON.parse(m.data)); counts(); });
    es.addEventListener('event', function (m) { addEvent(JSON.parse(m.data)); });
    es.addEventListener('action', function () { if (!$('tab-actions').classList.contains('hidden')) loadActions(); });
  }
  function boot() {
    api('GET', '/api/state').then(function (r) {
      if (!r.ok) { logout(); return; }
      var s = r.data; me = s.me; clockOffset = s.now - Date.now() / 1000; zones = s.zones; entities = {}; trails = {}; events = s.events || [];
      s.entities.forEach(upsert); counts(); renderAlerts(); fit();
      $('who').textContent = me.user + ' | ' + me.roles.join(',') + ' | clearance ' + me.clearance + ' | scope ' + (me.units.join(',') || 'none');
      $('login').classList.add('hidden'); connect(); loadIntLayers(); resize();
    });
  }
  function logout() { if (token) api('POST', '/api/logout'); token = null; if (es) es.close(); $('login').classList.remove('hidden'); $('loginErr').textContent = ''; }
  $('logout').onclick = logout;
  $('loginForm').onsubmit = function (ev) {
    ev.preventDefault();
    api('POST', '/api/login', { username: $('u').value, password: $('p').value, totp: $('t').value }).then(function (r) {
      if (!r.ok) { $('loginErr').textContent = 'Sign-in failed.'; return; }
      token = r.data.token; $('p').value = ''; $('t').value = ''; boot();
    });
  };
  window.addEventListener('resize', resize); resize();
})();
