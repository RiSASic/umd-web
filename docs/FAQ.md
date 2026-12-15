# 常见问题 / FAQ

## 1. 首次启动提示「临时目录 /work 不可写」或数据库权限报错
容器为了安全以非特权用户 `umd`（UID `1000`, GID `1000`）运行。请确保宿主机挂载的 `UMD_DATA_DIR`、`UMD_DOWNLOAD_DIR`、`UMD_TMP_DIR` 对 UID `1000` 可写：
```bash
mkdir -p data downloads runtime
sudo chown -R 1000:1000 data downloads runtime
```

## 2. 如何修改默认端口（8090）？
在 `.env` 中设置：
```dotenv
UMD_PORT=9090
```
然后重新执行 `docker compose up -d`。容器内部监听端口、健康检查和宿主机端口映射都会自动同步为 `9090`。

## 3. 默认 Bridge 网络与 Host 网络有什么区别？
- **默认 Bridge（`compose.yaml`）**：推荐大多数用户使用，网络隔离更安全，仅暴露 Web 端口（默认 `8090`），可选的 `tg-desktop` / `x-browser` 容器仅在内网通信。
- **Host 网络（`compose.hostnet.yaml`）**：仅在 Linux 宿主机上需要「绑定具体物理网卡 / 源 IP 出口」，或者宿主机直连 Telegram 正常但 Docker 网桥超时时使用：
  ```bash
  docker compose -f compose.yaml -f compose.hostnet.yaml up -d
  ```

## 4. Telegram 四种方式的区别与限制
| 方式 | 是否需要 `api_id/hash` | 架构支持 | 适用场景 |
|---|---|---|---|
| 公开频道解析（`t.me/s/...`） | 不需要 | AMD64 + ARM64 | 浏览与下载公开频道音视频/图片 |
| `tdata` 导入 / 原生 MTProto | 不需要 | AMD64 + ARM64 | 导入桌面会话或扫码/手机登录，浏览私密频道/群组 |
| 官方 Telegram Desktop 容器 | 不需要 | **仅 AMD64** | 浏览器内操作官方桌面客户端，下载文件自动同步入库 |
| Go `pan-engine` Telegram | 需要个人凭据 | AMD64 + ARM64 | 需在 `.env` 填入自己在 [my.telegram.org](https://my.telegram.org) 申请的 `UMD_TG_API_ID` 和 `UMD_TG_API_HASH` |

> **安全提醒**：本项目不包含任何内置或共享的 Telegram `api_id/hash`、Session 或 `tdata`。所有用户凭据仅加密保存在你自己的 `${UMD_DATA_DIR}/secrets/` 目录中。

## 5. 配合 Nginx / Caddy HTTPS 反向代理
1. 在 `.env` 中启用 `UMD_COOKIE_SECURE=1` 并重启。
2. Nginx 示例配置（关键是关闭 SSE 缓冲并开启 WebSocket 升级）：
   ```nginx
   location / {
       proxy_pass http://127.0.0.1:8090;
       proxy_http_version 1.1;
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_set_header Upgrade $http_upgrade;
       proxy_set_header Connection "upgrade";
       proxy_buffering off;
       proxy_read_timeout 3600s;
   }
   ```

## 6. 忘记管理员密码怎么办？
停止容器后删除 `${UMD_DATA_DIR}/secrets/web_auth.db`（不影响下载历史与其他加密配置），重新启动容器后访问网页即可重新初始化管理员账号。

## 7. 如何验证镜像来源（SBOM 与构建证明）？
每次正式 Release 都会附带 SPDX SBOM 和 GitHub Build Provenance 签名，可用 GitHub CLI 校验：
```bash
gh attestation verify oci://ghcr.io/risasic/umd-web:0.1.0 --owner RiSASic
```
