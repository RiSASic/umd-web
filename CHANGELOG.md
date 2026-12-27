# Changelog

All notable changes to **UMD-Web** are documented in this file.
UMD-Web uses its own semantic version (`v0.x.y`) while explicitly tracking the upstream [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader) baseline.

---

## [v0.2.0] - 2026-12-27

**Upstream baseline / 上游基线**: `MoyerZhang-Claude/link-downloader` `v2.9.7` (`19d30db`)

### Highlights / 版本亮点
- **上游 v2.9.7 核心同步 / Upstream v2.9.7 Sync**: UC & Xunlei cloud drives with encrypted login and temporary transfer prompts, Qishui Music metadata & lyrics embedding, Telegram private chat filtering & batch attachments, default quality preferences, and history multi-select batch operations.
- **协议中立开放联动底座 / Protocol-Neutral Integration Hub**: Scoped REST API keys (`tasks:read`, `tasks:write`, `archive:write`, `stats:read`), OpenAPI 3.1 schema (`/api/v1/openapi.json`), privacy-safe Homepage telemetry (`/api/v1/stats/summary`), and event-driven HTTP Actions (Jellyfin / Komga / n8n / Bark presets).
- **可插拔归档流水线 / Pluggable Archive Pipeline**: OpenList Native, WebDAV, and Local storage targets with priority routing, remote verification before optional source deletion (`delete_after_verify`), sidecar bundling, and archive-only retries.
- **内置媒体工具箱与后处理 / Built-In Media Toolbox & Post-Processing**: Queued FFmpeg lossless/re-encoded merge and keyframe/exact trim, stream quality diagnostics, Jellyfin NFO / poster / subtitle sidecars, Komga CBZ packaging, Markdown/TXT transcript export, External Processor Plugin contract, and qBittorrent / Aria2 delegation.
- **容器稳定性与统一视觉 / Container Hardening & Unified UI**: `init: true`, `shm_size: 512m` for Chromium stability, non-root UID 1000, and unified Light / Dark / OLED themes across desktop and mobile.

### Added / 新增
- **Cloud Drives & Extractors**:
  - UC & Xunlei share subfolder navigation, AES-256-GCM encrypted login state, ephemeral Chromium session for Xunlei, and temporary transfer / quota prompts.
  - Qishui Music single downloads with embedded title, artist, album, and lyrics, plus member preview labeling.
  - Telegram private chat filtering and batch attachment selection.
  - Global default resolution preference and Media Library multi-select (batch move section, record-only delete).
- **Integrations & REST API (SQLite Schema 12)**:
  - Scoped API keys (shown once, stored as prefix + SHA-256 hash) and `/api/v1/openapi.json`.
  - `GET /api/v1/stats/summary` for Homepage `customapi` widgets without leaking titles, paths, or credentials.
  - OpenList Native (chunked PUT + async task polling + `fs/get` verification), WebDAV, and Local (`copy` / `hardlink` / `move`) archive targets, routing rules, rate limits, and archive-only retries.
  - Event-driven HTTP Actions with Jellyfin, Komga, n8n, and Bark presets, SSRF/LAN opt-in guardrails, and exponential backoff delivery history.
- **Media Toolbox, Post-Processing & Delegation (SQLite Schema 13)**:
  - Multi-clip drag-reorder FFmpeg merge (lossless stream copy or confirmed normalization) and single-clip keyframe/exact trim with bounded worker queue and `UMD_FFMPEG_THREADS`.
  - Stream quality diagnostics on parse cards (resolution, codec, bitrate, stream layout, account hints).
  - Standard sidecar processors: Jellyfin `.nfo`/poster/subtitles, Komga `.cbz` (`ComicInfo.xml`), and `.md`/`.txt` transcript export, with synchronized sidecar archiving.
  - Protocol-neutral External Processor Plugin contract (shared volume + one-time callback token or polling) and `postprocess.completed`, `postprocess.failed`, `delegation.submitted` events.
  - qBittorrent & Aria2 magnet/torrent delegation from Web UI and `POST /api/v1/delegate`.

### Changed & Fixed / 改进与修复
- Synced upstream Bilibili / Kuaishou parsing, stream recovery, overseas proxy routing, and fragment merging.
- Enabled `init: true` and `shm_size: 512m` in `compose.yaml` and `compose.build.yaml` to prevent zombie processes and Chromium `/dev/shm` crashes.
- Aligned integration settings, media tool modals, and archive action menus with native UMD controls across all 6 viewport × theme combinations (Desktop/Mobile × Light/Dark/OLED).
- SQLite schema automatically migrates incrementally (`10 → 11 → 12 → 13`) without rewriting existing history rows.

### Upgrade Guide from v0.1.0 / 从 v0.1.0 升级指南
1. **先执行在线热备 / Back up before upgrading**:
   ```bash
   ./scripts/backup.sh
   ```
   *(Default backup covers SQLite DB, config, and encrypted secrets; media files are excluded by default.)*
2. **同步最新 `compose.yaml` 与镜像标签 / Sync `compose.yaml` & image tag**:
   - Ensure `compose.yaml` includes `init: true` and `shm_size: 512m` under `services.umd-web`.
   - Update `UMD_IMAGE=ghcr.io/risasic/umd-web:0.2.0` in `.env`.
   - If you use host networking (`compose.hostnet.yaml`), set `UMD_HOST_NETWORK=1` in `.env` so `upgrade.sh` and `rollback.sh` preserve host mode.
3. **启动并自动迁移 / Start & auto-migrate**:
   - Keep your existing `./data` volume and `./data/secrets/master.key`.
   - Run `./scripts/upgrade.sh` (or `docker compose up -d`). On first boot, UMD-Web automatically upgrades SQLite to **Schema 13** without enabling any external integrations by default.
4. **回滚说明 / Rollback note**:
   - Rolling back from `v0.2.0` (Schema 13) to `v0.1.0` requires restoring the pre-upgrade backup:
     ```bash
     ./scripts/rollback.sh umd-web:rollback ./data/backups/umd-web-backup-YYYYMMDD-HHMMSS.tar.gz
     ```

---

## [v0.1.0] - 2026-12-15

**Upstream baseline**: `MoyerZhang-Claude/link-downloader` `v2.8.1` (`55027f1`)

### Added
- **Docker Web Architecture**:
  - FastAPI backend (`web_backend/`) with SSE real-time updates (sequence replay + `Last-Event-ID`), HTTP 206 Range media streaming, and stdio RPC bridge to the upstream Go `pan-engine`.
  - Vue 3 + TypeScript responsive Web UI (`web_frontend/`) supporting both desktop (`1440px+`) and mobile (`390px`) viewports, plus Light / Dark / OLED themes.
- **Security & First-Run Initialization**:
  - Removed weak default administrator passwords; first startup enforces secure Web UI initialization and rejects common weak passwords.
  - PBKDF2-HMAC-SHA256 (300,000 iterations) password hashing, hashed session tokens, CSRF header enforcement (`X-UMD-API`), login rate limiting, and proxy-aware SSRF protection.
  - AES-256-GCM encryption at rest (`secrets/`) for site cookies, outbound proxy credentials, and Telegram sessions.
- **Download Control & Network Management**:
  - Shared global download rate limiter across Python `yt-dlp`, Go HTTP/Pan, and Telegram engines, with normal/alternative speed presets and weekday/cross-midnight scheduling.
  - Per-task speed caps, concurrency limits, free-disk-space protection, staging directory for unfinished files, authorized download root management with symlink/traversal protection, per-platform proxies, and Linux NIC/source-IP binding.
- **Telegram Multi-Route Integration**:
  - Public channel parser (`t.me/s/<channel>`), Windows `tdata` import with Zip-Slip protection, native MTProto login, and optional isolated Official Telegram Desktop noVNC companion service (`--profile tg-desktop`, `linux/amd64`).
- **Docker Engineering & CI/CD**:
  - Multi-stage `Dockerfile` supporting `linux/amd64` and `linux/arm64` with non-root UID `1000` execution and `HEALTHCHECK`.
  - Standalone `compose.yaml`, `compose.hostnet.yaml`, `compose.build.yaml`, `.env.example`, and portable `scripts/{backup,restore,upgrade,rollback}.sh`.
  - GitHub Actions CI (Python/Frontend/Go tests, Docker smoke test, Trivy scan) and tag-triggered GHCR multi-arch release with SPDX SBOM and SLSA build provenance attestation.
