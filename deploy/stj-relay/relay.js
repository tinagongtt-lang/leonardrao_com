// Sha Tau Kok multiplayer relay: rooms of players exchanging state / events over WebSocket.
//   PORT=8787 node relay.js                         plain ws://host:8787/ws
//   PORT=8443 CERT=fullchain.pem KEY=privkey.pem     wss://host:8443/ws (optional TLS)
// Hardened build: per-IP connection + join rate limits, optional Origin allowlist, security headers.
'use strict';
const fs = require('fs'), http = require('http'), https = require('https');
const { WebSocketServer } = require('ws');

const PORT = +(process.env.PORT || 8787), HOST = process.env.HOST || '0.0.0.0';
const MAX_ROOM = +(process.env.MAX_ROOM || 16), MAX_ROOMS = 64, MAX_MSG = 4096, MAX_RATE = 40, KEEP_EVENTS = 400;
const MAX_CONN = +(process.env.MAX_CONN || 2000);          // global connection ceiling
const MAX_PER_IP = +(process.env.MAX_PER_IP || 8);         // concurrent connections per IP
const JOIN_RATE = +(process.env.JOIN_RATE || 10);          // new connections per IP per window
const JOIN_WINDOW = +(process.env.JOIN_WINDOW || 10000);   // window ms
// Comma-separated allowed Origin hostnames (e.g. "leonardrao.com"). Empty = allow all (game clients w/o Origin).
const ALLOWED_ORIGINS = (process.env.ALLOWED_ORIGINS || '').split(',').map(s => s.trim().toLowerCase()).filter(Boolean);

const rooms = new Map();   // name -> { peers: Map<id, peer>, events: [] }
let nextId = 1;
const perIp = new Map();            // ip -> live connection count
const joinHits = new Map();         // ip -> [timestamps]

const handler = (req, res) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'no-referrer');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'GET') { res.writeHead(405); return res.end(); }
  if (req.url === '/health') {
    res.writeHead(200, { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' });
    return res.end(JSON.stringify({ ok: true, rooms: [...rooms].map(([n, r]) => ({ room: n, players: r.peers.size })) }));
  }
  res.writeHead(404); res.end();
};
const server = process.env.CERT
  ? https.createServer({ cert: fs.readFileSync(process.env.CERT), key: fs.readFileSync(process.env.KEY) }, handler)
  : http.createServer(handler);

const okOrigin = req => {
  if (!ALLOWED_ORIGINS.length) return true;
  const o = req.headers.origin;
  if (!o) return true;                       // native clients send no Origin
  try { return ALLOWED_ORIGINS.includes(new URL(o).hostname.toLowerCase()); } catch { return false; }
};
const wss = new WebSocketServer({
  server, path: '/ws', maxPayload: MAX_MSG,
  verifyClient: ({ req }, cb) => {
    const ip = req.socket.remoteAddress;
    if (!okOrigin(req)) return cb(false, 403, 'origin denied');
    if (wss.clients.size >= MAX_CONN) return cb(false, 503, 'server full');
    const now = Date.now(), hits = (joinHits.get(ip) || []).filter(t => now - t < JOIN_WINDOW);
    if (hits.length >= JOIN_RATE) return cb(false, 429, 'join rate limited');
    hits.push(now); joinHits.set(ip, hits);
    cb(true);
  },
});

const clean = (s, n) => String(s || '').replace(/[\u0000-\u001f<>]/g, '').trim().slice(0, n);
const send = (ws, o) => { if (ws.readyState === 1) ws.send(typeof o === 'string' ? o : JSON.stringify(o)); };
const cast = (room, o, except) => { const s = JSON.stringify(o); for (const p of room.peers.values()) if (p !== except) send(p.ws, s); };

wss.on('connection', (ws, req) => {
  const ip = req.socket.remoteAddress;
  if ((perIp.get(ip) || 0) >= MAX_PER_IP) return ws.close(4004, 'too many connections from this ip');
  perIp.set(ip, (perIp.get(ip) || 0) + 1);

  const q = new URL(req.url, 'http://x').searchParams;
  const rn = clean(q.get('room'), 32) || 'main';
  if (!rooms.has(rn) && rooms.size >= MAX_ROOMS) { perIp.set(ip, perIp.get(ip) - 1); return ws.close(4003, 'too many rooms'); }
  const room = rooms.get(rn) || { peers: new Map(), events: [] };
  if (room.peers.size >= MAX_ROOM) { perIp.set(ip, perIp.get(ip) - 1); return ws.close(4001, 'room full'); }
  rooms.set(rn, room);
  const p = { id: nextId++, ws, name: clean(q.get('name'), 20) || '玩家', s: null, alive: true, n: 0, t0: Date.now() };
  room.peers.set(p.id, p);
  send(ws, { t: 'welcome', id: p.id, room: rn, peers: [...room.peers.values()].filter(o => o !== p).map(o => ({ id: o.id, name: o.name, s: o.s })), events: room.events });
  cast(room, { t: 'join', id: p.id, name: p.name }, p);
  console.log(new Date().toISOString(), 'join', rn, p.id, p.name, ip, room.peers.size);

  ws.on('pong', () => { p.miss = 0; });
  ws.on('message', raw => {
    const now = Date.now(); p.last = now; p.miss = 0;
    if (now - p.t0 > 1000) { p.t0 = now; p.n = 0; }
    if (++p.n > MAX_RATE) return;
    let m; try { m = JSON.parse(raw); } catch { return; }
    if (!m || typeof m !== 'object' || Array.isArray(m)) return;
    if (m.t === 's' && Array.isArray(m.s) && m.s.length <= 24 && m.s.every(v => typeof v === 'number' && isFinite(v))) { p.s = m.s; cast(room, { t: 's', id: p.id, s: m.s }, p); }
    else if (m.t === 'e' && m.e && typeof m.e === 'object' && !Array.isArray(m.e)) {
      const e = { ...m.e, from: p.id };
      if (m.keep === true) { room.events.push(e); if (room.events.length > KEEP_EVENTS) room.events.shift(); }   // replayed to late joiners (e.g. collapsed buildings)
      cast(room, { t: 'e', id: p.id, e }, p);
    }
    else if (m.t === 'c') { const text = clean(m.m, 200); if (text) cast(room, { t: 'c', id: p.id, name: p.name, m: text }); }
    else if (m.t === 'n') { const nm = clean(m.name, 20); if (nm) { p.name = nm; cast(room, { t: 'n', id: p.id, name: p.name }); } }
  });
  ws.on('close', () => {
    perIp.set(ip, (perIp.get(ip) || 1) - 1);
    room.peers.delete(p.id); cast(room, { t: 'leave', id: p.id });
    console.log(new Date().toISOString(), 'leave', rn, p.id, p.name, room.peers.size);
    if (!room.peers.size) rooms.delete(rn);   // empty room forgets its world state
  });
});
setInterval(() => {
  for (const ws of wss.clients) {
    const p = [...rooms.values()].flatMap(r => [...r.peers.values()]).find(o => o.ws === ws);
    if (p && ((p.miss = (p.miss || 0) + 1) > 4 || Date.now() - (p.last || p.t0) > 120000)) { ws.terminate(); continue; }
    ws.ping();
  }
}, 10000);
// prune joinHits so it can't grow unboundedly
setInterval(() => { const now = Date.now(); for (const [ip, hits] of joinHits) { const live = hits.filter(t => now - t < JOIN_WINDOW); if (live.length) joinHits.set(ip, live); else joinHits.delete(ip); } }, 60000).unref();
server.listen(PORT, HOST, () => console.log(`stj relay on ${process.env.CERT ? 'wss' : 'ws'}://${HOST}:${PORT}/ws`));
