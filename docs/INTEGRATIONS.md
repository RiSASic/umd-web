# UMD-Web v0.2.0 开放联动

适用于 link-downloader v2.9.7 基线。设置 → 开放联动包含 API 密钥、存储节点、路由规则、事件动作、归档与投递。首次升级不会自动创建密钥、连接服务或归档存量文件。

## 鉴权与 REST

管理员通过现有会话管理配置，写入还需 `X-UMD-API: 1`。在管理页按用途签发不同的随机密钥，复制一次后妥善保管。库中仅保存前缀和 SHA-256 摘要，支持最近使用时间与吊销。外部请求使用 `Authorization: Bearer <key>` 或 `X-API-Key: <key>`，不在 URL 传密钥。请使用 HTTPS 或隔离的可信网络。无效密钥返回 401，权限不足返回 403。

| 方法和路径 | 权限 | 用途 |
| --- | --- | --- |
| GET /api/v1/openapi.json | 公开 | 仅 v1 路由与模型 |
| POST /api/v1/parse | tasks:write | 单个 HTTP(S) 媒体链接，返回标题、平台、作者、时长、options。解析会写入解析历史 |
| POST /api/v1/tasks | tasks:write | 解析后排队，202 返回 id、status。显式指定 target_id 或 rule_id 另需 archive:write |
| GET /api/v1/tasks?limit=50&offset=0 | tasks:read | items，包含实时任务与历史，limit 最大 200 |
| GET /api/v1/tasks/{id} | tasks:read | 进度、速度、分区及 archives 数组 |
| POST /api/v1/tasks/{id}/archive | archive:write | 202 返回 job_id。传 {} 优先重试失败归档，否则按规则入队 |
| GET /api/v1/stats/summary | stats:read 或管理员会话 | 九个数值字段，无标题、路径、凭据 |

```bash
base=http://umd-web:8090
# 在调用方安全地设置 UMD_KEY 和 MEDIA_URL，勿向公共日志打印
curl -fsS -H "X-API-Key: $UMD_KEY" "$base/api/v1/stats/summary"
curl -fsS -H "X-API-Key: $UMD_KEY" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.org/video","quality":"720p","partition_id":1,"rule_id":1}' "$base/api/v1/tasks"
curl -fsS -H "X-API-Key: $UMD_KEY" -H 'Content-Type: application/json' \
  -d '{}' "$base/api/v1/tasks/h-42/archive"
```

请替换 URL 和 ID。`quality` 可为 default、best、720p 等高度上限或 audio，也可设 `audio_only: true`。省略分区沿用下载器分区。解析超时约 90 秒，外部调用方应留足时间。媒体解析入口面向单个视频或音乐链接，网盘分享与 Telegram 仍走原有浏览和选取流程。`h-42` 代表历史记录 42，实时任务优先使用服务返回的 ID。节点和规则 ID 在管理页可见。`target_id` 与 `rule_id` 二选一，直接指定节点采用 keep + skip，移动节点必须显式指定规则。指定规则会强制选用该规则，省略时按匹配条件选择。

## Homepage

将以下组并入 `services.yaml`，将 URL 改为 Homepage 能访问的地址，并在 Homepage 容器环境中设置仅有 `stats:read` 的 `HOMEPAGE_VAR_UMD_KEY`。参见 [customapi](https://gethomepage.dev/widgets/services/customapi/)。

```yaml
- 下载服务:
    - UMD-Web:
        href: http://umd-web:8090/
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
```

另有 `failed`、`speed_bps`（字节/秒）、`archive_pending`、`archive_uploading`（含转存和核验）与 `disk_free_bytes`。今日完成以容器当地午夜后的下载记录及独立网盘完成任务计算，删除记录会影响数量。

## 存储节点和路由

以下 JSON 对应管理表单字段。管理员也可通过 `POST /api/integrations/targets`、`/api/integrations/rules`、`/api/integrations/actions` 配置。管理接口不接受外部 API Key。凭据和动作的 URL、Headers、正文一起使用现有 AES-256-GCM 主密钥保护。节点基础地址和公开地址必须不含秘密。请备份并保护 `/data/secrets/master.key` 和数据库。

```json
{
  "name":"OpenList","type":"openlist","base_url":"http://openlist:5244",
  "public_url":"https://files.example.org","auth_mode":"token",
  "credentials":{"token":"REPLACE_ME"},"default_path":"/媒体/UMD",
  "as_task":true,"allow_lan":true,"max_concurrency":1,"speed_limit_kbps":0
}
```

如使用账号密码，将 auth_mode 改为 password，credentials 改为含 username、password 的对象。使用 [OpenList 哈希登录](https://github.com/OpenListTeam/OpenList/blob/v4.2.10/internal/model/user.go)，401 刷新一次。静态令牌过期需编辑节点。哈希登录仍需保护传输。账号需要列目录、创建目录、上传、查看任务和读取文件元信息权限。先在管理页测试连接、浏览、新建测试子目录，再启用规则。请将默认路径指向已挂载的存储下级，部分后端禁止写虚拟根目录。

- OpenList 逐级 mkdir，PUT /api/fs/put 按 128 KiB 读盘，指定 File-Path、Content-Length、As-Task 和 Overwrite。默认轮询 [上传任务](https://github.com/OpenListTeam/OpenList/blob/v4.2.10/server/handles/task.go) 的 info?tid，再用 fs/get 核对大小。网关需允许大请求体。仅在明确支持同步上传时关闭 As-Task。
- WebDAV 的 base_url 例如 `https://cloud.example.org/remote.php/dav/files/alice`。basic 使用 username 和应用密码 password，token 使用 Bearer。需支持 PROPFIND、MKCOL、PUT 和 HEAD 返回 Content-Length。
- Local 的 base_url 例如 `/downloads/library`。外部目录须先绑定到容器、加入 `UMD_ALLOWED_DOWNLOAD_ROOTS` 并给 UID 1000 写权限。copy 写入临时文件后原子发布，hardlink 要求同一文件系统，move 通过复制、核验再移除源文件实现。服务端公开链接前缀必须与目标目录映射一致。

```json
{
  "name":"视频入库","priority":10,"match_partition_id":1,"match_site":"","match_ext":"mp4",
  "target_id":1,"path_template":"{partition}/{site}/{YYYY-MM}",
  "local_policy":"keep","conflict_policy":"rename_suffix"
}
```

分区 ID 留空、站点和扩展名留空表示不限。各项同时满足，优先级数字小者先，取首条启用规则。路径另支持 {title}、{artist}、{album}，模板是目录，自动追加源文件名。空元数据回退到下划线，禁止路径穿越。全局归档并发默认 2，节点默认 1，速率 KB/s 为 0 表示不限。只处理已完成、可读且非空的普通文件，图集目录不自动打包。

`PENDING → UPLOADING → REMOTE_TRANSFERRING → VERIFYING → COMPLETED`。同步上传省略远端转存阶段。失败进入 `ARCHIVE_FAILED` 并保留源文件，重启中断的归档也需确认后重试。媒体库及归档与投递支持仅重试归档，按文件重新上传，不重下媒体。历史卡片可复制路径、复制链接、在目标站打开。请先用 keep 测试。

- keep 保留源文件。staging_only 只清理由驱动管理的临时副本，流式上传无中间文件时与 keep 效果相同。
- delete_after_verify 仅在写入 COMPLETED 后且源文件身份未变化时尝试删除。大小校验不等于校验和比对。skip 遇同名且等长视为已存在，永不清理源文件。大小不同则失败，需检查远端后再重试。rename_suffix 自动加编号，overwrite 会替换目标。
- 部署前请先运行 `./scripts/backup.sh`。默认备份排除媒体，执行删除策略前应另有媒体备份。Schema 12 仅增加 Web 表，回滚镜像可保留旧表及新表，无需覆盖数据库。

## HTTP Action

在事件动作选择预设、替换地址和授权头、选择事件及分区，再添加并启用。默认阻止非公网地址，可信 Docker 服务名和局域网地址需勾选允许内网。不跟随重定向，拒绝非 HTTP(S)、URL 内嵌账号及链路本地地址。GET 无正文，POST / PUT 支持 JSON 对象或数组。无正文填 null。变量仅在 JSON 字符串值中替换，不执行表达式。动作会向配置的目标披露所选数据，请按需删减字段。

| 预设 | 配置 |
| --- | --- |
| Jellyfin | POST `http://jellyfin:8096/Library/Refresh`，Headers 为 `{"X-Emby-Token":"REPLACE_ME"}`，正文 null。先让 Jellyfin 能读取目标媒体库 |
| Komga | POST `http://komga:25600/api/v1/libraries/{library_id}/scan`，手工替换书库 ID，Headers 为 `{"Authorization":"Basic REPLACE_ME"}`，正文 null |
| n8n | 创建 POST Webhook，激活工作流，将生产 URL 填入通用 Webhook 预设，按需设置 X-API-Key |
| Bark | POST `https://api.day.app/push`，JSON 填 device_key、title、body。避免将本地路径发给公共服务 |

```json
{
  "name":"Webhook","events":["download.completed","download.failed","archive.completed","archive.failed"],
  "method":"POST","url":"http://n8n:5678/webhook/umd","allow_lan":true,
  "headers":{"X-API-Key":"REPLACE_ME"},"timeout_sec":10,
  "body_template":{"event":"{{event}}","task_id":"{{task_id}}","title":"{{title}}","site":"{{site}}",
    "file_path":"{{file_path}}","remote_path":"{{remote_path}}","public_url":"{{public_url}}","partition":"{{partition}}"}
}
```

刷新媒体库通常只订阅 archive.completed。外部接收方应允许重复投递，按任务、事件及路径去重。非 2xx 或连接失败分别在 2、4、8 秒后重试，最多 4 次，管理页显示最近 50 条投递及尝试次数。内置预设仅生成配置，服务端不依赖对应产品。

## 扩展规划与回归

- Stage 2 预留 `control.PostProcessor` 与 `DownloadDelegate`。规划 NFO、封面、字幕、CBZ、RAG 文本和 qBittorrent / Aria2 委托。
- Stage 3 计划复用密钥权限、control 和 Hub 接入原生 MCP，以及提供 n8n → WeKnora、Stirling-PDF OCR 编排模板。这两个阶段都未上线。
- 隔离运行 `docker run --rm --network none -w /work -e PYTHONPATH=/app -v "$PWD/scripts:/app/scripts:ro" umd-web:v0.2.0 python -m unittest discover -s /app/scripts`。Mock 仅监听回环。正式切换前另用热备副本和 8091 核对数据库、登录及页面，勿挂载生产媒体。
