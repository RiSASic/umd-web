# UMD-Web (link-downloader Docker Web Edition)

**English** | [简体中文](./README.md)

A self-hosted Docker Web media & cloud-drive downloader for Linux servers and NAS devices. Paste a link from your desktop or phone browser, pick a quality, monitor progress, and stream downloaded videos — no desktop client required.

> **Upstream Attribution & Versioning**
> Based on [**MoyerZhang-Claude/link-downloader**](https://github.com/MoyerZhang-Claude/link-downloader), preserving full upstream Git history, copyright notices, and the **GPL-3.0** license.
> - **UMD-Web Version**: `v0.2.0`
> - **Upstream Baseline**: `link-downloader v2.9.7` (commit `19d30db`)

---

## Features

- **Media tools** let you reorder clips and join matching streams without re-encoding. Confirm normalization for mixed formats or trim a single clip by keyframe or exact timestamp. Format cards show resolution, codec, bitrate, stream layout and account diagnostics when available.
- **Post-processing** supports NFO, posters, subtitles, CBZ, Markdown and text, shared-volume workers, and verified companion uploads. The home screen can delegate magnets or torrent files to qBittorrent and Aria2. Deleting source clips is opt-in.
- **Integrations** under Settings provide scoped API keys, JSON telemetry, OpenList / WebDAV / local archives and event-driven HTTP actions. Library cards expose remote links and archive-only retries. No destinations are enabled by default. See the [API, Homepage widget and examples](docs/INTEGRATIONS.md). The container uses init, 512 MiB of shared memory and UID 1000.
- **v0.2.0** downloads Qishui singles and embeds title, artist, album and lyrics when available. Previews are labeled. Set a default resolution under download settings. Select multiple library rows to move them between sections or remove records while keeping files.
- **UC and Xunlei** support QR or website Cookie login in the cloud accounts panel. Xunlei runs a temporary Chromium session and may require verification. Login state is encrypted using AES-256-GCM. Paste a share link, browse subfolders and review temporary transfer and quota prompts before downloading. Sign in over HTTPS or a trusted network.
- **Telegram** supports private chats and batch attachment selection. The Go engine requires its own Telegram login. Keep the data volume and master key when upgrading. The first start migrates history to schema 13. Run `./scripts/backup.sh` first. Media is excluded by default. For host networking, set `UMD_HOST_NETWORK=1` in `.env` so upgrade and rollback scripts keep that mode.
- **Video / Gallery / Live Stream Downloader**: Built on the upstream Python core (`yt-dlp` + FFmpeg + Deno) supporting Bilibili (QR login, playlists, danmaku), YouTube, Douyin, X/Twitter, and hundreds of sites.
- **Cloud Drive & BitTorrent Engine**: Bundles the upstream Go `pan-engine` for Baidu Netdisk, Quark, 123Pan, Mega, PikPak, plus BitTorrent / Magnet links.
- **Flexible Telegram Support**:
  - Public channel browsing & download without login (`t.me/s/<channel>`);
  - Windows `tdata` import and native MTProto QR/phone login (stored with AES-256-GCM encryption);
  - Optional isolated **Official Telegram Desktop** companion container via authenticated noVNC;
  - Optional user-supplied `UMD_TG_API_ID` / `UMD_TG_API_HASH` for Go engine Telegram downloads.
- **Traffic Shaping & Download Controls**: Global download limit, normal/alternative speed presets, weekday & cross-midnight scheduler, per-task limit, concurrency cap, free-disk-space protection, staging directory for unfinished files, per-platform proxies, and Linux multi-NIC source IP / interface binding.
- **Responsive Desktop & Mobile UI**: Light / Dark / OLED themes, media library thumbnail grid, HTTP 206 Range in-browser playback, and SHA-256 verification.
- **Security & Operations**:
  - No weak default password — enforces secure administrator initialization on first visit;
  - PBKDF2-HMAC-SHA256 password hashing, CSRF protection, login rate limiting, and AES-256-GCM encryption at rest for cookies, proxy credentials, and Telegram sessions;
  - Non-root container execution (UID `1000`), built-in `HEALTHCHECK`, and hot SQLite backup / restore / upgrade / rollback scripts.

---

## Screenshots

| Desktop (1440×900) | Mobile (390×844) |
| :---: | :---: |
| ![Desktop Home](docs/screenshots/desktop-home.png) | ![Mobile Home](docs/screenshots/mobile-home.png) |

| Download & Traffic Settings | First-Run Admin Setup |
| :---: | :---: |
| ![Settings](docs/screenshots/desktop-settings.png) | ![Admin Setup](docs/screenshots/first-run-setup.png) |

---

## Quick Start (Docker Compose)

Supports **Linux AMD64** and **Linux ARM64**.

### 1. Download `compose.yaml` and `.env.example`

```bash
mkdir -p umd-web && cd umd-web
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.yaml
curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/.env.example
cp .env.example .env
```

### 2. Prepare persistent directories (UID 1000)

```bash
mkdir -p data downloads runtime
sudo chown -R 1000:1000 data downloads runtime
```

*(Skip `sudo chown` if your current user is already UID `1000`.)*

### 3. Start the service

```bash
docker compose up -d
```

Open `http://<your-server-ip>:8090/` in your browser and complete the **first-run administrator setup** (passwords must be at least 8 characters; trivially weak passwords like `password` or `12345678` are rejected).

To customize the port (`UMD_PORT`, default `8090`) or host directories (`UMD_DATA_DIR`, `UMD_DOWNLOAD_DIR`, `UMD_TMP_DIR`), edit `.env` and run `docker compose up -d`.

### Deploy with an AI Agent

Using **Antigravity, Claude Code, Codex CLI, Cursor, or Windsurf**? Copy the ready-to-use deployment prompt from [docs/AI_AGENT_DEPLOY_PROMPT.md](./docs/AI_AGENT_DEPLOY_PROMPT.md) and let your AI agent handle pre-flight checks, UID 1000 permissions, Docker Compose setup, and health verification safely.

---

## Optional Companion Services & Host Networking

- **Official Telegram Desktop Relay (`linux/amd64` only)**:
  ```bash
  docker compose --profile tg-desktop up -d
  ```
- **Isolated X/Twitter Login Browser Helper (`amd64` & `arm64`)**:
  ```bash
  docker compose --profile x-browser up -d
  ```
- **Host Network Mode (Linux)** — useful for physical NIC interface binding or when Docker bridge cannot reach Telegram data centers:
  ```bash
  curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.hostnet.yaml
  docker compose -f compose.yaml -f compose.hostnet.yaml up -d
  ```
- **Build from Source**:
  ```bash
  git clone https://github.com/RiSASic/umd-web.git
  cd umd-web
  cp .env.example .env
  mkdir -p data downloads runtime
  docker compose -f compose.yaml -f compose.build.yaml up -d --build
  ```

---

## Backup, Restore, Upgrade & Rollback

```bash
# Online consistent SQLite & config backup (add --with-media to include downloads)
./scripts/backup.sh

# Integrity-verified restore (stops container, cleans stale WAL/SHM, restores permissions)
./scripts/restore.sh ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz

# Safe upgrade (auto-backups & tags previous image as umd-web:rollback)
./scripts/upgrade.sh

# Stage 1 requires its schema 12 backup. Restoring replaces subsequent DB changes.
./scripts/rollback.sh umd-web:rollback /path/to/pre-upgrade.tar.gz
```

---

## Documentation & License

- FAQ & Troubleshooting: [docs/FAQ.md](./docs/FAQ.md)
- Changelog: [CHANGELOG.md](./CHANGELOG.md)
- Third-Party Licenses: [THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md)
- License: **GPL-3.0-only** ([LICENSE](./LICENSE)), preserving upstream copyrights of [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader).
