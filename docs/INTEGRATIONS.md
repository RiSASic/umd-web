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
| GET /api/v1/stats/summary | stats:read 或管理员会话 | 原有九项及 postprocess_running、postprocess_failed，无标题、路径、凭据 |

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
            - field: postprocess_running
              label: 后处理中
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

分区 ID 留空、站点和扩展名留空表示不限。各项同时满足，优先级数字小者先，取首条启用规则。路径另支持 {title}、{artist}、{album}，模板是目录，自动追加源文件名。空元数据回退到下划线，禁止路径穿越。全局归档并发默认 2，节点默认 1，速率 KB/s 为 0 表示不限。只处理已完成、可读且非空的普通文件，图集目录需要后处理规则先生成 CBZ。

`PENDING → UPLOADING → REMOTE_TRANSFERRING → VERIFYING → COMPLETED`。同步上传省略远端转存阶段。失败进入 `ARCHIVE_FAILED` 并保留源文件，重启中断的归档也需确认后重试。媒体库及归档与投递支持仅重试归档，按文件重新上传，不重下媒体。历史卡片可复制路径、复制链接、在目标站打开。请先用 keep 测试。

- keep 保留源文件。staging_only 只清理由驱动管理的临时副本，流式上传无中间文件时与 keep 效果相同。
- delete_after_verify 仅在写入 COMPLETED 后且源文件身份未变化时尝试删除。大小校验不等于校验和比对。skip 遇同名且等长视为已存在，永不清理源文件。大小不同则失败，需检查远端后再重试。rename_suffix 自动加编号，overwrite 会替换目标。
- 部署前请先运行 `./scripts/backup.sh`。默认备份排除媒体，执行删除策略前应另有媒体备份。Schema 13 增量建表。Stage 1 镜像拒绝 Schema 13，回滚必须配套 Schema 12 热备。请先保存切换后的新增数据。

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

## Stage 2 媒体任务

下载完成后按优先级和 ID 选择第一条启用的后处理规则，依次处理 NFO、文本、CBZ 和 Worker，再进入存储路由。产物不会递归触发处理规则。只希望在文件完整入库后刷新媒体库时，请订阅 `archive.completed`。配置新规则不会回扫旧记录。管理员可在媒体库手动触发。

| /api/v1 下的路径 | 权限 | JSON 示例或返回值 |
| --- | --- | --- |
| POST /media/check | tasks:write | `{"input_ids":[42,43]}` 返回 compatible |
| POST /media/merge | tasks:write | `{"input_ids":[43,42],"filename":"joined.mp4","partition_id":1,"reencode":true,"crf":20,"preset":"fast","auto_archive":true,"delete_sources":false}` |
| POST /media/trim | tasks:write | `{"input_ids":[42],"start_sec":2.5,"end_sec":35,"precise":true}` |
| POST /media/{id}/postprocess | tasks:write | `{"job_type":"sidecar_cbz","input_ids":[42,43],"comic_info":true}` |
| GET /media/jobs 或 /media/jobs/{id} | tasks:read | 最近 100 项或单项，progress 为百分比，output_task_ids_json 是新历史记录 ID 数组的 JSON 字符串 |
| POST /media/jobs/{id}/cancel | tasks:write | 排队或运行中可取消，登记阶段禁止取消 |
| POST /processors/callback/{job_id} | 每任务独立 Token | 见插件协议 |
| POST /delegate | tasks:write | 见下载委托 |

输入 ID 是媒体库整数 history_id，按输入数组顺序拼接。创建任务返回 `{"id":"…"}`。规格相同时复制视频和音频流，规格不同时必须显式同意 reencode，按首段画布等比例缩放、填边，统一为 30 fps、H.264 和 AAC 48 kHz，有声与无声混合时补静音。快速裁剪可能保留起点之前的关键帧。输出放在首个源文件所在目录，partition_id 仅指定媒体库分区。重名不覆盖。队列默认并发 1，设置可调至 4，`UMD_FFMPEG_THREADS` 默认 2。登记前校验视频和 SHA-256，缩略图失败时保留源片。取消仅停止本地工作和结果接收，远端计算可能继续。重启后排队任务继续，在途任务标记失败，请检查目录后再提交。

### Sidecar 与 Jellyfin

媒体库勾选文件后可选 sidecar_nfo、sidecar_text（text_format 为 md 或 txt）、sidecar_cbz 或 external_worker。图集目录只取同层图片，Telegram 同次提交的一组图片在匹配规则下共同打包，也可以手选多图。CBZ 采用自然顺序和 ZIP_STORED，可附 ComicInfo.xml。字幕稿支持 UTF-8 SRT、VTT 和 ASS。NFO 使用本地已有元数据，缺失字段留空，不向外抓取封面。

```text
Movie/
  Movie.mp4
  Movie.nfo
  Movie-poster.jpg
  Movie.zh.srt
  Movie.md
```

在设置 → 开放联动中依次创建以下对象。管理员 JSON 接口需会话 Cookie 和 X-UMD-API 请求头。示例中的 target_id 换成实际编号。Jellyfin 需要已挂载并能读取目标目录，主机网络下请按本机实际访问地址替换服务名。

```json
{
  "/api/integrations/postprocess/rules":{"name":"电影附件","match_ext":"mp4,mkv","priority":10,"enable_nfo":true,"include_sidecars_in_archive":true},
  "/api/integrations/targets":{"name":"电影库","type":"local","base_url":"/downloads/Jellyfin","mode":"copy"},
  "/api/integrations/rules":{"name":"电影入库","target_id":1,"match_ext":"mp4","path_template":"{title}","local_policy":"keep"},
  "/api/integrations/actions":{"name":"刷新电影库","events":["archive.completed"],"method":"POST","url":"http://jellyfin:8096/Library/Refresh","allow_lan":true,"headers":{"X-Emby-Token":"REPLACE_ME"},"body_template":null}
}
```

每个路径分别 POST 对应的对象。存储规则每条匹配一个扩展名。归档入队时冻结同名附件清单，主文件重命名时同步调整附件文件名。逐项核对大小与源文件身份，失败保留本地主文件，远端已传文件可能保留。删除策略只清理主文件。已完成的归档不会自动补传后来生成的附件。

## External Processor Plugin 协议

在开放联动 → 外部处理器注册，或以管理员会话 POST /api/integrations/processors。鉴权头与下载器凭据以现有 AES-256-GCM 主密钥加密。GET /health 应快速返回 2xx。示例节点可改用 polling，内网许可只对可信服务开启。

```json
{"name":"字幕服务","base_url":"http://worker:9000","auth_header":{"Authorization":"Bearer REPLACE_ME"},"allowed_exts_json":["mp4","mkv"],"presets_json":["transcribe"],"output_subdir":"results","callback_mode":"webhook_callback","timeout_sec":3600,"allow_private_net":true}
```

两端使用相同的绝对路径映射。限制 Worker 的共享目录权限，只授权所需输入和任务输出目录。设置 UMD_CALLBACK_BASE_URL 为 Worker 可达的 UMD 地址并重建容器，默认回环地址只能用于同一网络命名空间。不要记录 Token 或在查询参数中传递它。客户端 POST /api/v1/media/42/postprocess 提交 `{"job_type":"external_worker","processor_id":1,"preset":"transcribe"}`。UMD 向节点 POST /jobs，例如

```json
{"job_id":"abc","preset":"transcribe","input_files":[{"path":"/downloads/Movie.mp4","size":12000,"metadata":{"title":"Movie"}}],"output_dir":"/downloads/.umd-abc-xyz/results","callback_url":"http://umd-web:8090/api/v1/processors/callback/abc","callback_token":"ONE_TIME_RANDOM"}
```

节点按 job_id 去重，异步接受后返回 `{"remote_job_id":"job-42"}`。远端 ID 限 ASCII 字母、数字、下划线或短横线。轮询模式在 GET /jobs/job-42 返回下列状态。回调模式向收到的 callback_url POST 同样 JSON，携带 `Authorization: Bearer <callback_token>`。只接受该运行任务的有效密钥，终态后失效。默认单 Uvicorn 进程，回调状态不跨进程共享。

```json
{"status":"running","progress":35}
```

```json
{"status":"completed","progress":100,"output_files":["Movie.transcript.txt"]}
```

失败返回 `{"status":"failed"}`。产物必须已关闭且非空，可传相对文件名或输出目录下的绝对路径。拒绝越界、软链接和多硬链接。结果以文件名发布至首个输入所在目录，避免与现有文件同名。下面是 Python 标准库的回调示例，Worker 应先验证来源、回调地址及共享根目录。

```python
import json
from pathlib import Path
from urllib.request import Request, urlopen

def finish(job, transcript):
    result = Path(job["output_dir"]) / (job["job_id"] + ".txt")
    with result.open("x", encoding="utf-8") as stream:
        stream.write(transcript)
    report = {"status": "completed", "progress": 100, "output_files": [result.name]}
    headers = {"Authorization": "Bearer " + job["callback_token"], "Content-Type": "application/json"}
    request = Request(job["callback_url"], json.dumps(report).encode(), headers)
    with urlopen(request, timeout=10) as response:
        return response.status
```

事件动作增加 postprocess.completed、postprocess.failed、delegation.submitted。正文可填 `{"event":"{{event}}","id":"{{task_id}}","type":"{{output_type}}","files":"{{output_files}}","error":"{{error_msg}}","remote_ref":"{{remote_ref}}"}`。完整的 output_files 占位符保留数组类型。

## qBittorrent / Aria2 下载委托

管理员分别 POST /api/integrations/downloaders 或使用开放联动 → 外部下载器。保存路径以下载器容器视角填写。测试连接读取 qBittorrent 分类或 Aria2 版本。仅启用一个默认节点。

```json
{"name":"本地 BT","type":"qbittorrent","base_url":"http://qbittorrent:8080","credentials":{"username":"REPLACE_ME","password":"REPLACE_ME"},"default_category":"umd","default_save_path":"/downloads/umd","default_tags":"umd","allow_private_net":true,"is_default_bt":true}
```

```json
{"name":"RPC","type":"aria2","base_url":"http://aria2:6800/jsonrpc","credentials":{"token":"REPLACE_ME"},"allow_private_net":true}
```

首页选择「磁力 / 种子委托」。外部调用 POST /api/v1/delegate 传 `{"downloader_id":1,"url":"magnet:?xt=urn:btih:REPLACE_ME","category":"umd","save_path":"/downloads/umd","tags":"umd"}`。也可传 HTTP(S) 种子 URL，上传文件则用 torrent_base64 替换 url，不带 data 前缀。分类和标签仅用于 qBittorrent。/api/v1/tasks 接受相同字段，delegate 为 true 时强制委托，省略时使用默认节点，false 跳过自动委托。委托失败不自动回退本地。历史列表只反映提交结果，不跟踪下载进度。

## 隔离回归

```bash
docker run --rm --network none -w /work -e PYTHONPATH=/app \
  -v "$PWD/scripts:/app/scripts:ro" umd-web:v0.2.0 \
  python -m unittest discover -s /app/scripts
```

Mock 仅监听回环。上线前用热备副本、独立媒体副本和 8091 核对数据库、登录与页面。Stage 3 的原生 MCP 尚未上线。
