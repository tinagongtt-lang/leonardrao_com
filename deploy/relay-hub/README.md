# 统一联机中转 relay-hub（Crazy-Stj + Lumen 3D Logic 共用 8787 端口）

一个 HTTP server 三个路径：

| 路径      | 服务                          | 客户端地址                          |
|-----------|-------------------------------|-------------------------------------|
| `/ws`     | 沙头角房间/比赛（stj-relay）  | `ws://域名:8787/ws?room=x&name=y`   |
| `/relay`  | 流光回路房间（lumen-relay）   | `ws(s)://域名:8787/relay`           |
| `/health` | 状态汇总                      | `curl /health`                      |

stj-relay 已重构为可挂载模块（`attachStjRelay`），`noServer` 模式按路径
分发，与 lumen `attachRelay` 共存互不干扰；两个服务单独运行也照常工作。

## 部署（替换原 stj-relay 服务）

```bash
cd ~/leonardrao_com && git pull
mkdir -p ~/.config/systemd/user
cp deploy/relay-hub/relay-hub.service ~/.config/systemd/user/
# 停掉旧的独立服务，避免端口冲突
systemctl --user disable --now stj-relay lumen-relay 2>/dev/null
systemctl --user daemon-reload
systemctl --user enable --now relay-hub
loginctl enable-linger $USER
curl http://localhost:8787/health
```

端口 8787 已在防火墙放行过，无需再动。客户端：
- Crazy-Stj：`ws://leonardrao.com:8787/ws?room=房间名&name=名字`
- Lumen 联机大厅：`ws://leonardrao.com:8787/relay`（明文 ws；要 wss 就走 nginx 反代 `/relay`，见 deploy/lumen-relay/README.md）

环境变量：`PORT`（默认 8787）、`HOST`（默认 0.0.0.0）。
日志：`journalctl --user -u relay-hub -f`
