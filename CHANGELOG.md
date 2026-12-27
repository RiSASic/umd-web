# Changelog

All notable changes to **UMD-Web** are documented in this file.
UMD-Web uses its own semantic version (`v0.x.y`) while explicitly tracking the upstream [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader) baseline.

## [v0.2.0] - 2026-12-27

Based on link-downloader v2.9.7 (`19d30db`).

- Stage 2 adds queued FFmpeg merge and trim, quality diagnostics, NFO, CBZ, transcript export and verified archive bundles. 新增合并、裁剪、画质诊断、媒体附件、图集打包和字幕导出。
- Added a provider-neutral worker contract, qBittorrent / Aria2 delegation and three lifecycle events. 新增外部处理器、下载委托及事件。Schema 13 adds tables without rewriting Stage 1 rows. Rolling back to Stage 1 requires a compatible snapshot.
- Added [scoped REST access, OpenAPI, telemetry and HTTP actions](docs/INTEGRATIONS.md). Keys are shown once. Action secrets and storage credentials use the existing AES-256-GCM key.
- Added OpenList, WebDAV and local archive jobs with routing, rate limits, remote verification, archive-only retries and library links. Web schema 12 extends schema 11 without rewriting existing records.
- Enabled init and 512 MiB shared memory for Chromium in Compose. No version change or third-party service configuration is required.
- Added UC and Xunlei share navigation, encrypted login state and temporary transfer prompts.
- Added Qishui metadata, Telegram private attachments, history batch operations and resolution preferences.
- Updated Bilibili and Kuaishou parsing, stream recovery and fragment merging. SQLite schema 11 adds two drive sections and a source-specific key for generic pages.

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
