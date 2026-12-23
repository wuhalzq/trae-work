#!/bin/bash
# ============================================================
# A股复盘环境初始化脚本（兼容 Antigravity 云端环境 与 /workspace 旧环境）
# 无需硬编码 GITHUB_TOKEN：在 Antigravity 中自动复用已连接的 GitHub OAuth 插件
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
GITHUB_USER="wuhalzq"
GITHUB_REPO="trae-work"

echo "=== A股复盘环境初始化 ==="
echo "时间: $(date '+%Y-%m-%d %H:%M:%S')"
echo "仓库目录: $REPO_DIR"

# ---------- 1. 同步最新代码 ----------
if [ -d "$REPO_DIR/.git" ]; then
    echo "[1/4] 仓库已挂载，执行 git pull..."
    cd "$REPO_DIR"
    if command -v gh >/dev/null 2>&1; then
        gh auth status >/dev/null 2>&1 || true
    fi
    git pull --ff-only origin main 2>/dev/null || echo "  ⚠️ pull 跳过，继续使用当前本地版本"
else
    echo "[1/4] 仓库不存在，执行 git clone..."
    PARENT_DIR="$(dirname "$REPO_DIR")"
    mkdir -p "$PARENT_DIR"
    git clone "https://github.com/${GITHUB_USER}/${GITHUB_REPO}.git" "$REPO_DIR"
    cd "$REPO_DIR"
fi

# ---------- 2. 若存在 /workspace 可写目录，保持旧路径软链兼容 ----------
if [ -d "/workspace" ] && [ -w "/workspace" ]; then
    echo "[2/4] 兼容同步脚本到 /workspace..."
    mkdir -p /workspace/stock_images
    for f in build_report.py theme_discovery.py daily_stock_screener.py market_data_prefetch.py theme_tracking.json; do
        if [ -f "$REPO_DIR/stock_images/$f" ]; then
            cp -f "$REPO_DIR/stock_images/$f" "/workspace/$f"
        fi
    done
else
    echo "[2/4] Antigravity 原生目录模式（直接使用 $REPO_DIR/stock_images）"
fi

# ---------- 3. 配置 git 用户信息 ----------
echo "[3/4] 检查 git 配置..."
cd "$REPO_DIR"
git config user.name >/dev/null 2>&1 || git config user.name "wuhalzq-bot"
git config user.email >/dev/null 2>&1 || git config user.email "wuhalzq@users.noreply.github.com"
git config pull.rebase false

# ---------- 4. 安装 Python 依赖（已安装则毫秒级跳过） ----------
echo "[4/4] 检查 Python 依赖..."
if python3 -c "import requests, bs4, PIL, reportlab" >/dev/null 2>&1; then
    echo "  ✅ Python 依赖已就绪"
else
    echo "  正在安装 requests, beautifulsoup4, pillow, reportlab..."
    (sudo apt-get update -qq && sudo apt-get install -y -qq python3-requests python3-bs4 python3-pil python3-reportlab) \
        || pip install requests beautifulsoup4 pillow reportlab --break-system-packages -q
    python3 -c "import requests, bs4, PIL, reportlab" && echo "  ✅ Python 依赖安装完成"
fi

echo ""
echo "=== 初始化完成 ==="
echo "核心脚本路径 ($REPO_DIR/stock_images):"
echo "  daily_stock_screener.py  - 五张股票筛选/风格赚钱效应图生成+企微推送"
echo "  market_data_prefetch.py  - 复盘客观数据预取与历史/题材池压缩（省Token）"
echo "  build_report.py          - 每日短线复盘PDF报告生成+企微推送"
