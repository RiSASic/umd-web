# Third-Party Licenses & Notices

**UMD-Web** is licensed under the **GNU General Public License v3.0 (GPL-3.0)** (see [LICENSE](./LICENSE)) and is a derivative work based on:

- **link-downloader** — https://github.com/MoyerZhang-Claude/link-downloader (GPL-3.0, upstream baseline `v2.8.1`)

The Docker images and application bundle or depend on the following major open-source components:

| Component | Usage | License |
|---|---|---|
| [Python](https://www.python.org/) | Runtime | PSF-2.0 |
| [FastAPI](https://fastapi.tiangolo.com/) / [Uvicorn](https://www.uvicorn.org/) | Web API & ASGI server | MIT / BSD-3-Clause |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Video & media extraction | Unlicense |
| [FFmpeg](https://ffmpeg.org/) | Media muxing, thumbnails & probing | GPL / LGPL |
| [Deno](https://deno.com/) | JavaScript runtime for yt-dlp-ejs | MIT |
| [Telethon](https://github.com/LonamiWebs/Telethon) / [opentele2](https://pypi.org/project/opentele2/) | Telegram MTProto & tdata adapter | MIT |
| [cryptography](https://cryptography.io/) | AES-256-GCM encryption at rest | Apache-2.0 / BSD-3-Clause |
| [Vue 3](https://vuejs.org/) / [Vite](https://vite.dev/) | Web frontend framework & bundler | MIT |
| [gotd/td](https://github.com/gotd/td) | Go Telegram MTProto client | MIT |
| [anacrolix/torrent](https://github.com/anacrolix/torrent) | Go BitTorrent / Magnet engine | MPL-2.0 |
| [noVNC](https://novnc.com/) / [x11vnc](https://github.com/LibVNC/x11vnc) / [Openbox](http://openbox.org/) | Optional companion container display relay | MPL-2.0 / GPL-2.0 |
| [Telegram Desktop](https://github.com/telegramdesktop/tdesktop) | Optional `umd-tg-desktop` companion container | GPL-3.0 with OpenSSL exception |
| [Firefox ESR](https://www.mozilla.org/firefox/) | Optional `umd-x-browser` companion container | MPL-2.0 |
| [Noto CJK Fonts](https://github.com/notofonts/noto-cjk) | CJK rendering in containers | OFL-1.1 |

Full SPDX SBOM artifacts (`*.spdx.json`) are generated automatically and attached to every GitHub Release.
