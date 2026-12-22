#!/usr/bin/env node
/**
 * 统一联机中转（Crazy-Stj + Lumen 3D Logic 共用一个端口）
 *   /ws     → 沙头角多人房间/比赛（stj-relay）
 *   /relay  → 流光回路房间转发（lumen-relay）
 *   /health → 两个服务的状态汇总
 *
 *   PORT=8787 HOST=0.0.0.0 node relay-hub.mjs
 *   默认只听 127.0.0.1；对外暴露请经 nginx 反代或 HOST=0.0.0.0 + 防火墙放行。
 */
import http from 'node:http';
import { createRequire } from 'node:module';
import { attachRelay } from '../lumen-relay/relay.mjs';

const require = createRequire(import.meta.url);
const { attachStjRelay } = require('../stj-relay/relay.js');

const PORT = +(process.env.PORT || 8787), HOST = process.env.HOST || '0.0.0.0';

const server = http.createServer((req, res) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Cache-Control', 'no-store');
  const url = new URL(req.url || '/', 'http://localhost');
  if (req.method === 'GET' && url.pathname === '/health') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({
      ok: true,
      stj: { ws: '/ws' },
      lumen: lumenCore.stats(),
    }));
    return;
  }
  res.writeHead(404); res.end();
});

const lumenCore = attachRelay(server, { path: '/relay' });
attachStjRelay(server);   // ws://…/ws?room=…&name=…

server.listen(PORT, HOST, () => {
  console.log(`[relay-hub] stj ws + lumen relay on ${HOST}:${PORT}  (/ws  /relay  /health)`);
});

const shutdown = () => { server.close(() => process.exit(0)); setTimeout(() => process.exit(0), 1500).unref(); };
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
