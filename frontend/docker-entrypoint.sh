#!/bin/sh
# 容器启动时按 API_BASE_URL 生成 config.js，前端据此拼接后端地址。
# 例如 API_BASE_URL=http://localhost:8000
set -eu
API_BASE="${API_BASE_URL:-}"
cat > /usr/share/nginx/html/config.js <<EOF
window.__API_BASE__ = '${API_BASE}';
EOF
echo "frontend API base = '${API_BASE}'"
