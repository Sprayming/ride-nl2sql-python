# 使用官方 Python 镜像作为基础镜像
FROM python:3.11-slim

# 设置工作目录
WORKDIR /app

# 设置环境变量
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# 数据源默认 SQLite（演示/单机够用）；要连 MySQL 时用 -e DB_DRIVER=mysql 覆盖即可，
# 两套连接逻辑在 app/db/connection.py 里都由 is_mysql() 分支，代码无需改动。
ENV DB_DRIVER=sqlite

# 安装系统依赖
RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# 复制依赖文件
COPY requirements.txt .

# 安装 Python 依赖
RUN pip install --no-cache-dir -r requirements.txt

# 复制应用代码
COPY . .

# 构建期生成示例数据，容器首次启动即可用，不必等 30 秒
RUN python scripts/generate_data.py

# 创建数据与日志目录
RUN mkdir -p /app/data /app/logs

# 暴露端口
EXPOSE 8001

# 健康检查（跟随 PORT 变化）
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os,urllib.request,sys; p=os.getenv('PORT','8001'); sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+p+'/health', timeout=3).status==200 else 1)"

# 启动：数据缺失时兜底生成，再监听平台注入的端口
CMD ["sh", "-c", "if [ ! -f data/ride_hailing.db ]; then python scripts/generate_data.py; fi; exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8001}"]
