# 前端静态站点：Nginx 托管，入口脚本按环境变量注入 API 基址
FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html login.html pay.html admin.html config.js manifest.webmanifest sw.js icon.svg /usr/share/nginx/html/

COPY docker-entrypoint.sh /docker-entrypoint.d/40-api-base.sh
RUN chmod +x /docker-entrypoint.d/40-api-base.sh

EXPOSE 80
