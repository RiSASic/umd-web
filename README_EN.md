# UMD-Web (link-downloader Docker Web Edition)

**English** | [简体中文](./README.md) | [Project Site](https://risasic.github.io/umd-web/) | [Integrations & API Docs](./docs/INTEGRATIONS.md)

A self-hosted Docker Web media & cloud-drive downloader for Linux servers and NAS devices. Paste links from desktop or mobile browsers, inspect stream quality diagnostics, trim or merge clips with FFmpeg, archive to OpenList / WebDAV / local libraries with verification, and connect with Homepage, Jellyfin, Komga, qBittorrent, Aria2, or n8n.

> **Upstream Attribution & Versioning**
> Based on [**MoyerZhang-Claude/link-downloader**](https://github.com/MoyerZhang-Claude/link-downloader), preserving full upstream Git history, copyright notices, and the **GPL-3.0** license.
> - **UMD-Web Version**: `v0.2.0`
> - **Upstream Baseline**: `link-downloader v2.9.7` (commit `19d30db`)

---

## What's New & Core Architecture in v0.2.0

### 1. Upstream v2.9.7 Core Sync
- **UC & Xunlei Cloud Drives**: QR code and website Cookie sign-in (encrypted with AES-256-GCM), share subfolder browsing, and temporary transfer / quota prompts prior to download; Xunlei runs in an isolated ephemeral Chromium session.
- **Qishui Music & Quality Defaults**: Downloads Qishui singles with embedded title, artist, album, and lyrics (member previews labeled clearly); global default resolution setting plus multi-select batch move and record-only removal in the Media Library.
- **Telegram & Extractor Upgrades**: Private chat filtering and batch attachment selection, improved Bilibili / Kuaishou parsing, stream recovery, overseas proxy routing, and fragment merging.

### 2. Protocol-Neutral Integration Hub
- **Scoped API Keys + OpenAPI 3.1**: Issue least-privilege API keys (`tasks:read`, `tasks:write`, `archive:write`, `stats:read`) under **Settings → Integrations**; keys are shown once and stored as prefix + SHA-256 hash. Full v1 schema served at `/api/v1/openapi.json`.
- **Homepage Telemetry Widget**: Privacy-safe `GET /api/v1/stats/summary` endpoint (no titles, file paths, or secrets) ready for Homepage `customapi` widgets.
- **Event-Driven HTTP Actions**: Lifecycle events (`download.*`, `archive.*`, `postprocess.*`, `delegation.submitted`) with built-in presets for Jellyfin, Komga, n8n, and Bark, exponential-backoff retries, and delivery history audit. Disabled by default with zero unsolicited outbound calls.

### 3. Pluggable Archive Pipeline (Verify-Before-Delete)
- **Multi-Target Routing**: Supports **OpenList Native** (chunked streaming upload + async task polling + remote size verification), **WebDAV**, and **Local** (`copy` / `hardlink` / `move`) with priority rules and templated paths.
- **Safe Source Policy & Sidecar Bundles**: Full state machine (`PENDING → UPLOADING → REMOTE_TRANSFERRING → VERIFYING → COMPLETED`); defaults to `keep`, while `delete_after_verify` removes sources only after remote verification passes and source identity is unchanged. Freezes matching NFO/poster/subtitle sidecars into archive bundles and supports one-click archive-only retries.

### 4. Built-In FFmpeg Media Toolbox & Format Diagnostics
- **Multi-Clip Smart Merge**: Select and drag-reorder clips in the Media Library. Matching streams concatenate losslessly; mixed specs prompt for confirmed normalization (unified canvas, 30 fps, H.264 + AAC 48 kHz).
- **Quick & Precise Trim**: Keyframe fast trim or frame-accurate timestamp trim inside a bounded worker queue (`UMD_FFMPEG_THREADS`).
- **Stream Quality Diagnostics**: Format cards display resolution, codec, bitrate, stream layout, and actionable login/cookie hints when sites cap guest quality.

### 5. Standard Sidecar Post-Processing, External Workers & BT Delegation
- **Standard Sidecars**: Generates **Jellyfin** `.nfo` / poster / subtitles, **Komga** `.cbz` archives (natural sort + optional `ComicInfo.xml`), and clean `.md` / `.txt` transcript exports for notes or RAG pipelines.
- **External Processor Plugin Contract**: Shared-volume + one-time callback token (webhook or polling) contract to connect Whisper transcription, OCR, or custom media workers without vendor lock-in. See [docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md).
- **qBittorrent / Aria2 Delegation**: Delegate magnet links or `.torrent` files directly from the home view or REST API to your configured downloaders.

### 6. Unified Design, Traffic Shaping & Container Hardening
- **Light / Dark / OLED Pure Black + Mobile UI**: Consistent responsive design with media thumbnail grid, HTTP 206 Range playback, and SHA-256 verification.
- **Traffic & Network Controls**: Global speed cap, normal/alternative presets, weekday & cross-midnight scheduler, per-task limits, free-disk protection, per-platform proxies, and Linux multi-NIC source binding.
- **Container Stability & Security**: Non-root UID `1000`, `init: true` zombie reaping, `shm_size: 512m` for Chromium stability, mandatory strong admin setup on first run, AES-256-GCM encryption at rest, and hot SQLite backup / restore / upgrade / rollback scripts.

---

## Screenshots (Sanitized Demo)

| Home Parse & Quality Diagnostics (Light) | Media Library & Video Merge Modal |
| :---: | :---: |
| ![Home Parse and Quality Diagnostics](docs/assets/v020-home-diagnostics.png) | ![Media Library and Merge](docs/assets/v020-library-merge.png) |

| Integration Hub (API / Archive / Actions / Workers) | OLED Pure Black Theme |
| :---: | :---: |
| ![Integrations Hub](docs/assets/v020-integrations-hub.png) | ![OLED Theme](docs/assets/v020-oled-dark.png) |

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

Open `http://<your-server-ip>:8090/` in your browser and complete the **first-run administrator setup** (minimum 8 characters; common weak passwords are rejected automatically).

To customize ports (`UMD_PORT`, default `8090`) or directories (`UMD_DATA_DIR`, `UMD_DOWNLOAD_DIR`, `UMD_TMP_DIR`), edit `.env` and run `docker compose up -d`.

### Deploy with an AI Agent

Using **Antigravity, Claude Code, Codex CLI, Cursor, or Windsurf**? Copy the deployment prompt from [docs/AI_AGENT_DEPLOY_PROMPT.md](./docs/AI_AGENT_DEPLOY_PROMPT.md) so your AI agent handles pre-flight checks, UID 1000 permissions, Compose startup, and health verification safely.

---

## Homepage Widget Configuration

Issue a `stats:read`-only API key under **Settings → Integrations → API Keys**, set `HOMEPAGE_VAR_UMD_KEY` in your Homepage container environment, and add the following block to `services.yaml`:

```yaml
- Downloads:
    - UMD-Web:
        href: http://your-server-ip:8090/
        widget:
          type: customapi
          url: http://umd-web:8090/api/v1/stats/summary
          headers:
            X-API-Key: "{{HOMEPAGE_VAR_UMD_KEY}}"
          mappings:
            - field: downloading
              label: Downloading
            - field: queued
              label: Queued
            - field: completed_today
              label: Done Today
            - field: archive_failed
              label: Archive Failed
            - field: postprocess_running
              label: Processing
```

See [docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md) for complete OpenList, WebDAV, Jellyfin, Komga, qBittorrent, Aria2, n8n, and External Processor examples.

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
- **Host Network Mode (Linux)** — for physical NIC interface binding or direct Telegram connectivity:
  ```bash
  curl -fsSLO https://raw.githubusercontent.com/RiSASic/umd-web/main/compose.hostnet.yaml
  docker compose -f compose.yaml -f compose.hostnet.yaml up -d
  ```
  *(Set `UMD_HOST_NETWORK=1` in `.env` so `upgrade.sh` and `rollback.sh` preserve host networking.)*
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

# Rollback (when downgrading across schema versions, supply the pre-upgrade backup)
./scripts/rollback.sh umd-web:rollback ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz
```

---

## Documentation & License

- Integrations & External Processor Protocol: [docs/INTEGRATIONS.md](./docs/INTEGRATIONS.md)
- FAQ & Troubleshooting: [docs/FAQ.md](./docs/FAQ.md)
- Changelog: [CHANGELOG.md](./CHANGELOG.md)
- Third-Party Licenses: [THIRD_PARTY_LICENSES.md](./THIRD_PARTY_LICENSES.md)
- License: **GPL-3.0-only** ([LICENSE](./LICENSE)), preserving upstream copyrights of [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader).
