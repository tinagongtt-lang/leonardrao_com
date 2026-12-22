# 流光回路 LUMEN · 联机中转服务器

零依赖单文件 WebSocket 中转程序，需要 Node.js 18 及以上。

## 直接运行

```bash
PORT=8080 HOST=127.0.0.1 node relay.mjs
# 健康检查：curl http://127.0.0.1:8080/health
```

默认监听 `127.0.0.1`，避免直接暴露到公网。如需对外访问，请通过 Nginx/Apache 反向代理并启用 HTTPS/WSS。

## WebSocket 路径

只接受 `/relay` 路径（或 `/relay/` 开头），其它路径返回 404。

## Nginx 反向代理（网站同域 /relay）

```nginx
location /relay {
  proxy_pass http://127.0.0.1:8080;
  proxy_http_version 1.1;
  proxy_set_header Upgrade $http_upgrade;
  proxy_set_header Connection "upgrade";
  proxy_set_header Host $host;
  proxy_read_timeout 3600s;
}
```

网页版（dist 目录）通过 HTTPS 访问时，游戏「联机大厅」默认地址自动为 `wss://你的域名/relay`；
如果中转在其它域名或端口，在联机大厅里填写完整 `ws://` 或 `wss://` 地址即可。

## 挂到已有 Node 网站后端

```js
import { attachRelay } from './relay.mjs';
attachRelay(httpServer, { path: '/relay' }); // 客户端连接 ws(s)://你的域名/relay
```

## 常驻运行示例（systemd）

```ini
[Unit]
Description=Lumen 3D Logic Relay
After=network.target

[Service]
ExecStart=/usr/bin/node /opt/lumen-relay/relay.mjs
Environment=PORT=8080
Environment=HOST=127.0.0.1
Restart=always

[Install]
WantedBy=multi-user.target
```
