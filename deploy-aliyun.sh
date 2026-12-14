#!/usr/bin/env bash
# 阿里云 ECS / 轻量应用服务器 一键部署（SQLite 演示模式）
#
# 用法：把仓库放到服务器后，执行
#   bash deploy-aliyun.sh
#
# 脚本会自动：检查 Docker → 生成/纠正 .env（强制 SQLite）→ 交互填 LLM_API_KEY
#            → 生成随机 JWT_SECRET → 构建启动 → 等待健康检查 → 打印访问地址
set -euo pipefail
cd "$(dirname "$0")"

info() { printf '\033[32m[INFO]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[WARN]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[ERR ]\033[0m %s\n' "$*" >&2; exit 1; }

# ---------- 1. Docker 环境 ----------
command -v docker >/dev/null 2>&1 || die "未检测到 Docker。安装：curl -fsSL https://get.docker.com | sh"
docker info >/dev/null 2>&1 || die "Docker 守护进程未运行：sudo systemctl start docker"

if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
else
  die "未检测到 Docker Compose V2"
fi
info "使用：$DC"

# ---------- 2. .env ----------
if [ ! -f .env ]; then
  cp .env.example .env
  info "已从 .env.example 生成 .env"
fi

set_kv() {  # set_kv KEY VALUE
  local k="$1" v="$2"
  if grep -qE "^${k}=" .env; then
    sed -i.bak "s|^${k}=.*|${k}=${v}|" .env && rm -f .env.bak
  else
    printf '%s=%s\n' "$k" "$v" >> .env
  fi
}

# 演示模式强制 SQLite + 关闭 Redis
set_kv DB_DRIVER sqlite
set_kv REDIS_URL ""
set_kv DEBUG false
info "已锁定 DB_DRIVER=sqlite、REDIS_URL 为空"

# ---------- 3. 必填项 ----------
if ! grep -qE '^LLM_API_KEY=.+' .env; then
  read -rsp "请输入 LLM_API_KEY（DeepSeek）: " llm_key; echo
  [ -n "$llm_key" ] || die "LLM_API_KEY 不能为空"
  set_kv LLM_API_KEY "$llm_key"
fi

if ! grep -qE '^JWT_SECRET=.+' .env; then
  secret="$(openssl rand -hex 32 2>/dev/null || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  set_kv JWT_SECRET "$secret"
  info "已生成随机 JWT_SECRET"
fi

mkdir -p data logs

# ---------- 4. 构建启动 ----------
info "开始构建镜像（首次约 3~5 分钟）..."
$DC up -d --build

# ---------- 5. 健康检查 ----------
info "等待应用就绪..."
ok=0
for _ in $(seq 1 60); do
  if $DC exec -T app python -c \
      "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8001/health',timeout=2)" \
      >/dev/null 2>&1; then
    ok=1; break
  fi
  sleep 2
done

echo
if [ "$ok" = "1" ]; then
  info "应用健康检查通过"
else
  warn "健康检查未在 120 秒内通过，请查看日志：$DC logs --tail=80 app"
fi

$DC ps

ip="$(curl -s --max-time 3 ifconfig.me 2>/dev/null || true)"
[ -n "$ip" ] || ip="<服务器公网IP>"
echo
echo "  访问地址 : http://${ip}/"
echo "  登录账号 : admin@local / Admin@123"
echo "  查看日志 : $DC logs -f app"
echo
echo "  数据源确认："
grep -E '^(DB_DRIVER|DB_NAME)=' .env | sed 's/^/    /'
