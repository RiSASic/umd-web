# AI Agent 一键部署提示词 / AI Agent Deployment Prompt

如果你正在使用 **Antigravity、Claude Code、Codex CLI、Cursor、Windsurf** 等 AI 编程代理，可以直接把下面的提示词发给它，让它帮你把 **UMD-Web** 安全部署到你的 Linux 服务器或 NAS 上。

---

## 中文部署提示词（直接复制发给你的 AI Agent）

```text
请帮我在当前 Linux 服务器上部署开源项目 UMD-Web（基于 link-downloader 的 Docker Web 下载器）：
仓库地址：https://github.com/RiSASic/umd-web

请严格按以下要求与安全约束执行：
1. 环境预检：
   - 检查 `docker` 与 `docker compose` 是否可用，检查目标端口（默认 8090，若被占用请先汇报并让我选新端口）。
   - 检查目标部署目录（默认 ~/umd-web，如我指定了其他目录则按指定路径执行）所在磁盘剩余空间。
2. 下载官方编排与配置模板：
   - 从 https://github.com/RiSASic/umd-web/releases/latest 或 main 分支下载 `compose.yaml` 和 `.env.example`，复制为 `.env`。
   - 不要修改镜像来源，默认使用 `ghcr.io/risasic/umd-web:0.1.0`（支持 Linux AMD64 / ARM64）。
3. 数据目录与非特权权限：
   - 在部署目录下创建 `data`、`downloads`、`runtime` 目录，并确认 UID 1000（容器内 `umd` 用户）具备读写权限（若当前用户非 UID 1000，则执行 `chown -R 1000:1000`）。
4. 安全初始化（必须遵守）：
   - 严禁在 `.env` 中写入弱密码（如 `password`、`12345678`、`admin123`）。
   - 默认保持 `UMD_ADMIN_PASSWORD` 为空，让我首次打开网页时自行设置强密码；若通过 HTTPS 反向代理暴露，提醒我将 `UMD_COOKIE_SECURE` 设为 `1` 并关闭 `/api/events` 缓冲。
5. 可选能力确认（启动前先问我一句）：
   - 是否需要启用可选官方 Telegram Desktop 容器（仅 AMD64，`--profile tg-desktop`）？
   - 是否需要启用可选 X/Twitter 登录浏览器助手（`--profile x-browser`）？
   - 是否需要 Linux Host 网络模式（叠加 `compose.hostnet.yaml`，用于多网卡出口绑定或桥接连不上 Telegram 时）？
6. 启动与验收：
   - 执行 `docker compose up -d`，等待容器进入 healthy 状态。
   - 请求 `http://127.0.0.1:<端口>/api/health` 与 `/api/auth/status`，确认 `status=ok`、`pan_alive=true`、`needs_setup=true`。
   - 最后给我汇总：访问地址、数据与下载目录路径、升级与备份命令，以及如何打开网页完成首次管理员初始化。
```

---

## English Deployment Prompt (Copy & Paste to Your AI Agent)

```text
Please deploy the open-source project UMD-Web (self-hosted Docker Web edition of link-downloader) on this Linux server:
Repository: https://github.com/RiSASic/umd-web

Follow these steps and safety rules strictly:
1. Pre-flight checks:
   - Verify `docker` and `docker compose` are installed and working.
   - Check whether port 8090 (or my custom port) is free; if occupied, ask me before choosing another port.
2. Fetch official Compose & environment files:
   - Download `compose.yaml` and `.env.example` from https://github.com/RiSASic/umd-web (latest release or `main`), and copy `.env.example` to `.env`.
   - Use the official GHCR multi-arch image (`ghcr.io/risasic/umd-web:0.1.0`, supports Linux AMD64 & ARM64).
3. Prepare persistent directories for UID 1000:
   - Create `data`, `downloads`, and `runtime` directories and ensure they are writable by UID 1000 (`umd` non-root user inside the container).
4. Security hardening:
   - NEVER set weak default passwords (like `password` or `12345678`) in `.env`.
   - Leave `UMD_ADMIN_PASSWORD` blank so I can securely initialize the administrator account in the Web UI on first visit.
   - If I put it behind an HTTPS reverse proxy, remind me to set `UMD_COOKIE_SECURE=1` and disable proxy buffering for `/api/events`.
5. Confirm optional profiles before starting:
   - Ask if I want `--profile tg-desktop` (Official Telegram Desktop noVNC relay, `linux/amd64` only), `--profile x-browser` (isolated X/Twitter login helper), or `compose.hostnet.yaml` (Linux host networking).
6. Start & verify:
   - Run `docker compose up -d` and wait until the container is healthy.
   - Verify `GET /api/health` returns `status=ok`, `pan_alive=true`, and `GET /api/auth/status` returns `needs_setup=true`.
   - Report the Web UI URL, host data/download paths, and backup/upgrade commands.
```
