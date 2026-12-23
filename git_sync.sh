#!/bin/bash
# ============================================================
# Git 自动同步脚本（兼容 Antigravity GitHub OAuth 插件与传统环境）
# - 若环境允许直接推 main（Turbo 模式或已授权 git.update），直接推送 main
# - 若沙箱策略拦截直接推 main（HTTP 403），自动推送至日期分支并创建/更新 PR
# ============================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
COMMIT_MSG="${1:-每日复盘代码更新 $(date '+%Y-%m-%d %H:%M:%S')}"

cd "$REPO_DIR"

if [ -d "/workspace" ]; then
    for f in build_report.py theme_discovery.py daily_stock_screener.py market_data_prefetch.py theme_tracking.json; do
        if [ -f "/workspace/$f" ] && [ -f "$REPO_DIR/stock_images/$f" ]; then
            if ! diff -q "/workspace/$f" "$REPO_DIR/stock_images/$f" >/dev/null 2>&1; then
                cp -f "/workspace/$f" "$REPO_DIR/stock_images/$f"
                echo "  ✅ 从 /workspace 同步 $f"
            fi
        fi
    done
fi

if [ -f "$REPO_DIR/stock_images/theme_tracking.json" ]; then
    cp -f "$REPO_DIR/stock_images/theme_tracking.json" "$REPO_DIR/theme_tracking.json"
fi

if git diff --quiet && git diff --cached --quiet && [ -z "$(git ls-files --others --exclude-standard)" ]; then
    # 检查是否有尚未推送的本地 commit
    if [ -z "$(git log @{u}.. 2>/dev/null || echo 'unpushed')" ]; then
        echo "无代码或复盘数据改动，跳过同步"
        exit 0
    fi
else
    echo "=== Git 自动同步 ==="
    git config user.name >/dev/null 2>&1 || git config user.name "wuhalzq-bot"
    git config user.email >/dev/null 2>&1 || git config user.email "wuhalzq@users.noreply.github.com"
    echo "[1/2] 提交改动..."
    git add -A
    git commit -m "$COMMIT_MSG" 2>&1 || echo "  ⚠️ commit 跳过"
fi

if command -v gh >/dev/null 2>&1; then
    gh auth status >/dev/null 2>&1 || true
fi

echo "[2/2] 推送到远程..."
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if git push origin "$CURRENT_BRANCH" 2>&1; then
    echo "✅ 推送成功 (origin/$CURRENT_BRANCH)"
    exit 0
fi

# 若直接推送 main 被环境策略拦截(HTTP 403)，自动切到同步分支并创建 PR
FALLBACK_BRANCH="sync-$(date '+%Y%m%d-%H%M%S')"
echo "  ⚠️ 直接推送 $CURRENT_BRANCH 受限，自动推送到分支 $FALLBACK_BRANCH 并创建 PR..."
git checkout -b "$FALLBACK_BRANCH"
git push -u origin "$FALLBACK_BRANCH"
if command -v gh >/dev/null 2>&1; then
    gh pr create -R wuhalzq/trae-work --base main --head "$FALLBACK_BRANCH" --title "$COMMIT_MSG" --body "由 Antigravity 每日复盘任务自动同步生成。" \
        || gh api -X POST repos/wuhalzq/trae-work/pulls -f title="$COMMIT_MSG" -f body="由 Antigravity 每日复盘任务自动同步生成。" -f head="$FALLBACK_BRANCH" -f base="main" --jq .html_url
fi
echo "✅ 分支推送与 PR 创建完成"
