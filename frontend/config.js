// 本地单端口启动：同源，无需 API 前缀。
// 前后端分离部署时由容器 entrypoint 根据 API_BASE_URL 覆盖此文件。
window.__API_BASE__ = '';
