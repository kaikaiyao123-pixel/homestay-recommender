# 方案 C-3：API 网关镜像（Nginx 纯转发，无业务代码）
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
