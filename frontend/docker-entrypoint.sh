#!/bin/sh
# 容器启动时按 API_BASE_URL / TMAP_KEY 生成 config.js，前端据此拼接后端地址并加载地图 SDK。
# 例如 API_BASE_URL=http://localhost:8000、TMAP_KEY=你的腾讯位置服务 Key
set -eu
API_BASE="${API_BASE_URL:-}"
TMAP_KEY="${TMAP_KEY:-}"
WS_BASE="${WS_BASE_URL:-/api/im/ws}"
cat > /usr/share/nginx/html/config.js <<EOF
window.__API_BASE__ = '${API_BASE}';
window.__TMAP_KEY__ = '${TMAP_KEY}';
window.__WS_BASE__ = '${WS_BASE}';
EOF
echo "frontend API base = '${API_BASE}'"
echo "frontend IM websocket = '${WS_BASE}'"
if [ -n "${TMAP_KEY}" ]; then
  echo "frontend TMAP_KEY configured"
else
  echo "frontend TMAP_KEY not configured (map falls back to list view)"
fi
