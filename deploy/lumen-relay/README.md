# Lumen 3D Logic 联机中转（用户目录部署）

零依赖单文件 `relay.mjs`（已加固：每 IP ≤16 并发、全局 ≤1000，可用
`MAX_PER_IP`/`MAX_CONN` 环境变量调整）。默认只听 `127.0.0.1:8080`，
公网经 nginx `/relay` 反代 + HTTPS/WSS。

## 部署（服务器 leonard 用户，无需 root 跑服务）

```bash
cd ~/leonardrao_com && git pull
mkdir -p ~/.config/systemd/user
cp deploy/lumen-relay/lumen-relay.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now lumen-relay
loginctl enable-linger $USER        # 登出/重启后仍存活
curl http://127.0.0.1:8080/health   # {"ok":true,...,"websocket":"连接 /relay 路径"}
```

## nginx 反代（需要一次 sudo/root 配置）

在站点 server 块里加：

```nginx
location /relay {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_read_timeout 3600s;
}
```

`nginx -t && systemctl reload nginx` 后，客户端在联机大厅填
`wss://leonardrao.com/relay` 即可（网页版默认自动用本站域名）。

日志：`journalctl --user -u lumen-relay -f`
