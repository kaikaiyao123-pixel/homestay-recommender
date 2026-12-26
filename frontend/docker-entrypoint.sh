#!/bin/sh
# 容器启动时按 API_BASE_URL / TMAP_KEY 注入运行时配置到 config.js。
# 仅替换三处变量行，保留 config.js 中的 homeForRole / isOpsRole 等角色映射函数，
# 否则登录跳转会抛 ReferenceError（整文件重写会抹掉这些函数）。
set -eu
API_BASE="${API_BASE_URL:-}"
TMAP_KEY="${TMAP_KEY:-}"
WS_BASE="${WS_BASE_URL:-/api/im/ws}"
CFG=/usr/share/nginx/html/config.js
TMP="${CFG}.tmp"
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in
    "window.__API_BASE__ = "*) printf "window.__API_BASE__ = '%s';\n" "$API_BASE" ;;
    "window.__TMAP_KEY__ = "*) printf "window.__TMAP_KEY__ = '%s';\n" "$TMAP_KEY" ;;
    "window.__WS_BASE__ = "*) printf "window.__WS_BASE__ = '%s';\n" "$WS_BASE" ;;
    *) printf '%s\n' "$line" ;;
  esac
done < "$CFG" > "$TMP"
mv "$TMP" "$CFG"
echo "frontend API base = '${API_BASE}'"
echo "frontend IM websocket = '${WS_BASE}'"
if [ -n "${TMAP_KEY}" ]; then
  echo "frontend TMAP_KEY configured"
else
  echo "frontend TMAP_KEY not configured (map falls back to list view)"
fi
