// 本地单端口启动：同源，无需 API 前缀。
// 前后端分离部署时由容器 entrypoint 根据 API_BASE_URL 覆盖此文件。
window.__API_BASE__ = '';
// 腾讯位置服务 Web 端 Key（地图找房使用）；留空时地图入口自动降级为列表视图。
// 请在 .env 设置 TMAP_KEY，容器启动时会重新生成此文件；切勿把真实 Key 提交到仓库。
window.__TMAP_KEY__ = '';
// 即时通讯 WebSocket 地址：留空时由 __API_BASE__ 推导；同源反代用 '/api/im/ws'。
window.__WS_BASE__ = '';

// 角色 → 默认主页的唯一映射。所有页面共用，避免各写一套规则漂移。
// user 及未知角色进用户端；viewer/operator/admin 进运营后台。
function homeForRole(role) {
  return (role === 'viewer' || role === 'operator' || role === 'admin')
    ? 'admin.html' : 'index.html';
}
function isOpsRole(role) {
  return role === 'viewer' || role === 'operator' || role === 'admin';
}
