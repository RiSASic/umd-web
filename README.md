# UMD-Web（link-downloader Docker Web 版）

[English](./README_EN.md) | **简体中文**

把好用的一站式媒体与网盘下载器搬进 Linux 服务器 / NAS 的浏览器里：电脑和手机打开网页就能粘贴链接、选画质、看进度、在线播视频，不再依赖桌面端。

> **上游致谢与版本说明**
> 本项目基于开源项目 [**MoyerZhang-Claude/link-downloader**](https://github.com/MoyerZhang-Claude/link-downloader) 进行 Linux Docker 化与 Web 端移植，保留完整上游 Git 历史与 **GPL-3.0** 开源许可证。
> - **UMD-Web 版本**：`v0.2.0`
> - **上游基线版本**：`link-downloader v2.9.7`（commit `19d30db`）

---

## 它能干什么？

简单说，就是把「找工具下视频 + 找客户端下网盘 + 下 Telegram 频道文件 + 管限速和目录」合成了一个自托管网页应用：

- **媒体工具箱** 在媒体库勾选多段视频，拖拽排序后无损合并。规格不一致时可确认重编码。单片支持关键帧或精准裁剪。解析卡片展示编码、分辨率、码率、流类型与账号提示。
- **后处理与委托** 在开放联动配置 NFO、封面、字幕、CBZ、Markdown / TXT、外部 Worker 和带附件的归档。首页可将磁力或种子交给 qBittorrent / Aria2。默认关闭删源，外部节点须自行配置。
- **开放联动** 在「设置 → 开放联动」签发限权 API Key、查看遥测、配置 OpenList / WebDAV / 本地归档和事件 HTTP 请求。媒体库支持查看远端路径和仅重试归档。默认不向第三方发送请求。参见 [接口、Homepage 卡片与接入示例](docs/INTEGRATIONS.md)。容器使用 init、512 MiB 共享内存和 UID 1000。
- **v0.2.0** 支持汽水音乐单曲及内嵌歌名、歌手、专辑和歌词。会员试听会标明。可在「设置 → 下载与网络」选择默认清晰度，媒体库支持本页多选、批量移分区和仅删记录。
- **UC 与迅雷** 在「设置 → 账号与授权 → 网盘」扫码或输入官网 Cookie。迅雷使用临时 Chromium 会话，官网可能要求再次验证。登录状态以 AES-256-GCM 加密保存。粘贴分享链接后可进入子目录，下载前请查看临时转存和空间提示。只在可信网络或 HTTPS 下登录。
- **Telegram** 可筛选私聊、批量选择附件。引擎私聊需独立登录 Go 引擎账号。旧版升级保留原数据卷与主密钥，首次启动自动将历史库升级到版本 13。切换前请运行 `./scripts/backup.sh`，默认不包含媒体。主机网络部署在 `.env` 设 `UMD_HOST_NETWORK=1`，让升级和回滚脚本沿用网络模式。
- **视频 / 图文 / 直播解析下载**：复用上游 Python + `yt-dlp` + FFmpeg + Deno 核心，支持 B 站（含电视端/网页端扫码登录、合集选集、弹幕）、YouTube、抖音、X/Twitter 等主流站点。
- **网盘 + BT / 磁力引擎**：内置上游 Go `pan-engine`，支持百度网盘、夸克、123 云盘、Mega、PikPak 扫码/账号登录与直链下载，以及 BT 种子 / 磁力链接下载。
- **Telegram 多方式支持**：
  - 公开频道免登录浏览与下载（`t.me/s/<频道>`）；
  - 导入 Windows `tdata` 或原生 MTProto 扫码/手机号登录（AES-256-GCM 本地加密保存）；
  - 可选独立 **官方 Telegram Desktop 容器**（内网 noVNC 接力，仅需浏览器即可操作）；
  - 支持通过环境变量注入个人 `api_id` / `api_hash` 启用 Go 引擎 Telegram 下载。
- **像 qBittorrent 一样的下载控制**：全局限速、普通/备用双档位、按星期/跨午夜定时切速、单任务限速、并发数控制、磁盘剩余空间保护、未完成暂存目录分离、按平台独立代理与 Linux 多网卡出口绑定。
- **桌面 + 手机自适应界面**：还原上游清爽设计，支持深色 / 浅色 / OLED 纯黑主题、媒体库封面网格预览、HTTP 206 在线播放视频、SHA-256 校验。
- **安全与可维护性**：
  - 首次打开网页强制初始化管理员账号（拒绝弱口令），PBKDF2-HMAC-SHA256 哈希 + CSRF 校验 + 登录限流；
  - Cookie、代理密码、Telegram Session 等敏感数据全部使用 AES-256-GCM 加密落盘；
  - 容器以非特权用户（UID `1000`）运行，内置健康检查与 SQLite 在线热备 / 恢复 / 回滚脚本。

---

## 界面预览

| 桌面端（1440×900） | 移动端（390×844） |
| :---: | :---: |
| ![桌面端主界面](docs/screenshots/desktop-home.png) | ![移动端主界面](docs/screenshots/mobile-home.png) |

| 下载与流量设置 | 首次安全初始化 |
| :---: | :---: |
| ![下载与限速设置](docs/screenshots/desktop-settings.png) | ![管理员初始化](docs/screenshots/first-run-setup.png) |

---

## 30 秒快速开始（Docker Compose）

支持 **Linux AMD64** 和 **Linux ARM64**（树莓派、ARM 服务器、飞牛/群晖/威联通 NAS 等）。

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

> 如果你的宿主机当前用户本身就是 UID `1000`（查看命令 `id -u`），则不需要执行 `sudo chown`。

### 3. 启动服务

```bash
docker compose up -d
```

等待几秒后，浏览器访问 `http://<你的服务器IP>:8090/`：
- **首次打开**会进入「初始化管理员」页面，设置你自己的用户名和强密码（至少 8 位，系统会自动拦截 `password` / `12345678` 等弱密码）。
- 想改端口或路径？编辑 `.env` 里的 `UMD_PORT`、`UMD_DATA_DIR`、`UMD_DOWNLOAD_DIR`、`UMD_TMP_DIR`，然后 `docker compose up -d` 即可。

### 懒人方式：让 AI Agent 帮你一键部署

如果你在用 **Antigravity / Claude Code / Codex CLI / Cursor / Windsurf**，可以直接复制 [docs/AI_AGENT_DEPLOY_PROMPT.md](./docs/AI_AGENT_DEPLOY_PROMPT.md) 里的提示词发给它，AI 会自动完成环境检查、目录权限设置、容器启动和健康检查，且严格遵守「不设弱密码、非特权运行」安全规范。

---

## 可选功能与进阶用法

### 1. 启用官方 Telegram Desktop 容器（仅 AMD64）

默认 `docker compose up -d` 只启动轻量主服务 `umd-web`。如果需要内嵌官方 Telegram Desktop 客户端，加一个 profile 即可：

```bash
docker compose --profile tg-desktop up -d
```

> 说明：官方 Telegram Desktop Linux 二进制仅提供 `linux/amd64`，因此该可选服务不支持 ARM64；容器默认隔离在 Docker 内部网桥，不向宿主机暴露 VNC 端口，必须登录 UMD-Web 后通过受鉴权的反代访问。

### 2. 启用独立 X / Twitter 登录辅助浏览器

```bash
docker compose --profile x-browser up -d
```

### 3. 需要绑定宿主机物理网卡，或 Docker 网桥连不上 Telegram？

Linux 服务器可叠加 Host 网络覆盖文件：

```bash
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.hostnet.yaml
docker compose -f compose.yaml -f compose.hostnet.yaml up -d
```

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

- **在线热备**（可在服务运行时执行，使用 SQLite 在线备份接口，默认只备份配置/数据库/加密凭据，加 `--with-media` 可连同下载文件一起打包）：
  ```bash
  ./scripts/backup.sh
  ```
- **一致性恢复**（自动校验 SQLite 完整性、停容器、清理残留 `-wal/-shm`、恢复权限并重启）：
  ```bash
  ./scripts/restore.sh ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz
  ```
- **安全升级**（升级前自动备份，并把旧镜像打上 `umd-web:rollback` 标签）：
  ```bash
  # 先在 .env 中把 UMD_IMAGE 改成新版本号，然后执行：
  ./scripts/upgrade.sh
  ```
- **一键回滚**：
  ```bash
  # 回到仅支持 Schema 12 的 Stage 1 时，需同时恢复切换前的热备。恢复会覆盖备份之后的数据库变更。
  ./scripts/rollback.sh umd-web:rollback ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz
  ```

---

## 常见问题（FAQ）

更多排查细节请查看 [docs/FAQ.md](./docs/FAQ.md)，这里列出最常见的 4 个问题：

1. **为什么 Telegram 有些功能需要自己填 `api_id` / `api_hash`？**
   上游闭源构建时的私有 API 凭据不会也不应该公开进仓库。你可以免费在 [my.telegram.org](https://my.telegram.org) 申请自己的 `api_id`/`api_hash` 填进 `.env`，或者直接使用公开频道免登录解析 / `tdata` 导入 / 可选官方 Telegram Desktop 容器。
2. **反代到 HTTPS 后登录状态留不住怎么办？**
   把 `.env` 里的 `UMD_COOKIE_SECURE=1` 打开并重启容器，反代需透传 `Host`、`X-Forwarded-Proto` 且对 `/api/events` 关闭缓冲（Nginx 加 `proxy_buffering off;`）。
3. **如何授权其他磁盘/NAS 文件夹作为下载目录？**
   在 `compose.yaml` 的 `volumes` 下多挂一行，例如 `- /srv/media:/downloads/media`，无需额外配置，Web 端「设置 → 下载与网络 → 服务器下载目录」会自动识别并受安全边界保护。
4. **公网部署安全吗？**
   默认强制首次初始化强密码，所有敏感配置 AES-256-GCM 加密存储；但仍然强烈建议配合 HTTPS 反代（Caddy / Nginx / Traefik）或 WireGuard / Tailscale 访问，避免明文 HTTP 暴露在公网。

---

## 更新日志与许可证

- 更新日志：[CHANGELOG.md](./CHANGELOG.md)
- 第三方组件许可证：[THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md)
- 本项目遵循 **GNU General Public License v3.0 (GPL-3.0)**，详见 [LICENSE](./LICENSE)。
- 原始桌面端与安卓端项目版权归上游作者 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader) 及贡献者所有。请遵守相关平台服务条款与当地法律法规，仅用于合法的个人学习与备份用途。
