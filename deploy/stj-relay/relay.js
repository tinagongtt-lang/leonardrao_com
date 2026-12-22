// Sha Tau Kok multiplayer relay: rooms of players exchanging state / events over WebSocket, plus race matchmaking.
//   PORT=8787 node relay.js                         plain ws://host:8787/ws
//   PORT=8443 CERT=fullchain.pem KEY=privkey.pem     wss://host:8443/ws (optional TLS)
// The relay is not authoritative: each client simulates its own car and sends ~15 state updates/s.
// Races: {t:'q', n:2|4|8} joins the waiting lobby of that size (or opens one, {n:0} cancels); when it is full the
// players move to a private room '#race-N', get a shared track seed and a synchronized start, report their
// distance with {t:'rp'}; after the clock runs out the relay ranks them ({t:'rr'}) and moves them back home.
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
const RACE_SIZES = [2, 4, 8], RACE_MS = +(process.env.RACE_SECS || 180) * 1000, RACE_LEAD = 6000, RACE_GRACE = 3000, RESULT_MS = 12000;
const MAX_MPS = 120;   // plausibility cap on reported distance: no car covers more than 120 m per second of racing
const rooms = new Map();     // name -> { peers: Map<id, peer>, events: [] }
const lobbies = new Map();   // size -> { n, members: Set<peer> }
const races = new Map();     // id -> race
const peers = new Map();     // ws -> peer
let nextId = 1, raceN = 1;
const perIp = new Map();            // ip -> live connection count
const joinHits = new Map();         // ip -> [timestamps]

const handler = (req, res) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'no-referrer');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'GET') { res.writeHead(405); return res.end(); }
  if (req.url === '/health') {
    res.writeHead(200, { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' });
    return res.end(JSON.stringify({ ok: true, rooms: [...rooms].map(([n, r]) => ({ room: n, players: r.peers.size })),
      lobbies: [...lobbies.values()].map(L => ({ size: L.n, waiting: L.members.size })), races: races.size }));
  }
  res.writeHead(404); res.end();
};
const okOrigin = req => {
  if (!ALLOWED_ORIGINS.length) return true;
  const o = req.headers.origin;
  if (!o) return true;                       // native clients send no Origin
  try { return ALLOWED_ORIGINS.includes(new URL(o).hostname.toLowerCase()); } catch { return false; }
};
// 可挂载：attach 到已有 http.Server（路径 /ws），也可独立运行（见文件底部）
// noServer 模式 + 手动按路径分发：与其它 WS 服务（如 /relay）共用端口互不干扰
function attachStjRelay(server) {
const wss = new WebSocketServer({
  noServer: true, maxPayload: MAX_MSG,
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
const log = (...a) => console.log(new Date().toISOString(), ...a);

server.on('upgrade', (req, socket, head) => {
  const path = new URL(req.url || '/', 'http://x').pathname;
  if (path !== '/ws' && !path.startsWith('/ws/')) return;   // 不是本服务的路径，交给其它监听者
  wss.handleUpgrade(req, socket, head, ws => wss.emit('connection', ws, req));
});

function joinRoom(p, rn) {
  const room = rooms.get(rn) || { peers: new Map(), events: [] };
  rooms.set(rn, room); room.peers.set(p.id, p); p.room = room; p.rn = rn; p.s = null;
  send(p.ws, { t: 'welcome', id: p.id, room: rn, peers: [...room.peers.values()].filter(o => o !== p).map(o => ({ id: o.id, name: o.name, s: o.s })), events: room.events });
  cast(room, { t: 'join', id: p.id, name: p.name }, p);
}
function leaveRoom(p) {
  const room = p.room; if (!room) return;
  room.peers.delete(p.id); cast(room, { t: 'leave', id: p.id }); p.room = null;
  if (!room.peers.size && rooms.get(p.rn) === room) rooms.delete(p.rn);   // empty room forgets its world state
}

function lobbyCast(L) { const o = { t: 'lobby', n: L.n, have: L.members.size, names: [...L.members].map(m => m.name) }; for (const m of L.members) send(m.ws, o); }
function unqueue(p) {
  const L = p.lobby; if (!L) return;
  L.members.delete(p); p.lobby = null;
  if (L.members.size) lobbyCast(L); else lobbies.delete(L.n);
}
function queue(p, n) {
  if (p.race) return;
  unqueue(p);
  if (!RACE_SIZES.includes(n)) return send(p.ws, { t: 'lobby', n: 0 });
  let L = lobbies.get(n);
  if (!L) lobbies.set(n, L = { n, members: new Set() });
  L.members.add(p); p.lobby = L; lobbyCast(L);
  log('queue', n, p.id, p.name, L.members.size);
  if (L.members.size >= n) startRace(L);
}
function startRace(L) {
  lobbies.delete(L.n);
  const id = 'race-' + raceN++, members = [...L.members].slice(0, L.n), now = Date.now();
  const race = { id, n: L.n, seed: (Math.random() * 2 ** 31) >>> 0, members, score: new Map(), t0: now + RACE_LEAD, t1: now + RACE_LEAD + RACE_MS, done: false };
  races.set(id, race);
  const players = members.map((m, i) => ({ id: m.id, name: m.name, slot: i }));
  for (const m of members) { m.lobby = null; m.race = race; m.home = m.rn; leaveRoom(m); }
  members.forEach((m, i) => { joinRoom(m, '#' + id); send(m.ws, { t: 'race', id, seed: race.seed, n: race.n, slot: i, players, startIn: RACE_LEAD, dur: RACE_MS }); });
  race.timer = setTimeout(() => finishRace(race), RACE_LEAD + RACE_MS + RACE_GRACE);
  log('race start', id, race.n, players.map(p => p.name).join(','));
}
function report(p, m) {
  const race = p.race, now = Date.now();
  if (!race || race.done || now < race.t0 || now > race.t1 + RACE_GRACE) return;
  const cap = Math.max(0, (Math.min(now, race.t1) - race.t0) / 1000) * MAX_MPS;
  const prev = race.score.get(p.id) || { d: 0, lives: 3, out: 0 };
  const d = Math.floor(Math.min(cap, Math.max(prev.d, Math.floor(+m.d) || 0)));   // distance can only grow
  const r = { d, lives: Math.max(0, Math.min(prev.lives, +m.lives | 0)), out: prev.out || (m.out ? 1 : 0) };
  race.score.set(p.id, r);
  const room = rooms.get('#' + race.id); if (room) cast(room, { t: 'rp', id: p.id, ...r }, p);
}
function finishRace(race) {
  if (race.done) return; race.done = true; clearTimeout(race.timer);
  const rank = race.members.map(m => ({ id: m.id, name: m.name, d: race.score.get(m.id)?.d || 0, out: race.score.get(m.id)?.out || 0, left: !peers.has(m.ws) }))
    .sort((a, b) => b.d - a.d || a.id - b.id).map((r, i) => ({ ...r, place: i + 1 }));
  const room = rooms.get('#' + race.id); if (room) cast(room, { t: 'rr', id: race.id, rank });
  log('race end', race.id, rank.map(r => `${r.place}.${r.name}:${r.d}`).join(' '));
  setTimeout(() => {
    for (const m of race.members) if (m.race === race) { m.race = null; if (peers.has(m.ws)) { leaveRoom(m); joinRoom(m, m.home || 'main'); } }
    races.delete(race.id);
  }, RESULT_MS);
}

wss.on('connection', (ws, req) => {
  const ip = req.socket.remoteAddress;
  if ((perIp.get(ip) || 0) >= MAX_PER_IP) return ws.close(4004, 'too many connections from this ip');
  perIp.set(ip, (perIp.get(ip) || 0) + 1);
  const q = new URL(req.url, 'http://x').searchParams;
  const rn = clean(q.get('room'), 32).replace(/^#+/, '') || 'main';
  if (!rooms.has(rn) && rooms.size >= MAX_ROOMS) { perIp.set(ip, perIp.get(ip) - 1); return ws.close(4003, 'too many rooms'); }
  if ((rooms.get(rn)?.peers.size || 0) >= MAX_ROOM) { perIp.set(ip, perIp.get(ip) - 1); return ws.close(4001, 'room full'); }
  const p = { id: nextId++, ws, name: clean(q.get('name'), 20) || '玩家', s: null, n: 0, t0: Date.now(), room: null, rn, lobby: null, race: null };
  peers.set(ws, p);
  joinRoom(p, rn);
  log('join', rn, p.id, p.name, req.socket.remoteAddress, p.room.peers.size);

  ws.on('pong', () => { p.miss = 0; });
  ws.on('message', raw => {
    const now = Date.now(); p.last = now; p.miss = 0;
    if (now - p.t0 > 1000) { p.t0 = now; p.n = 0; }
    if (++p.n > MAX_RATE) return;
    let m; try { m = JSON.parse(raw); } catch { return; }
    if (!m || typeof m !== 'object' || Array.isArray(m) || !p.room) return;
    const room = p.room;
    if (m.t === 's' && Array.isArray(m.s) && m.s.length <= 24 && m.s.every(v => typeof v === 'number' && isFinite(v))) { p.s = m.s; cast(room, { t: 's', id: p.id, s: m.s }, p); }
    else if (m.t === 'e' && m.e && typeof m.e === 'object') {
      const e = { ...m.e, from: p.id };
      if (m.keep === true) { room.events.push(e); if (room.events.length > KEEP_EVENTS) room.events.shift(); }   // replayed to late joiners (e.g. collapsed buildings)
      cast(room, { t: 'e', id: p.id, e }, p);
    }
    else if (m.t === 'c') { const text = clean(m.m, 200); if (text) cast(room, { t: 'c', id: p.id, name: p.name, m: text }); }
    else if (m.t === 'n') { const nm = clean(m.name, 20); if (nm) { p.name = nm; cast(room, { t: 'n', id: p.id, name: p.name }); if (p.lobby) lobbyCast(p.lobby); } }
    else if (m.t === 'q') queue(p, +m.n);
    else if (m.t === 'rp') report(p, m);
  });
  ws.on('close', () => {
    perIp.set(ip, (perIp.get(ip) || 1) - 1);
    peers.delete(ws); unqueue(p); leaveRoom(p);
    log('leave', p.rn, p.id, p.name);
    const race = p.race;
    if (race && !race.done && race.members.every(m => !peers.has(m.ws))) finishRace(race);
  });
});
setInterval(() => { for (const [ws, p] of peers) { if ((p.miss = (p.miss || 0) + 1) > 4 || Date.now() - (p.last || p.t0) > 120000) { ws.terminate(); continue; } ws.ping(); } }, 10000);
// prune joinHits so it can't grow unboundedly
setInterval(() => { const now = Date.now(); for (const [ip, hits] of joinHits) { const live = hits.filter(t => now - t < JOIN_WINDOW); if (live.length) joinHits.set(ip, live); else joinHits.delete(ip); } }, 60000).unref();
return wss;
}
module.exports = { attachStjRelay };

// 独立运行：node relay.js
if (require.main === module) {
  const server = process.env.CERT
    ? https.createServer({ cert: fs.readFileSync(process.env.CERT), key: fs.readFileSync(process.env.KEY) }, handler)
    : http.createServer(handler);
  attachStjRelay(server);
  server.listen(PORT, HOST, () => log(`stj relay on ${process.env.CERT ? 'wss' : 'ws'}://${HOST}:${PORT}/ws`));
}
