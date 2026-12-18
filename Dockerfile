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

# 复制依赖文件
# 去掉 pymssql：它只给 MSSQL 数据源用，Linux 下还得装 FreeTDS 头文件 + gcc 才能编译；
# 本项目跑 SQLite / MySQL，用不到它。其余依赖在 cp311 都有预编译 wheel，无需装 gcc。
COPY requirements.txt .
RUN grep -viE '^pymssql' requirements.txt > /tmp/req.txt && mv /tmp/req.txt requirements.txt

# pip 源可覆盖：国内服务器构建时传 --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST=

# 安装 Python 依赖
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" \
        ${PIP_TRUSTED_HOST:+--trusted-host "${PIP_TRUSTED_HOST}"} \
        -r requirements.txt

# 复制应用代码
COPY . .

# 构建期生成电商售后演示数仓，容器首次启动即可用，不必等 30 秒
RUN python scripts/seed_ecommerce_db.py

# 创建数据与日志目录
RUN mkdir -p /app/data /app/logs

# 暴露端口
EXPOSE 8001

# 健康检查（跟随 PORT 变化）
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os,urllib.request,sys; p=os.getenv('PORT','8001'); sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+p+'/health', timeout=3).status==200 else 1)"

# 启动：数据缺失时兜底生成，再监听平台注入的端口
CMD ["sh", "-c", "if [ ! -f data/ecommerce_ops.db ]; then python scripts/seed_ecommerce_db.py; fi; exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8001}"]
