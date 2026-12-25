<div align="center">
  <img src="./assets/logo.jpg" alt="CF-Pulse Logo" width="108" height="108" style="border-radius: 24px;" />
  <h1>CF-Pulse</h1>
  <p><strong>适用于所有 Cloudflare 节点项目的极速入口优选、多国 ProxyIP 筛选与优选域名测速工具</strong></p>

  <p>
    <img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Android%20Termux-0EA5E9?style=flat-square" alt="Platform" />
    <img src="https://img.shields.io/badge/Workflow-纯内存零文件留存-10B981?style=flat-square" alt="Zero Footprint" />
    <img src="https://img.shields.io/badge/Cloudflare-全系列节点项目通用-F59E0B?style=flat-square" alt="Universal CF" />
    <img src="https://img.shields.io/badge/Gemini-实时穿透验真-6366F1?style=flat-square" alt="Gemini Check" />
    <img src="https://img.shields.io/badge/License-AGPL--3.0-64748B?style=flat-square" alt="AGPL-3.0 License" />
  </p>

  <br />
  <img src="./assets/banner.jpg" alt="CF-Pulse Banner" width="100%" />
</div>

---

**告别卡顿、Error 1000 报错与「假活 / Gemini 不可用」节点！**  
只要涉及 **Cloudflare 代理节点**（无论是 Workers、Pages、VLESS/Trojan 节点面板、还是自建 Argo 隧道等各类 CF 项目，全部通用），**CF-Pulse** 都能将 **CDN 边缘优选**、**多国分地区 ProxyIP 优选** 与 **优选域名测速** 浓缩进一个极简纯内存 Web 控制台——**测完即复制、零文档留存、无冗余面板**，macOS 电脑与 Android 手机双端原生开箱即用。

---

## 🎯 三大核心能力

| 模块 | 核心作用 | 亮点特性 |
| :--- | :--- | :--- |
| **⚡ CDN 边缘节点优选** | 测出你当前宽带到 Cloudflare 最快、零丢包的入口 IP | 支持 CF 官方库 + 非 CF 第三方反代库；**内置 Gemini 实测过滤**；支持纯 IP / `IP:端口` / 带备注通用格式一键复制 |
| **🛡️ ProxyIP 智能优选** | 精准挑出新加坡/日本/香港/韩国/台湾/美欧高可用反代出口 | 接入 **4800+ 活跃多源分国库**（`bestcf` 分国库 + `cmliu` 国标库 + 社区实测双通池 + `xgonce`），**支持实时家宽/蜂窝 IP 验真**，**复制纯 IP 不带端口** |
| **🌐 优选域名测速** | 全量合并多源优选域名，指定地区自动附带固定地区反代域名 | 聚合 **CF-Pages-BestCF + bestcf/cfyxip 全子库**，指定日本/新加坡等地区时自动附带 `反代指定` 域名（多 IP 容错）实现指哪打哪，支持 **Gemini 穿透验真** |

> **纯净无留存原则**：测速过程产生的临时文件在内存解析完毕后立即销毁，日志不刷「已写入文件」提示，界面移除 CSV 导出按钮，全程**即测即复制、零磁盘残留**。

---

## 📖 工作原理一眼看懂

```text
[你的手机 / Mac]
      │
      │ (1) 入口优选：CDN 边缘 IP / 优选域名（决定握手延迟与下载速度）
      ▼
[Cloudflare 边缘机房 (SIN / NRT / HKG / SJC ...)]
      │
      ├─── 访问普通站点 (Google / Gemini / GitHub) ──► 【CF 原生出口 IP】
      │                                                  (可开启 Gemini 实测过滤剔除风控/送中 IP)
      └─── 访问 CF 托管站点 (Discord / CF CDN)     ──► 【ProxyIP 反代出口 IP】
                                                         (多国精准直拉，复制纯 IP 填进各类节点反代池)
```

### ✨ 关于 Gemini / Antigravity 实测过滤
- **最新地区政策同步**：已同步 2026 年 12 月最新政策，**放行香港 (`HKG`) 与澳门 (`MFM`)**，仅拦截真正不支持的受限地区（如 `CN / RU / BY / KP / IR` 等）。
- **不止看国家码，更能真实穿透验真**：在终端配置本机专属文件 `~/.cf-pulse-cfpilot.json`（权限 `600`，不进仓库）后，CF-Pulse 会通过你的任意 VLESS-WS 节点走真实隧道直连 `gemini.google.com`，当场踢掉被 Google 风控或送中的「假美区」IP：
  ```json
  {"host": "你的数据面域名", "path": "/你的WS路径", "uuid": "你的UUID"}
  ```
  *(未配置该文件时自动回退为安全地区过滤模式，不影响常规使用。)*

---

## 🛠️ 双端原生安装指南 (macOS & Android)

### 🖥️ 路线 A：macOS 原生桌面部署

```bash
# 1. 克隆仓库到本地
git clone https://github.com/Fengyi-cy/CF-Pulse.git
cd CF-Pulse

# 2. 赋予执行权限并解除 macOS Gatekeeper 隔离
chmod +x "CF优选测速.app/Contents/MacOS/CF优选测速"
chmod +x "CF优选测速.app/Contents/Resources/CloudflareSpeedTest/CloudflareSpeedTest"
xattr -cr "CF优选测速.app"
```

- **双击即用**：在访达双击 **`CF优选测速.app`**（可拖入 `/Applications`），自动静默拉起本地服务并打开浏览器控制台 `http://127.0.0.1:8989`。
- **命令行启动**：`python3 CF优选测速.app/Contents/Resources/launcher/server.py`

### 📱 路线 B：Android 移动端原生部署 (Termux)

在手机安装官方版 **Termux** 后，直接复制执行**一键安装命令**（无需手动 `git clone`，自动只拉取安卓端文件）：
```bash
curl -fsSL https://raw.githubusercontent.com/Fengyi-cy/CF-Pulse/main/install_android.sh | bash
```
若已克隆仓库，也可本地运行：
```bash
pkg update -y && pkg install git -y
git clone --depth 1 https://github.com/Fengyi-cy/CF-Pulse.git
cd CF-Pulse && bash install_android.sh
```
- 支持 **PWA 添加到主屏幕**（无地址栏全屏 App 体验）、**Termux:Widget 桌面一键微件**，以及终端输入 `cfst` 秒级唤起。

> **测速提示**：在软路由透明代理（PassWall / Clash）或本机代理开启环境下，测速前请先切换直连或放行白名单，避免测速延迟与机房归属被代理节点污染。

---

## 🗑️ 彻底卸载与清理

- **macOS**：执行 `pkill -f "launcher/server.py" 2>/dev/null || true`，删掉 `CF优选测速.app` 与 `CF-Pulse` 目录（以及可选的 `~/.cf-pulse-cfpilot.json`）即可，零系统残留。
- **Android (Termux)**：
  ```bash
  pkill -f "server.py" 2>/dev/null || true
  rm -rf ~/cfst-pro "$PREFIX/bin/cfst" ~/.shortcuts/tasks/CF优选测速 ~/.shortcuts/CF优选测速
  ```

---

## 📁 项目目录结构

```text
CF-Pulse/
├── assets/                                # 项目视觉资产（专属图标与顶部横幅海报）
│   ├── logo.jpg
│   └── banner.jpg
├── CF优选测速.app/                        # 🖥️ macOS 原生应用程序包
│   └── Contents/
│       ├── Info.plist
│       ├── MacOS/CF优选测速
│       └── Resources/
│           ├── CloudflareSpeedTest/       # macOS 原生测速核心 (XIU2) 与候选网段
│           └── launcher/
│               ├── server.py              # 轻量化后端（CDN 优选 / 多国 ProxyIP / 优选域名 / Gemini 验真）
│               └── index.html             # 三合一精简控制台前端
├── android/                               # 📱 Android Termux 原生套件（与桌面端功能同步）
│   ├── cfst
│   ├── server.py
│   ├── index.html
│   ├── start.sh
│   └── install_android.sh
├── install_android.sh
└── README.md
```

---

## 🤝 致谢开源社区

- **[XIU2/CloudflareSpeedTest](https://github.com/XIU2/CloudflareSpeedTest)** — 高性能 Cloudflare Anycast 测速核心引擎
- **[xmwengxing/CFPilot](https://github.com/xmwengxing/CFPilot)** — 边缘代理架构灵感与每日实测双通反代清单
- **[free-nodes/bestcf](https://github.com/free-nodes/bestcf)** / **[cmliu/ACL4SSR](https://github.com/cmliu/ACL4SSR)** / **[xgonce/Cloudflare_IP](https://github.com/xgonce/Cloudflare_IP)** — 多国活跃反代 IP 与优选域名社区数据源
- **[Termux](https://github.com/termux/termux-app)** — Android 免 Root 原生运行时支持

---

## 🔒 协议与声明

本项目仅供个人网络质量诊断、链路优选与技术学习使用，遵循 **[GNU Affero General Public License v3.0 (AGPL-3.0)](./LICENSE)** 开源协议。
