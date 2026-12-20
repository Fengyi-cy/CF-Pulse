#!/data/data/com.termux/files/usr/bin/bash
# ==============================================================================
# CF-Pulse - Android Termux 一键极速部署脚本
# 支持两种方式：
#   1) 远程一键安装：curl -fsSL https://raw.githubusercontent.com/Fengyi-cy/CF-Pulse/main/install_android.sh | bash
#   2) 本地克隆安装：git clone --depth 1 https://github.com/Fengyi-cy/CF-Pulse.git && cd CF-Pulse && bash install_android.sh
# ==============================================================================

set -e

REPO_TARBALL_URL="https://codeload.github.com/Fengyi-cy/CF-Pulse/tar.gz/refs/heads/main"
TARGET_DIR="$HOME/cfst-pro"

echo "========================================================"
echo "    🚀 正在为您部署 CF-Pulse 安卓端...    "
echo "========================================================"

# 1. 更新并安装基础依赖 (Python / CA 证书 / curl / tar)
echo "[1/5] 正在配置 Android Python 与网络根证书环境..."
pkg update -y || echo "[提示] 软件源索引更新跳过，继续安装/复用现有依赖..."
pkg install -y python ca-certificates curl tar termux-tools termux-api 2>/dev/null \
    || pkg install -y python ca-certificates curl tar

# 2. 写入证书环境变量避免 Go 握手异常
if [ -n "$PREFIX" ] && [ -f "$PREFIX/etc/tls/cert.pem" ]; then
    grep -q "SSL_CERT_FILE" ~/.profile 2>/dev/null || echo 'export SSL_CERT_FILE=$PREFIX/etc/tls/cert.pem' >> ~/.profile
    export SSL_CERT_FILE="$PREFIX/etc/tls/cert.pem"
fi

# 3. 检测本地源码，缺失时（例如 curl | bash 远程一键执行）自动只拉取 android/ 目录
LOCAL_SRC=""
if [ -f "$0" ]; then
    SCRIPT_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
    if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/android/server.py" ]; then
        LOCAL_SRC="$SCRIPT_DIR/android"
    elif [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/server.py" ]; then
        LOCAL_SRC="$SCRIPT_DIR"
    fi
fi

mkdir -p "$TARGET_DIR"
if [ -n "$LOCAL_SRC" ]; then
    if [ "$LOCAL_SRC" != "$TARGET_DIR" ]; then
        echo "[2/5] 正在从本地目录同步程序文件到 $TARGET_DIR ..."
        cp -rf "$LOCAL_SRC/"* "$TARGET_DIR/"
    else
        echo "[2/5] 已在目标目录 $TARGET_DIR，跳过复制。"
    fi
else
    echo "[2/5] 未检测到本地源码，正在从 GitHub 下载最新安卓端程序包..."
    TMP_DIR="$(mktemp -d 2>/dev/null || echo "$HOME/.cf-pulse-tmp-$$")"
    mkdir -p "$TMP_DIR"
    trap 'rm -rf "$TMP_DIR"' EXIT
    if ! curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 "$REPO_TARBALL_URL" -o "$TMP_DIR/cf-pulse.tar.gz"; then
        echo ""
        echo "[错误] 从 GitHub 下载失败！请检查手机网络（国内直连建议先开启代理后重试）。"
        echo "备用方案：git clone --depth 1 https://github.com/Fengyi-cy/CF-Pulse.git && cd CF-Pulse && bash install_android.sh"
        exit 1
    fi
    tar -xzf "$TMP_DIR/cf-pulse.tar.gz" -C "$TMP_DIR"
    SRC_ANDROID="$(find "$TMP_DIR" -maxdepth 2 -type d -name android | head -n 1)"
    if [ -z "$SRC_ANDROID" ] || [ ! -f "$SRC_ANDROID/server.py" ]; then
        echo "[错误] 安装包解压异常，未找到 android/server.py。"
        exit 1
    fi
    cp -rf "$SRC_ANDROID/"* "$TARGET_DIR/"
    rm -rf "$TMP_DIR"
    trap - EXIT
fi

# 4. 校验关键文件并赋予执行权限
for req_file in cfst server.py index.html start.sh; do
    if [ ! -f "$TARGET_DIR/$req_file" ]; then
        echo "[错误] 部署不完整，缺少关键文件: $TARGET_DIR/$req_file"
        exit 1
    fi
done
chmod +x "$TARGET_DIR/cfst" "$TARGET_DIR/server.py" "$TARGET_DIR/start.sh" 2>/dev/null || true

# 5. 创建全局快捷命令 cfst (在 Termux 任意位置输入 cfst 即可启动)
if [ -n "$PREFIX" ] && [ -d "$PREFIX/bin" ]; then
    echo "[3/5] 正在创建全局命令 cfst ..."
    cat << 'EOF' > "$PREFIX/bin/cfst"
#!/bin/sh
exec "$HOME/cfst-pro/start.sh" "$@"
EOF
    chmod +x "$PREFIX/bin/cfst"
fi

# 6. 配置桌面快捷方式 (Termux:Widget 静默后台启动支持)
echo "[4/5] 正在配置桌面一键快捷启动支持..."
mkdir -p "$HOME/.shortcuts/tasks" "$HOME/.shortcuts" 2>/dev/null || true
cat << 'EOF' > "$HOME/.shortcuts/tasks/CF优选测速"
#!/data/data/com.termux/files/usr/bin/bash
$HOME/cfst-pro/start.sh >/dev/null 2>&1
EOF
chmod +x "$HOME/.shortcuts/tasks/CF优选测速" 2>/dev/null || true

cat << 'EOF' > "$HOME/.shortcuts/CF优选测速"
#!/data/data/com.termux/files/usr/bin/bash
exec $HOME/cfst-pro/start.sh
EOF
chmod +x "$HOME/.shortcuts/CF优选测速" 2>/dev/null || true

echo "[5/5] 部署成功！正在为您自动启动服务并唤起浏览器..."
echo ""
exec "$TARGET_DIR/start.sh"
