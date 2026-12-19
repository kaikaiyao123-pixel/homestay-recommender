# 后端 API 镜像：FastAPI + SQLAlchemy + pg8000（纯 Python PG 驱动，免编译）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN mkdir -p /app/uploads

# 先拷贝依赖清单单独安装，利用 Docker 层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 再拷贝应用代码
COPY app/ ./app/
COPY services/ ./services/
COPY frontend/ ./frontend/

EXPOSE 8000

# 纯 API 模式：关闭静态挂载，绑定 0.0.0.0，监听 PORT
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
