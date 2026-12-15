# 默认使用 DaoCloud 公共镜像代理，适配无法直连 Docker Hub 的网络环境。
# 如你的网络可直连 Docker Hub，可构建时覆盖：
# docker compose build --build-arg PYTHON_IMAGE=python:3.11-slim
ARG PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.11-slim
FROM ${PYTHON_IMAGE}

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    CONFIG_PATH=/app/config.json

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

COPY requirements.txt .
RUN pip install --no-cache-dir --default-timeout=60 -i ${PIP_INDEX_URL} -r requirements.txt \
    || pip install --no-cache-dir --default-timeout=60 -r requirements.txt

COPY app ./app
COPY static ./static
COPY data ./data
COPY config.json ./config.json

EXPOSE 8000

# 仅启动 API 服务；前端静态文件由同一个 FastAPI 进程托管
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
