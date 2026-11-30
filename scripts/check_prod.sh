#!/usr/bin/env bash
# 生产环境健康检查 — 在仓库根目录执行: bash scripts/check_prod.sh
set -u
cd "$(dirname "$0")/.."

PASS=0; FAIL=0; WARN=0
ok()   { echo "  ✅ $1"; PASS=$((PASS+1)); }
fail() { echo "  ❌ $1"; FAIL=$((FAIL+1)); }
warn() { echo "  ⚠️  $1"; WARN=$((WARN+1)); }
sec()  { echo; echo "== $1 =="; }

PY=".venv/bin/python"
[ -x "$PY" ] || PY="venv/bin/python"

sec "Git / 代码新鲜度"
git fetch -q origin 2>/dev/null
LOCAL=$(git rev-parse HEAD 2>/dev/null)
REMOTE=$(git rev-parse origin/main 2>/dev/null)
if [ "$LOCAL" = "$REMOTE" ]; then ok "代码已是最新 ($(git rev-parse --short HEAD))"; else fail "与 origin/main 不一致 (local ${LOCAL:0:7} vs remote ${REMOTE:0:7}) → git pull"; fi
[ -z "$(git status --porcelain)" ] && ok "工作区干净" || warn "有未提交改动 → git status"

sec "Python / 依赖"
if [ -x "$PY" ]; then
  V=$($PY -V 2>&1)
  echo "$V" | grep -q '3\.12' && ok "$PY 是 $V" || fail "venv 的 Python 是 $V（预期 3.12.x）→ 检查 venv 软链"
  $PY -c "import django" 2>/dev/null && ok "django 导入正常 ($($PY -c 'import django;print(django.__version__)' 2>/dev/null))" || fail "无法 import django → 重建 venv"
else
  fail "$PY 不存在（venv 缺失）"
fi

env_get() { grep -m1 "^$1=" .env 2>/dev/null | cut -d= -f2- | tr -d '"'"'" ; }

sec ".env / 敏感配置"
if [ -f .env ]; then
  DEBUG_V=$(env_get DEBUG); SECRET_V=$(env_get SECRET_KEY); HOSTS_V=$(env_get ALLOWED_HOSTS); DBPW_V=$(env_get DB_PASSWORD)
  [ "$DEBUG_V" = "False" ] && ok "DEBUG=False" || fail "DEBUG=${DEBUG_V:-未设置} → 生产应为 False"
  if [ -n "$SECRET_V" ]; then
    [ "$SECRET_V" = "change-me-in-production" ] && fail "SECRET_KEY 还是占位符" \
      || { [ "${#SECRET_V}" -ge 40 ] && ok "SECRET_KEY 已设置（${#SECRET_V} 字符）" || warn "SECRET_KEY 偏短（${#SECRET_V} 字符）"; }
  else
    fail "SECRET_KEY 未设置"
  fi
  echo "$HOSTS_V" | grep -q 'leonardrao.com' && ok "ALLOWED_HOSTS 含 leonardrao.com" || fail "ALLOWED_HOSTS 缺 leonardrao.com（WS Origin 也会被拒）"
  [ -n "$DBPW_V" ] && ok "DB_PASSWORD 已设置" || fail "DB_PASSWORD 未设置"
else
  fail ".env 不存在"
fi

sec "数据库"
$PY manage.py check --database default >/dev/null 2>&1 \
  && ok "DB 连接正常 ($(env_get DB_HOST):$(env_get DB_PORT)/$(env_get DB_NAME))" \
  || fail "连不上数据库 → 检查容器/服务与 .env 的 DB_HOST/DB_PORT"
UNAPPLIED=$($PY manage.py showmigrations --plan 2>/dev/null | grep -c '\[ \]' || true)
[ "${UNAPPLIED:-1}" = "0" ] && ok "迁移全部已应用" || fail "有 ${UNAPPLIED} 个未应用迁移 → python manage.py migrate"

sec "静态文件 / 翻译"
[ -f staticfiles/css/output.css ] && ok "staticfiles/output.css 存在" || fail "staticfiles 缺失 → collectstatic"
NEWER=$(find static -newer staticfiles/css/output.css \( -name '*.css' -o -name '*.js' \) 2>/dev/null | head -1)
[ -z "${NEWER:-}" ] && ok "staticfiles 为最新" || warn "staticfiles 可能过期 → collectstatic（$NEWER）"
ls locale/*/LC_MESSAGES/django.mo >/dev/null 2>&1 && ok ".mo 翻译文件已编译" || warn ".mo 缺失 → python manage.py compilemessages"

sec "进程 / 端口"
pgrep -f 'daphne|runserver|gunicorn|uvicorn' >/dev/null && ok "Django 进程运行中: $(pgrep -af 'daphne|runserver|gunicorn|uvicorn' | head -1 | cut -c1-60)" || fail "没有 Django 进程"
for p in 8000 8100; do
  ss -tln 2>/dev/null | grep -q ":$p " && echo "   → :$p 监听中" || true
done
pgrep -af 'daphne|UvicornWorker|runserver' >/dev/null && ok "ASGI 进程运行中（支持 WS）" || warn "未发现 daphne/UvicornWorker — 纯 gunicorn 同步 worker 不支持 WS，ExecStart 需加 -k uvicorn.workers.UvicornWorker 并指向 leonardrao.asgi:application"

sec "端点（本机直测）"
P=""
for p in 8100 8000; do ss -tln 2>/dev/null | grep -q ":$p " && P=$p && break; done
if [ -n "$P" ]; then
  echo "   → 通过 :$P 检查"
  curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P/" | grep -qE '200|302' && ok "GET / → 200/302" || fail "GET / 无响应"
  CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P/ws/sandbox/")
  [ "$CODE" = "404" ] && fail "WS /ws/sandbox/ 返回 404（路由未到或旧代码）" || ok "WS /ws/sandbox/ 有响应 (HTTP $CODE = 端点存在)"
else
  warn "本地端口未找到（8100/8000 都没有）"
fi

sec "公网可达性"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/' | grep -q 200 \
  && ok "https://leonardrao.com → 200" || warn "公网未返回 200（也可能是本机网络/缓存问题）"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/static/css/output.css' | grep -q 200 \
  && ok "静态文件 200" || fail "静态文件非 200 → collectstatic / nginx alias"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/static/manifest.json' | grep -q 200 \
  && ok "manifest.json 200" || warn "manifest.json 非 200"

sec "nginx"
if command -v nginx >/dev/null; then
  nginx -t 2>&1 | grep -q 'syntax is ok' && ok "nginx 配置正常" || fail "nginx -t 报错（可能需要 sudo nginx -t）"
  grep -rq 'proxy_pass http://127.0.0.1' /etc/nginx/sites-*enabled* 2>/dev/null && ok "proxy_pass 已配置" || warn "未找到 proxy_pass（检查 sites-enabled）"
else
  warn "未检测到 nginx"
fi

echo
echo "== 结果: PASS $PASS / WARN $WARN / FAIL $FAIL =="
[ "$FAIL" -eq 0 ] && echo "🎉 生产环境一切正常" || echo "❌ 请先处理 FAIL 项"
exit $FAIL
