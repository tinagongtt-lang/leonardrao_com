#!/usr/bin/env node
/**
 * 流光回路 LUMEN · 联机中转服务器（零依赖，Node.js >= 18）
 *
 * 作用：房间管理 + 消息转发。不运行游戏逻辑，不保存电路数据。
 * 每个房间第一位玩家是房主，客户端之间通过本服务转发快照 / 操作请求 / 玩家位置。
 *
 * 运行：
 *   node relay.mjs                 # 默认监听 0.0.0.0:8080
 *   PORT=9000 node relay.mjs       # 指定端口
 *
 * 部署到已有 Node 网站（复用同一个 HTTP 服务器）：
 *   import { attachRelay } from './relay.mjs';
 *   attachRelay(httpServer);       // 客户端连接 ws(s)://你的域名/relay 即可
 *
 * 也可用 Nginx 反向代理：把 /relay 转发到本进程的 8080 端口并开启 WebSocket Upgrade。
 */

import http from 'node:http';
import crypto from 'node:crypto';
import { pathToFileURL } from 'node:url';

const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
const MAX_MESSAGE_BYTES = 4 * 1024 * 1024;
const MAX_PLAYERS_PER_ROOM = 16;
const MAX_ROOMS = 5000;
// 加固：全局/每 IP 并发上限（可用环境变量调整）
const MAX_CONN = +(process.env.MAX_CONN || 1000);
const MAX_PER_IP = +(process.env.MAX_PER_IP || 16);
const ipConns = new Map();
const ROOM_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
const ROOM_CODE_LENGTH = 4;
const PLAYER_COLORS = ['#5eead4', '#7dd3fc', '#ffc857', '#fb7185', '#a78bfa', '#34d399', '#f472b6', '#60a5fa'];
const HEARTBEAT_MS = 30000;

function sendFrame(socket, opcode, payload) {
  if (socket.destroyed || !socket.writable) return;
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  try {
    socket.write(Buffer.concat([header, payload]));
  } catch {
    /* socket may be gone */
  }
}

function encodeTextFrame(jsonString) {
  return sendFrameBuffer(0x1, Buffer.from(jsonString, 'utf8'));
}

function sendFrameBuffer(opcode, payload) {
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

/** 升级后的单个 WebSocket 连接：支持文本帧、分片、ping/pong、close。 */
function createConnection(socket, onText, onClose) {
  let buffer = Buffer.alloc(0);
  let fragments = [];
  let fragmentOpcode = 0;
  let fragmentBytes = 0;
  let closed = false;
  let alive = true;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    onClose();
  };

  const closeWith = (code = 1000, reason = '') => {
    if (closed) return;
    const reasonBuf = Buffer.from(reason, 'utf8');
    const payload = Buffer.alloc(2 + reasonBuf.length);
    payload.writeUInt16BE(code, 0);
    reasonBuf.copy(payload, 2);
    sendFrame(socket, 0x8, payload);
    try {
      socket.end();
    } catch {
      /* ignore */
    }
    cleanup();
  };

  function handleFrame(opcode, fin, payload) {
    if (opcode === 0x8) {
      closeWith(1000);
      return;
    }
    if (opcode === 0x9) {
      sendFrame(socket, 0xa, payload);
      return;
    }
    if (opcode === 0xa) {
      alive = true;
      return;
    }
    if (opcode === 0x1 || opcode === 0x2) {
      if (opcode === 0x2) {
        closeWith(1003, 'text only');
        return;
      }
      if (fin) {
        onText(payload.toString('utf8'));
      } else {
        fragments = [payload];
        fragmentOpcode = opcode;
        fragmentBytes = payload.length;
      }
      return;
    }
    if (opcode === 0x0) {
      if (!fragmentOpcode) {
        closeWith(1002, 'unexpected continuation');
        return;
      }
      fragmentBytes += payload.length;
      if (fragmentBytes > MAX_MESSAGE_BYTES) {
        closeWith(1009, 'message too big');
        return;
      }
      fragments.push(payload);
      if (fin) {
        const full = Buffer.concat(fragments);
        fragments = [];
        fragmentBytes = 0;
        const op = fragmentOpcode;
        fragmentOpcode = 0;
        if (op === 0x1) onText(full.toString('utf8'));
      }
    }
  }

  const parse = () => {
    while (!closed) {
      if (buffer.length < 2) return;
      const b0 = buffer[0];
      const b1 = buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let len = b1 & 0x7f;
      let offset = 2;
      if (len === 126) {
        if (buffer.length < 4) return;
        len = buffer.readUInt16BE(2);
        offset = 4;
      } else if (len === 127) {
        if (buffer.length < 10) return;
        const big = buffer.readBigUInt64BE(2);
        if (big > BigInt(MAX_MESSAGE_BYTES)) {
          closeWith(1009, 'message too big');
          return;
        }
        len = Number(big);
        offset = 10;
      }
      if (len > MAX_MESSAGE_BYTES) {
        closeWith(1009, 'message too big');
        return;
      }
      if (!masked) {
        closeWith(1002, 'client frames must be masked');
        return;
      }
      if (buffer.length < offset + 4 + len) return;
      const mask = buffer.subarray(offset, offset + 4);
      const raw = buffer.subarray(offset + 4, offset + 4 + len);
      const payload = Buffer.allocUnsafe(len);
      for (let i = 0; i < len; i++) payload[i] = raw[i] ^ mask[i & 3];
      buffer = buffer.subarray(offset + 4 + len);
      handleFrame(opcode, fin, payload);
    }
  };

  socket.on('data', (chunk) => {
    if (closed) return;
    buffer = buffer.length === 0 ? chunk : Buffer.concat([buffer, chunk]);
    if (buffer.length > MAX_MESSAGE_BYTES + 64) {
      closeWith(1009, 'message too big');
      return;
    }
    parse();
  });
  socket.on('error', cleanup);
  socket.on('close', cleanup);
  socket.on('end', cleanup);

  return {
    sendJson(obj) {
      if (closed) return;
      const buf = encodeTextFrame(JSON.stringify(obj));
      if (socket.destroyed || !socket.writable) return;
      try {
        socket.write(buf);
      } catch {
        /* ignore */
      }
    },
    ping() {
      if (closed) return false;
      if (!alive) return false;
      alive = false;
      sendFrame(socket, 0x9, Buffer.alloc(0));
      return true;
    },
    close: closeWith,
    get closed() {
      return closed;
    },
  };
}

function sanitizeName(raw) {
  const s = String(raw ?? '').replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 12);
  return s || '玩家';
}

function makeRoomCode(rooms) {
  for (let attempt = 0; attempt < 40; attempt++) {
    let code = '';
    const bytes = crypto.randomBytes(ROOM_CODE_LENGTH);
    for (let i = 0; i < ROOM_CODE_LENGTH; i++) code += ROOM_CODE_ALPHABET[bytes[i] % ROOM_CODE_ALPHABET.length];
    if (!rooms.has(code)) return code;
  }
  return `R${Date.now().toString(36).toUpperCase().slice(-5)}`;
}

/**
 * 创建中转核心：管理房间、玩家、定向广播。
 * 可独立使用，也可被 attachRelay 挂到已有 http.Server 上。
 */
export function createRelayCore() {
  /** @type {Map<string, {code:string, hostId:string, clients:Map<string, {id:string,name:string,color:string,conn:any,room:string}>}>} */
  const rooms = new Map();

  function playerList(room) {
    return [...room.clients.values()].map((c) => ({ id: c.id, name: c.name, color: c.color }));
  }

  function broadcastPeers(room) {
    const payload = { type: 'peers', hostId: room.hostId, players: playerList(room) };
    for (const c of room.clients.values()) c.conn.sendJson(payload);
  }

  function broadcastRaw(room, exceptId, buf) {
    for (const c of room.clients.values()) {
      if (c.id === exceptId) continue;
      if (c.conn.closed) continue;
      try {
        c.conn.writeRaw(buf);
      } catch {
        /* ignore */
      }
    }
  }

  function leaveRoom(client) {
    if (!client.room) return;
    const room = rooms.get(client.room);
    client.room = '';
    if (!room) return;
    room.clients.delete(client.id);
    if (room.clients.size === 0) {
      rooms.delete(room.code);
      return;
    }
    if (room.hostId === client.id) {
      room.hostId = room.clients.keys().next().value;
    }
    broadcastPeers(room);
  }

  function pickColor(room) {
    const used = new Set([...room.clients.values()].map((c) => c.color));
    return PLAYER_COLORS.find((c) => !used.has(c)) || PLAYER_COLORS[room.clients.size % PLAYER_COLORS.length];
  }

  function makePlayerId(room) {
    for (let i = 0; i < 20; i++) {
      const id = `p${crypto.randomBytes(3).toString('hex')}`;
      if (!room.clients.has(id)) return id;
    }
    return `p${Date.now().toString(36)}`;
  }

  function handleCreate(client, msg) {
    leaveRoom(client);
    if (rooms.size >= MAX_ROOMS) {
      client.conn.sendJson({ type: 'error', code: 'server_busy', message: '中转服务器房间已满，请稍后再试' });
      return;
    }
    const code = makeRoomCode(rooms);
    const room = { code, hostId: '', clients: new Map() };
    rooms.set(code, room);
    client.name = sanitizeName(msg.name);
    client.color = PLAYER_COLORS[0];
    client.id = makePlayerId(room);
    client.room = code;
    room.hostId = client.id;
    room.clients.set(client.id, client);
    client.conn.sendJson({
      type: 'joined',
      room: code,
      selfId: client.id,
      hostId: room.hostId,
      players: playerList(room),
    });
  }

  function handleJoin(client, msg) {
    const roomCode = String(msg.room ?? '').trim().toUpperCase().slice(0, 16);
    const room = rooms.get(roomCode);
    if (!room) {
      client.conn.sendJson({ type: 'error', code: 'room_not_found', message: '房间不存在，请检查房间码' });
      return;
    }
    if (room.clients.size >= MAX_PLAYERS_PER_ROOM) {
      client.conn.sendJson({ type: 'error', code: 'room_full', message: '房间人数已满（最多 16 人）' });
      return;
    }
    leaveRoom(client);
    client.name = sanitizeName(msg.name);
    client.color = pickColor(room);
    client.id = makePlayerId(room);
    client.room = roomCode;
    room.clients.set(client.id, client);
    client.conn.sendJson({
      type: 'joined',
      room: roomCode,
      selfId: client.id,
      hostId: room.hostId,
      players: playerList(room),
    });
    broadcastPeers(room);
  }

  function handleSignal(client, msg) {
    if (!client.room) return;
    const room = rooms.get(client.room);
    if (!room) return;
    if (msg.data === undefined) return;
    const frame = encodeTextFrame(JSON.stringify({ type: 'signal', from: client.id, data: msg.data }));
    broadcastRaw(room, client.id, frame);
  }

  function handleMessage(client, raw) {
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    if (!msg || typeof msg !== 'object') return;
    switch (msg.type) {
      case 'create':
        handleCreate(client, msg);
        break;
      case 'join':
        handleJoin(client, msg);
        break;
      case 'leave':
        leaveRoom(client);
        break;
      case 'signal':
        handleSignal(client, msg);
        break;
      case 'ping':
        client.conn.sendJson({ type: 'pong' });
        break;
      default:
        break;
    }
  }

  function createClient(conn) {
    const client = { id: '', name: '', color: '', room: '', conn };
    conn.onText = (text) => handleMessage(client, text);
    conn.onClose = () => leaveRoom(client);
    return client;
  }

  function handleUpgrade(req, socket) {
    const key = req.headers['sec-websocket-key'];
    const upgradeHeader = String(req.headers.upgrade || '').toLowerCase();
    if (upgradeHeader !== 'websocket' || !key) {
      socket.write('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
      socket.destroy();
      return;
    }
    const ip = req.socket.remoteAddress || '';
    const live = ipConns.get(ip) || 0;
    if (live >= MAX_PER_IP || activeClients.size >= MAX_CONN) {
      socket.write(`HTTP/1.1 ${live >= MAX_PER_IP ? 429 : 503} Too Many\r\nConnection: close\r\nRetry-After: 5\r\n\r\n`);
      socket.destroy();
      return;
    }
    ipConns.set(ip, live + 1);
    const accept = crypto.createHash('sha1').update(key + WS_GUID).digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n' +
        'Upgrade: websocket\r\n' +
        'Connection: Upgrade\r\n' +
        `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );
    socket.setNoDelay(true);
    let onTextCb = null;
    let onCloseCb = null;
    const conn = createConnection(
      socket,
      (text) => onTextCb?.(text),
      () => {
        ipConns.set(ip, Math.max(0, (ipConns.get(ip) || 1) - 1));
        for (const c of activeClients) {
          if (c.conn === conn) {
            activeClients.delete(c);
            break;
          }
        }
        onCloseCb?.();
      },
    );
    const rawConn = {
      sendJson: conn.sendJson,
      writeRaw(buf) {
        if (conn.closed || socket.destroyed || !socket.writable) return;
        try {
          socket.write(buf);
        } catch {
          /* ignore */
        }
      },
      ping: conn.ping,
      close: conn.close,
      get closed() {
        return conn.closed;
      },
      set onText(fn) {
        onTextCb = fn;
      },
      set onClose(fn) {
        onCloseCb = fn;
      },
    };
    const client = createClient(rawConn);
    activeClients.add(client);
  }

  const activeClients = new Set();

  const heartbeat = setInterval(() => {
    for (const client of activeClients) {
      if (!client.conn.ping()) {
        try {
          client.conn.close(1001, 'heartbeat timeout');
        } catch {
          /* ignore */
        }
      }
    }
  }, HEARTBEAT_MS);
  if (typeof heartbeat.unref === 'function') heartbeat.unref();

  function stats() {
    let players = 0;
    for (const room of rooms.values()) players += room.clients.size;
    return { rooms: rooms.size, players };
  }

  return { rooms, handleUpgrade, stats, broadcastPeers, leaveRoom, dispose: () => clearInterval(heartbeat) };
}

/** 把联机中转挂载到已有的 Node http.Server 上（适合部署在自己的网站后端）。 */
export function attachRelay(httpServer, options = {}) {
  const core = createRelayCore();
  const basePath = typeof options.path === 'string' ? options.path.replace(/\/+$/, '') : '';
  httpServer.on('upgrade', (req, socket, head) => {
    try {
      const pathname = new URL(req.url || '/', 'http://localhost').pathname;
      if (basePath && pathname !== basePath && !pathname.startsWith(`${basePath}/`)) return;
      core.handleUpgrade(req, socket);
      if (head && head.length > 0) socket.unshift(head);
    } catch {
      try {
        socket.destroy();
      } catch {
        /* ignore */
      }
    }
  });
  return core;
}

/** 独立启动：node relay.mjs */
export function startRelayServer(options = {}) {
  const port = Number(options.port ?? process.env.PORT ?? 8080);
  const host = options.host ?? process.env.HOST ?? '127.0.0.1';
  const core = createRelayCore();

  const server = http.createServer((req, res) => {
    const url = new URL(req.url || '/', 'http://localhost');
    if (req.method === 'GET' && (url.pathname === '/' || url.pathname === '/health' || url.pathname === '/stats')) {
      const body = JSON.stringify({
        ok: true,
        service: 'lumen-relay',
        version: 1,
        ...core.stats(),
        websocket: '连接 /relay 路径',
      });
      res.writeHead(200, {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
      });
      res.end(body);
      return;
    }
    res.writeHead(426, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: false, error: 'WebSocket endpoint. Connect with ws:// or wss://' }));
  });

  server.on('upgrade', (req, socket, head) => {
    try {
      const pathname = new URL(req.url || '/', 'http://localhost').pathname;
      if (pathname !== '/relay' && !pathname.startsWith('/relay/')) {
        socket.write('HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n');
        socket.destroy();
        return;
      }
      core.handleUpgrade(req, socket);
      if (head && head.length > 0) socket.unshift(head);
    } catch {
      try {
        socket.destroy();
      } catch {
        /* ignore */
      }
    }
  });

  server.listen(port, host, () => {
    console.log(`[lumen-relay] 联机中转服务器已启动：http://${host}:${port}/  (WebSocket 路径 /relay)`);
    console.log('[lumen-relay] 客户端在游戏「联机大厅」填入 ws://主机:端口/relay 或 wss://你的域名/relay');
  });

  const shutdown = () => {
    core.dispose();
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 1500).unref();
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);
  return { server, core, shutdown };
}

const isDirectRun = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (isDirectRun) {
  startRelayServer();
}
