FROM python:3.12-slim

# 换阿里云 apt 源
RUN sed -i 's/deb.debian.org/mirrors.aliyun.com/g; s/security.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        git \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 换阿里云 pip 源，升级 pip
RUN pip install --no-cache-dir --upgrade pip -i https://mirrors.aliyun.com/pypi/simple/

# 先装依赖（层缓存：只有 requirements.txt 变化才重新安装）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
RUN pip install readability-lxml -i https://mirrors.aliyun.com/pypi/simple/


# 再复制源码并安装包本身（不重复安装依赖）
COPY pyproject.toml README.md ./
COPY sagentclaw/ ./sagentclaw/
RUN pip install --no-cache-dir --no-deps -e . -i https://mirrors.aliyun.com/pypi/simple/

# 数据目录（由 volume 挂载覆盖）
RUN mkdir -p /data/workspaces /data/logs /data/config

EXPOSE 8901

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -sf http://localhost:8901/health || exit 1

CMD ["sagentclaw", "gateway", "--config", "/data/config/config.json"]
