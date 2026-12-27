# UMD-Web（link-downloader Docker Web 版）

[English](./README_EN.md) | **简体中文** | [项目主页 / Project Site](https://risasic.github.io/umd-web/) | [开放联动与 API 文档](./docs/INTEGRATIONS.md)

把好用的一站式媒体与网盘下载器搬进 Linux 服务器 / NAS 的浏览器里：电脑和手机打开网页就能粘贴链接、选画质、做裁剪合并、自动归档到 OpenList / WebDAV / Jellyfin / Komga，并支持 Homepage 遥测与外部工作流联动。

> **上游致谢与版本说明**
> 本项目基于开源项目 [**MoyerZhang-Claude/link-downloader**](https://github.com/MoyerZhang-Claude/link-downloader) 进行 Linux Docker 化、Web 端移植与开放生态扩展，保留完整上游 Git 历史与 **GPL-3.0** 开源许可证。
> - **UMD-Web 版本**：`v0.2.0`
> - **上游基线版本**：`link-downloader v2.9.7`（commit `19d30db`）

---

## v0.2.0 核心特性与差异化架构

### 1. 上游 v2.9.7 核心同步
- **UC 与迅雷云盘**：支持扫码或官网 Cookie 登录（AES-256-GCM 加密保存）、分享链接子目录浏览、下载前临时转存与剩余空间提示；迅雷采用隔离的临时 Chromium 会话。
- **汽水音乐与画质偏好**：支持汽水音乐单曲下载并内嵌歌名、歌手、专辑与歌词（会员试听自动标明）；支持全局默认清晰度、历史媒体库本页多选、批量移分区与仅删记录。
- **Telegram 增强与解析修复**：支持私聊筛选与附件批量勾选（Go 引擎私聊可独立登录）、B 站 / 快手解析与流恢复优化、海外代理与分段合并稳定性提升。

### 2. 协议中立的开放联动底座
- **Scoped API Key + OpenAPI 3.1**：在「设置 → 开放联动」按用途签发限权 API Key（`tasks:read`、`tasks:write`、`archive:write`、`stats:read`），明文仅展示一次，库内仅存前缀与 SHA-256 摘要；暴露 `/api/v1/openapi.json` 供第三方客户端与自动化平台接入。
- **Homepage 实时遥测卡片**：提供脱敏聚合接口 `GET /api/v1/stats/summary`（不含标题、路径或凭据），一键接入 Homepage 仪表盘。
- **事件驱动 HTTP Action**：支持 `download.*`、`archive.*`、`postprocess.*`、`delegation.submitted` 生命周期事件，内置 Jellyfin / Komga / n8n / Bark 预设，支持指数退避重试与投递历史审计，默认关闭且不向外发包。

### 3. 可插拔归档流水线（校验后删源防误删）
- **多目标存储路由**：支持 **OpenList Native**（分块流式上传 + 异步任务轮询 + 远端大小校验）、**WebDAV** 与 **Local**（copy / hardlink / move），按分区、站点、扩展名优先级路由与模板路径自动归档。
- **防误删与 Bundle Sidecar**：完整状态机 `PENDING → UPLOADING → REMOTE_TRANSFERRING → VERIFYING → COMPLETED`；默认保留源文件（`keep`），`delete_after_verify` 仅在核验通过且源文件身份未变时删源；归档自动携带同名 NFO / 封面 / 字幕附件，失败可直接在媒体库「仅重试归档」。

### 4. 内置 FFmpeg 轻量媒体工具箱与画质诊断
- **多选智能合并**：在媒体库勾选多段视频并拖拽排序，参数一致时默认无损流复制合并；规格不一致时给出明确提示，确认后按首段画布统一分辨率/帧率/音轨重编码。
- **单视频快速裁剪**：支持关键帧极速裁剪与精准时间戳裁剪，有界任务队列与线程数限制（`UMD_FFMPEG_THREADS`）。
- **画质诊断提示**：解析卡片展示分辨率、编码、码率、流类型（单流/音视频分离），对受限低画质给出账号登录或 Cookie 提示。

### 5. 标准 Sidecar 后处理、外部处理器契约与下载委托
- **标准 Sidecar 产物**：内置生成 **Jellyfin** 兼容 `.nfo` / 封面 / 字幕、**Komga** 兼容 `.cbz`（自然排序 + 可选 `ComicInfo.xml`）及面向笔记/RAG 的 `.md` / `.txt` 字幕文稿。
- **External Processor Plugin 协议**：通过共享目录 + 一次性回调令牌（Webhook 回调或轮询），协议中立对接 Whisper 字幕转写、OCR、画质修复等外部 Worker，详见 [docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md)。
- **qBittorrent / Aria2 外部委托**：首页与 API 均支持将磁力链接或 `.torrent` 种子直接委托给已配置的 qBittorrent / Aria2 实例。

### 6. 统一设计语言、下载控制与容器运维
- **深色 / 浅色 / OLED 纯黑 + 移动端适配**：桌面端与手机端统一交互，支持媒体库封面网格、HTTP 206 在线播放、SHA-256 校验。
- **精细流量与网络控制**：全局限速、普通/备用双档位、按星期/跨午夜定时切速、单任务限速、磁盘空间保护、分平台代理与 Linux 多网卡出口绑定。
- **容器稳定性与安全加固**：非特权用户（UID `1000`）、`init: true` 防止僵尸进程、`shm_size: 512m` 保障 Chromium 稳定性；首次打开强制初始化强密码管理员账号，所有凭据采用 AES-256-GCM 加密落盘，附带在线热备 / 恢复 / 升级 / 回滚脚本。

---

## 界面预览（脱敏演示）

| 首页解析与画质诊断（浅色） | 媒体库多选与视频合并弹窗 |
| :---: | :---: |
| ![首页解析与画质诊断](docs/assets/v020-home-diagnostics.png) | ![媒体库与视频合并](docs/assets/v020-library-merge.png) |

| 开放联动控制台（API / 归档 / 动作 / 处理器） | OLED 纯黑主题对比 |
| :---: | :---: |
| ![开放联动面板](docs/assets/v020-integrations-hub.png) | ![OLED 纯黑主题](docs/assets/v020-oled-dark.png) |

---

## 30 秒快速开始（Docker Compose）

支持 **Linux AMD64** 和 **Linux ARM64**（树莓派、ARM 服务器、飞牛 / 群晖 / 威联通 NAS 等）。

### 1. 准备目录并下载配置文件

```bash
mkdir -p umd-web && cd umd-web
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.yaml
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/.env.example
cp .env.example .env
```

### 2. 创建数据目录并设置权限（UID 1000）

容器默认以非特权用户 `umd`（UID `1000`）运行，先建好目录避免权限报错：

```bash
mkdir -p data downloads runtime
sudo chown -R 1000:1000 data downloads runtime
```

> 如果你的宿主机当前用户本身就是 UID `1000`（`id -u`），则无需执行 `sudo chown`。

### 3. 启动服务

```bash
docker compose up -d
```

等待几秒后，浏览器访问 `http://<your-server-ip>:8090/`：
- **首次打开**会进入「初始化管理员」页面，设置用户名和强密码（至少 8 位，自动拒绝弱口令）。
- 修改端口或挂载目录：编辑 `.env` 中的 `UMD_PORT`、`UMD_DATA_DIR`、`UMD_DOWNLOAD_DIR`、`UMD_TMP_DIR`，重新执行 `docker compose up -d` 即可。

### 懒人方式：让 AI Agent 帮你一键部署

如果你在用 **Antigravity / Claude Code / Codex CLI / Cursor / Windsurf**，直接复制 [docs/AI_AGENT_DEPLOY_PROMPT.md](./docs/AI_AGENT_DEPLOY_PROMPT.md) 中的提示词，AI 会自动完成环境预检、UID 1000 权限设置、容器启动与健康检查。

---

## Homepage 遥测卡片配置示例

在「设置 → 开放联动 → API 密钥」签发一个仅有 `stats:read` 权限的密钥，在 Homepage 容器环境变量中设置 `HOMEPAGE_VAR_UMD_KEY`，然后将以下片段加入 `services.yaml`：

```yaml
- 下载服务:
    - UMD-Web:
        href: http://your-server-ip:8090/
        widget:
          type: customapi
          url: http://umd-web:8090/api/v1/stats/summary
          headers:
            X-API-Key: "{{HOMEPAGE_VAR_UMD_KEY}}"
          mappings:
            - field: downloading
              label: 下载中
            - field: queued
              label: 排队
            - field: completed_today
              label: 今日完成
            - field: archive_failed
              label: 归档失败
            - field: postprocess_running
              label: 后处理中
```

更多 OpenList / WebDAV / Jellyfin / Komga / qBittorrent / Aria2 / n8n / External Processor 完整接入示例，请查阅 [docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md)。

---

## 可选功能与进阶用法

### 1. 启用官方 Telegram Desktop 容器（仅 AMD64）

```bash
docker compose --profile tg-desktop up -d
```

> 官方 Telegram Desktop Linux 二进制仅提供 `linux/amd64`，容器默认隔离在 Docker 内部网桥，不向宿主机暴露 VNC 端口，必须登录 UMD-Web 后通过受鉴权反代访问。

### 2. 启用独立 X / Twitter 登录辅助浏览器

```bash
docker compose --profile x-browser up -d
```

### 3. Linux Host 网络模式（多网卡绑定 / 直连优化）

```bash
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.hostnet.yaml
docker compose -f compose.yaml -f compose.hostnet.yaml up -d
```

> 使用 Host 网络时建议在 `.env` 设置 `UMD_HOST_NETWORK=1`，使 `upgrade.sh` / `rollback.sh` 自动沿用 Host 网络模式。

### 4. 从源码本地构建

```bash
git clone https://github.com/RiSASic/umd-web.git
cd umd-web
cp .env.example .env
mkdir -p data downloads runtime
docker compose -f compose.yaml -f compose.build.yaml up -d --build
```

---

## 备份、恢复、升级与回滚

项目 `scripts/` 目录自带运维脚本（自动读取 `.env` 中的路径与端口）：

```bash
# 1. 在线热备（SQLite 在线备份接口，默认仅备配置/数据库/凭据；加 --with-media 包含下载文件）
./scripts/backup.sh

# 2. 一致性恢复（自动校验 SQLite 完整性、停容器、清理 WAL/SHM、恢复权限并重启）
./scripts/restore.sh ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz

# 3. 安全升级（升级前自动备份并将旧镜像标记为 umd-web:rollback）
#    先更新 .env 中的 UMD_IMAGE，并同步最新 compose.yaml（含 init: true 与 shm_size: 512m）
./scripts/upgrade.sh

# 4. 一键回滚（若回滚至旧 Schema 版本，需同时传入升级前的热备包）
./scripts/rollback.sh umd-web:rollback ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz
```

---

## 常见问题（FAQ）

完整排查指南见 [docs/FAQ.md](./docs/FAQ.md)：

1. **为什么 Telegram Go 引擎需要自己填 `api_id` / `api_hash`？**
   仓库不包含任何内置或共享的 Telegram 凭据。可免费在 [my.telegram.org](https://my.telegram.org) 申请个人凭据填入 `.env`，或直接使用公开频道解析 / `tdata` 导入 / 可选官方 Telegram Desktop 容器。
2. **反代到 HTTPS 后登录状态留不住？**
   在 `.env` 中设置 `UMD_COOKIE_SECURE=1` 并重启；反代需透传 `Host`、`X-Forwarded-Proto` 并对 `/api/events` 关闭缓冲（Nginx 配置 `proxy_buffering off;`）。
3. **如何授权额外磁盘 / NAS 目录？**
   在 `compose.yaml` 的 `volumes` 挂载如 `- /srv/media:/downloads/media`，容器内自动识别并受路径安全边界保护。
4. **公网部署安全建议**
   强烈建议配合 HTTPS 反代（Caddy / Nginx / Traefik）或 WireGuard / Tailscale 访问，避免明文 HTTP 暴露在公网。

---

## 文档、更新日志与许可证

- 开放联动与插件协议：[docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md)
- 常见问题：[docs/FAQ.md](./docs/FAQ.md)
- 更新日志：[CHANGELOG.md](./CHANGELOG.md)
- 第三方组件许可证：[THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md)
- 本项目遵循 **GNU General Public License v3.0 (GPL-3.0)**，详见 [LICENSE](./LICENSE)。
- 原始桌面端与安卓端版权归上游作者 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader) 及贡献者所有。请遵守平台条款与当地法律法规，仅用于合法的个人学习与备份用途。
