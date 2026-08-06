#!/usr/bin/env bash
# start.sh — 一键启动简译后端
# 用法: bash start.sh
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
PYTHON="$VENV_DIR/Scripts/python.exe"   # Windows
[ -f "$PYTHON" ] || PYTHON="$VENV_DIR/bin/python"  # Linux/macOS

# ── 1. 创建虚拟环境 ────────────────────────────────────────
if [ ! -d "$VENV_DIR" ]; then
  echo "[1/3] 创建 Python 虚拟环境..."
  python3 -m venv "$VENV_DIR"
fi

# ── 2. 安装依赖 ────────────────────────────────────────────
echo "[2/3] 安装依赖..."
"$PYTHON" -m pip install --quiet --upgrade pip
"$PYTHON" -m pip install --quiet -r "$SCRIPT_DIR/requirements.txt"

# ── 3. 复制 .env ───────────────────────────────────────────
if [ ! -f "$SCRIPT_DIR/.env" ]; then
  echo "[3/3] 首次启动：从 .env.example 创建 .env（使用 hy_mt 引擎）"
  cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
else
  echo "[3/3] 使用已有 .env 配置"
fi

# ── 启动 ───────────────────────────────────────────────────
echo ""
echo "================================================"
echo "  简译后端启动中..."
echo "  地址: http://127.0.0.1:5000"
echo "  健康检查: http://127.0.0.1:5000/api/health"
echo "================================================"
echo ""

cd "$SCRIPT_DIR"
"$PYTHON" app.py
