# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim

ENV TZ=Asia/Shanghai \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CARRIER_DATA_DIR=/app/data \
    WEB_PORT=8788

# Node 22（主脚本 unicom_signin.js 只用内置模块，无需 npm 依赖）+ Python3
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        ca-certificates \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# pip 走阿里云镜像；海外网络可删掉 -i 那一行
COPY requirements.txt ./
RUN pip3 install --no-cache-dir --break-system-packages \
        -i https://mirrors.aliyun.com/pypi/simple/ \
        -r requirements.txt

COPY app ./app

# 数据卷 /app/data：账号名单(accounts.json)、短信登录态(state/*.json)、token 缓存、结果文件
# 主脚本的 .unicom_ck.json 软链到数据卷，容器重建/升级镜像后不用重新登录
RUN mkdir -p /app/data/logs /app/data/state \
    && chmod 700 /app/data/state \
    && ln -sf /app/data/unicom_ck.json /app/app/providers/unicom/engines/ohhh/.unicom_ck.json

VOLUME ["/app/data"]
EXPOSE 8788

HEALTHCHECK --interval=60s --timeout=6s --start-period=20s --retries=3 \
    CMD ["python3", "-m", "app.main", "--health"]

CMD ["python3", "-m", "app.main"]
