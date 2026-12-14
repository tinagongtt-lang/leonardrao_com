# stj-relay 部署（网站用户目录，无需 root 跑服务）

```bash
cd ~/leonardrao_com && git pull
cd deploy/stj-relay
npm install --omit=dev  （无 npm 则跳过，node_modules 已自带）
mkdir -p ~/.config/systemd/user
cp stj-relay.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now stj-relay
loginctl enable-linger $USER           # 登出/重启后服务仍存活（可能需要 sudo 一次）
curl http://localhost:8787/health      # {"ok":true,...}
```

外网可达需要放行 TCP 8787（这一步必须有权限）：

```bash
sudo ufw allow 8787/tcp                # 云服务器还要在安全组放行
```

客户端地址：ws://你的域名:8787/ws?room=房间名&name=名字

可选环境变量：PORT（默认 8787）、MAX_ROOM（每房人数，默认 16）、
MAX_PER_IP（每 IP 并发，默认 8）、ALLOWED_ORIGINS（Origin 白名单，逗号分隔）、RACE_SECS（比赛时长秒数，默认 180）

v2 新增比赛匹配：客户端发 {t:"q",n:2|4|8} 进大厅，人满自动开私密房 #race-N，
同步发令起跑，{t:"rp"} 上报距离，结束后 {t:"rr"} 下发排名并送回原房间。

## 零安装方案（服务器无 npm/corepack）

`node_modules/ws` 已随仓库提交，`git pull` 后直接：

```bash
mkdir -p ~/.config/systemd/user
cp stj-relay.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now stj-relay
curl http://localhost:8787/health
```
