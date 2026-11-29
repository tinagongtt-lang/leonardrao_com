#!/usr/bin/env bash
# 本番環境ヘルスチェック — リポジトリルートで実行: bash scripts/check_prod.sh
set -u
cd "$(dirname "$0")/.."

PASS=0; FAIL=0; WARN=0
ok()   { echo "  ✅ $1"; PASS=$((PASS+1)); }
fail() { echo "  ❌ $1"; FAIL=$((FAIL+1)); }
warn() { echo "  ⚠️  $1"; WARN=$((WARN+1)); }
sec()  { echo; echo "== $1 =="; }

PY=".venv/bin/python"
[ -x "$PY" ] || PY="venv/bin/python"

sec "Git / コード鮮度"
git fetch -q origin 2>/dev/null
LOCAL=$(git rev-parse HEAD 2>/dev/null)
REMOTE=$(git rev-parse origin/main 2>/dev/null)
if [ "$LOCAL" = "$REMOTE" ]; then ok "コードは最新 ($(git rev-parse --short HEAD))"; else fail "origin/main と不一致 (local ${LOCAL:0:7} vs remote ${REMOTE:0:7}) → git pull"; fi
[ -z "$(git status --porcelain)" ] && ok "作業ツリーはクリーン" || warn "未コミットの変更あり → git status"

sec "Python / 依存"
if [ -x "$PY" ]; then
  V=$($PY -V 2>&1)
  echo "$V" | grep -q '3\.12' && ok "$PY は $V" || fail "venv の Python が $V（想定: 3.12.x）→ venv リンク確認"
  $PY -c "import django" 2>/dev/null && ok "django import OK ($($PY -c 'import django;print(django.__version__)' 2>/dev/null))" || fail "django が import できない → venv 再構築"
else
  fail "$PY が見つからない（venv が無い）"
fi

sec ".env / 秘密設定"
env_get() { grep -m1 "^$1=" .env 2>/dev/null | cut -d= -f2- | tr -d '"'"'" ; }
if [ -f .env ]; then
  DEBUG_V=$(env_get DEBUG); SECRET_V=$(env_get SECRET_KEY); HOSTS_V=$(env_get ALLOWED_HOSTS); DBPW_V=$(env_get DB_PASSWORD)
  [ "$DEBUG_V" = "False" ] && ok "DEBUG=False" || fail "DEBUG=${DEBUG_V:-未設定} → 本番は DEBUG=False"
  if [ -n "$SECRET_V" ]; then
    [ "$SECRET_V" = "change-me-in-production" ] && fail "SECRET_KEY がプレースホルダのまま" \
      || { [ "${#SECRET_V}" -ge 40 ] && ok "SECRET_KEY 設定済み（${#SECRET_V}文字）" || warn "SECRET_KEY が短い（${#SECRET_V}文字）"; }
  else
    fail "SECRET_KEY 未設定"
  fi
  echo "$HOSTS_V" | grep -q 'leonardrao.com' && ok "ALLOWED_HOSTS に leonardrao.com" || fail "ALLOWED_HOSTS に leonardrao.com が無い（WS Origin も弾かれる）"
  [ -n "$DBPW_V" ] && ok "DB_PASSWORD 設定済み" || fail "DB_PASSWORD 未設定"
else
  fail ".env が無い"
fi

sec "データベース"
$PY manage.py check --database default >/dev/null 2>&1 \
  && ok "DB 接続 OK ($(env_get DB_HOST):$(env_get DB_PORT)/$(env_get DB_NAME))" \
  || fail "DB に接続できない → コンテナ/サービスと .env の DB_HOST/DB_PORT を確認"
UNAPPLIED=$($PY manage.py showmigrations --plan 2>/dev/null | grep -c '\[ \]' || true)
[ "${UNAPPLIED:-1}" = "0" ] && ok "マイグレーション適用済み" || fail "未適用マイグレーション ${UNAPPLIED} 件 → python manage.py migrate"

sec "静的ファイル / 翻訳"
[ -f staticfiles/css/output.css ] && ok "staticfiles/output.css あり" || fail "staticfiles が無い → collectstatic"
NEWER=$(find static -newer staticfiles/css/output.css -name '*.css' -o -newer staticfiles/css/output.css -name '*.js' 2>/dev/null | head -1)
[ -z "${NEWER:-}" ] && ok "staticfiles は最新" || warn "staticfiles が古いかも → collectstatic（$NEWER）"
ls locale/*/LC_MESSAGES/django.mo >/dev/null 2>&1 && ok ".mo 翻訳ファイルあり" || warn ".mo が無い → python manage.py compilemessages"

sec "プロセス / ポート"
pgrep -f 'daphne|runserver|gunicorn' >/dev/null && ok "Django プロセス稼働中: $(pgrep -af 'daphne|runserver|gunicorn' | head -1 | cut -c1-60)" || fail "Django プロセスが無い"
for p in 8000 8100; do
  ss -tln 2>/dev/null | grep -q ":$p " && echo "   → :$p LISTEN" || true
done
pgrep -f daphne >/dev/null && ok "daphne（WS対応）稼働" || warn "daphne が見つからない — WS が動かない可能性（gunicorn 単体ならWS不通）"

sec "エンドポイント（ローカルから直打ち）"
PORT_CANDIDATES="8100 8000"
P=""
for p in $PORT_CANDIDATES; do ss -tln 2>/dev/null | grep -q ":$p " && P=$p && break; done
if [ -n "$P" ]; then
  echo "   → :$P で確認"
  curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P/" | grep -qE '200|302' && ok "GET / → 200/302" || fail "GET / が応答しない"
  CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$P/ws/sandbox/")
  [ "$CODE" = "404" ] && fail "WS /ws/sandbox/ が 404（ルーティング未到達 or 旧コード）" || ok "WS /ws/sandbox/ 応答あり (HTTP $CODE = 端点は存在)"
else
  warn "ローカルポートが見つからない（8100/8000 どちらも無し）"
fi

sec "外部から"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/' | grep -q 200 \
  && ok "https://leonardrao.com → 200" || warn "外部から 200 以外（自分の NW/キャッシュ確認も）"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/static/css/output.css' | grep -q 200 \
  && ok "静的ファイル 200" || fail "静的ファイルが 200 以外 → collectstatic / nginx alias 確認"
curl -s -o /dev/null -w '%{http_code}' --max-time 8 'https://leonardrao.com/static/manifest.json' | grep -q 200 \
  && ok "manifest.json 200" || warn "manifest.json が 200 以外"

sec "nginx"
if command -v nginx >/dev/null; then
  nginx -t 2>&1 | grep -q 'syntax is ok' && ok "nginx 設定 OK" || fail "nginx -t エラー"
  grep -rq 'proxy_pass http://127.0.0.1' /etc/nginx/sites-*enabled* 2>/dev/null && ok "proxy_pass 設定あり" || warn "proxy_pass が見つからない（sites-enabled確認）"
else
  warn "nginx 未検出"
fi

echo
echo "== 結果: PASS $PASS / WARN $WARN / FAIL $FAIL =="
[ "$FAIL" -eq 0 ] && echo "🎉 本番デプロイ OK" || echo "❌ FAIL 項目を先に直す"
exit $FAIL
