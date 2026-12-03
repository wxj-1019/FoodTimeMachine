# 食光机 · 公网部署指南

> 本文档面向将「食光机」（基于 Footprint 二次开发）部署到公网服务器的场景，
> 涵盖高德地图 Key 申请、生产配置清单、Docker + HTTPS 部署与安全加固核对。

---

## 1. 前置条件

- 一台公网 VPS（1 核 1G 起步即可），已安装 Docker 与 Docker Compose
- 一个域名（用于 HTTPS 与 CORS 白名单）
- 高德开放平台账号（申请地图 Key，免费）

---

## 2. 高德地图 Key 申请（附近觅食功能必需）

「附近觅食」依赖高德 **Web 服务** API（周边搜索 v3/place/around）：

1. 打开 [高德开放平台](https://lbs.amap.com/)，注册并完成**个人开发者实名认证**（免费）
2. 进入「控制台」→「应用管理」→「我的应用」→ **创建新应用**（应用名随意，如"食光机"）
3. 为该应用**添加 Key**：
   - 服务平台选择 **Web服务（REST API）** ⚠️ 不要选"Web端(JS API)"
4. 复制生成的 Key（32 位字符串）
5. 将 Key 填入配置（二选一）：
   - `.env` 文件：`AMAP_KEY=你的Key`
   - 或运行后在「设置」页 → 地图配置中填写（存储于服务器 runtime_secrets.json）

**配额说明**：个人认证开发者 Web 服务每日 5000 次配额，个人使用绰绰有余；
超出需企业认证或购买配额包。百度/腾讯地图同理支持（`MAP_PROVIDER` 切换）。

---

## 3. 生产环境 `.env` 配置清单

```bash
cp .env.example .env
```

必改项：

| 变量 | 说明 | 示例 |
|------|------|------|
| `FLASK_ENV` | 保持 `production` | `production` |
| `JWT_SECRET_KEY` | **必须设置**，随机长字符串（不设则自动生成但重启后全员下线） | `openssl rand -hex 32` 生成 |
| `CORS_ORIGINS` | 正式域名白名单 | `https://food.example.com` |
| `DB_TYPE` | 生产建议 `postgres`（可选，默认 sqlite 也够个人用） | `sqlite` |
| `STORAGE_PROVIDER` | 图片存储（个人用 `local` 即可） | `local` |
| `AMAP_KEY` | 高德 Web 服务 Key（见上节） | `xxxxxxxx` |
| `ADMIN_USERNAMES` | 管理员用户名（逗号分隔，可提权任意账号） | `yourname` |
| `RATELIMIT_STORAGE_URI` | 限流存储；Compose 默认注入 `redis://redis:6379/0`，直接运行可留空用 `memory://` | `redis://redis:6379/0` |

**注册开关**：`.env` 中 `ALLOW_REGISTRATION=false` 可关闭注册。
建议流程：先开放注册创建自己的账号（**首个注册用户自动成为管理员**），
再关闭注册防止陌生人注册。当 `FLASK_ENV=production` 且注册仍开启时，应用启动日志会输出
安全警告，提醒建号完成后关闭注册；默认值保持不变，不会自动关闭。

---

## 4. Docker 部署

### 默认 SQLite（个人使用）

```bash
# 克隆代码并配置 .env 后：
docker compose up -d --build

# 验证
curl http://localhost/api/health
```

SQLite 数据持久化在 `./data`，图片持久化在 `./backend/uploads`，升级时保留这两个目录。

**限流与 Redis**：默认 `docker-compose.yml` 会同时启动 `redis:7-alpine` 服务，
应用通过 `RATELIMIT_STORAGE_URI=redis://redis:6379/0` 使用它，并等待 Redis 健康后再启动。
Redis 仅保存限流计数（`--save "" --appendonly no`，不落盘），容器重启后计数清零，不影响业务数据；
`requirements.txt` 已包含 `redis` 客户端。

直接运行 Python 或使用其他编排且未配置 `RATELIMIT_STORAGE_URI` 时保持 `memory://`；
配置了但 Redis 不可用/无法连接时，应用会记录警告并自动回退到 `memory://`，不会启动失败。
注意 `memory://` 的计数只在单进程内准确，多 worker / 多实例部署应配置可用的 Redis。

### PostgreSQL（生产/多用户）

应用镜像已包含 `psycopg2` 驱动。仓库提供独立 override，**不改变默认 SQLite 部署**，也不会把 PostgreSQL 的 5432 端口暴露到公网。

1. 在 `.env` 中设置强随机 `POSTGRES_PASSWORD`、`JWT_SECRET_KEY`，并按需设置：
   ```bash
   POSTGRES_DB=foodtime_machine
   POSTGRES_USER=footprint_user
   POSTGRES_PASSWORD=替换为强随机密码
   ```
2. 叠加启动：
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d --build
   docker compose -f docker-compose.yml -f docker-compose.postgres.yml ps
   ```
3. PostgreSQL 数据保存在 Compose 命名卷 `postgres-data`，图片仍在 `./backend/uploads`。

使用已有 PostgreSQL 服务或直接运行 Python 时，安装驱动并完整配置连接，不能只修改 `DB_TYPE`：

```bash
pip install psycopg2-binary==2.9.9
```

```bash
DB_TYPE=postgres
DB_HOST=数据库地址
DB_PORT=5432
DB_NAME=foodtime_machine
DB_USER=footprint_user
DB_PASSWORD=强随机密码
DB_CONNECT_TIMEOUT=10
DB_SSLMODE=require
```

`DB_NAME` 在 PostgreSQL 模式中是数据库名，不是 SQLite 文件路径。公网数据库建议 `require` 或 `verify-full`；只有可信的 Compose 内部网络才使用 `disable`。

**自动迁移与备份**：首次访问数据库时，应用会在 PostgreSQL 事务内幂等建表、补充缺失列并迁移旧 `payload` 结构；多 worker 通过数据库锁串行迁移。首次为旧库补充 `is_admin` 时，仅回填最早注册用户。迁移失败会整体回滚并记录错误，不会以不完整 schema 继续处理该请求。升级前仍必须先备份：

```bash
# PostgreSQL 逻辑备份（在部署目录执行）
docker compose -f docker-compose.yml -f docker-compose.postgres.yml \
  exec postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > footprint-pg-backup.sql
```

SQLite → PostgreSQL 是两种数据库之间的数据搬迁，**不包含在自动 schema 迁移中**；不要直接切换 `DB_TYPE` 并期待旧 SQLite 数据自动出现。跨库搬迁前应另行导出、转换并核对记录与媒体文件。

### 浏览器本地模式迁移到 PostgreSQL

如果旧数据只存在于浏览器的 localStorage/IndexedDB（页面显示「本地免装模式」），它**不在 SQLite 中**，不能通过 `pg_dump` 或复制 `footprint.db` 迁移。仓库提供只读快照导出器和本机事务迁移工具。

1. **先导出，再切换云端配置**。打开仍能看到旧数据的食光机页面，按 F12 进入 Console，将 `scripts/export_browser_local.js` 的全部内容粘贴执行。浏览器会下载 `foodtime-browser-snapshot-*.json`。脚本没有网络请求，不修改 localStorage/IndexedDB，也不导出登录 Token 或 API/存储密钥。
2. 准备空 PostgreSQL 数据库和 schema，启动应用并注册目标账号。业务表必须为空；若已有数据，工具会停止而不会覆盖。
3. 先执行 dry-run（`--owner` 是刚注册的目标用户名）：
   ```bash
   python -I scripts/migrate_browser_to_postgres.py \
     --snapshot /完整路径/foodtime-browser-snapshot.json \
     --owner 你的用户名 \
     --name foodtime_machine \
     --dry-run
   ```
   如旧记录还引用服务器 `/uploads/...` 文件，追加 `--source-uploads /旧uploads目录`。dry-run 不写数据库、不创建照片文件。
4. 确认记录、费用、特性和照片数量，且 `conflicts`、`unresolved` 均为空后执行同一命令，仅将 `--dry-run` 改为 `--apply`。默认包含演示记录；明确不需要时添加 `--exclude-demo`。
5. 工具保留记录/费用 ID、revision、时间与 JSON 内容，按 SHA-256 去重照片，并在同一 PostgreSQL 事务中写入和核验。成功后重跑同一快照会显示 `already_migrated`；失败会回滚数据库并清理本次新建的照片文件。
6. 独立核对 PostgreSQL 数据后，再把应用 `.env` 切换到 PostgreSQL 并启动验证。**不要删除原浏览器数据或快照**；它们仍是回滚备份。

快照包含个人记录与照片，请按敏感数据保管。原始 outbox、IndexedDB meta、费用和来源审计保存在目标用户的 `browser_migration_audit` 特性中；安全偏好保存在 `browser_preferences`。浏览器认证状态不会迁移，地图/存储/AI 密钥需手工重新配置。

### 全量灾备 ZIP 的隔离恢复

管理后台 `GET /api/admin/backup/full` 可导出记录、关联费用、扩展特性、有效分享链接（含密码哈希而非明文）及本地媒体。建议按下列步骤在与生产隔离的空环境演练，不要首次就直接恢复到正式库：

1. 在源站使用管理员账号下载 ZIP，并妥善保管；其中包含个人数据及可复用的分享密码哈希。
2. 准备独立的目标数据库和空的本地上传目录。PostgreSQL 应使用单独的临时数据库，不能直接指向正式库；SQLite 应使用新的 `DB_NAME` 路径。目标需启动为独立实例并注册目标管理员账号。
3. **先做 dry-run 预演**，确认不会写入任何记录、费用、特性、分享或媒体：
   ```bash
   curl -H "Authorization: Bearer 目标管理员Token" \
     -F "file=@/完整路径/footprint_backup.zip" \
     "http://隔离目标地址/api/admin/restore/full?dry_run=1"
   ```
   核对响应中的 `records` / `features` / `expenses` / `share_links` / `media` 各组 `would_*` 计数与 `conflicts`；`details.media` 会列出具体会覆盖、补齐或保留的文件名。
4. 确认预演结果符合预期后执行真实恢复（去掉 `dry_run`）：
   ```bash
   curl -H "Authorization: Bearer 目标管理员Token" \
     -F "file=@/完整路径/footprint_backup.zip" \
     http://隔离目标地址/api/admin/restore/full
   ```
5. 新备份会先在内存中完成全 ZIP CRC、JSON 类型/数量和 manifest 数量检查，再检查所有应收录媒体的存在性、字节数与 SHA-256。任何预检失败均返回 `400`，不会写入目标业务数据或媒体。旧备份没有 manifest/checksum 时仍可恢复，但响应的 `checksum_status=unavailable`，只能在来源可信时接受。
6. 真实恢复会先把媒体写入 `uploads/.restore-*` 暂存目录，数据库全部写完后才按需发布；只有被本次实际恢复/更新的记录引用、或目标缺失的文件才会替换，其余同名文件及缩略图保持原样并计入 `media_skipped_existing`。暂存目录结束后自动清理。
7. 核对响应中的 `records_restored`、`features_restored`、`expenses_restored`、`share_links_restored`、`media_restored`。`missing_media` 或任一 `skipped_*` 非空时 `partial=true`，不能视为完整恢复；`message` 也会提示核对。若返回 `500`，响应携带 `success=false`、`partial=true`、`stage` 与已真实积累的进度计数/`staged_not_published`，据此判断失败位置并核对目标数据后再重试。
8. 通过目标 API 和业务页面逐项验证记录与费用的 `record_id` 关联、特性内容、分享过滤条件和原分享密码，并读取图片核对字节数/SHA-256。确认无误前保留源库、原上传目录和 ZIP，不切换生产流量。

**限制与恢复边界：**

- 只打包和恢复记录引用的本地媒体；外部 URL 与标记为云存储的 metadata 不会变成本地文件，云对象需按提供商另行备份。账号、用户密码和运行时密钥也不在该 ZIP 中。
- `media_count` 是实际收录数，`expected_media_count` 包含源站导出时已缺失的文件；`missing_media` 非空的备份本身不完整，但其余媒体仍会校验。
- 已存在记录走更新路径，冲突会列入 `skipped_records`；已有费用和分享令牌会跳过，不覆盖，也不会复活已撤销分享。
- **恢复仍非跨数据库与文件系统的原子事务**。媒体暂存与延后发布避免了“数据库失败但已覆盖正式媒体”的常见情况，但数据库写入、媒体发布和 ACL 登记仍不是一个事务；磁盘满、数据库故障或进程中断可能留下部分结果且不会自动回滚。恢复前仍需独立数据库备份，失败后依据响应 `stage`/计数/日志检查再重试。
- 此 ZIP 不能替代 SQLite 数据目录/上传目录备份，也不能替代 PostgreSQL `pg_dump` 加上传目录备份。

### 媒体孤儿回收（reclaim）

`POST /api/admin/media/reclaim` 会清理**未被任何记录引用**、且超过保护期的本地原图、缩略图缓存与媒体登记行。建议先用 dry-run 核对，再接入 cron：

```bash
# 1) 预演：只统计，不删除
curl -X POST -H "Authorization: Bearer 管理员Token" \
  "http://目标地址/api/admin/media/reclaim?dry_run=1&min_age_days=7"

# 2) 确认 would_delete_count / bytes_reclaimable 合理后执行
curl -X POST -H "Authorization: Bearer 管理员Token" \
  -H "Content-Type: application/json" \
  -d '{"min_age_days":7}' \
  http://目标地址/api/admin/media/reclaim
```

- 保护期默认读取环境变量 `MEDIA_ORPHAN_MIN_AGE_DAYS`（默认 `7` 天）；查询参数/JSON 的 `min_age_days` 可覆盖，负值按 `0` 处理。
- 只有存储层引用检查明确返回 `False` 才会删除，删除前还会立即复查；引用查询异常会保留文件并计入 `errors`。原图已缺失时仍会清理缩略图与登记行。
- 建议 cron 每天低峰执行一次，并保留 dry-run 的 `would_delete_count` 日志；接口单项失败只报告不中断，不会影响其他媒体。
- 示例 cron（04:10 执行，日志保留 30 天）：
  ```cron
  10 4 * * * curl -fsS -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
    -H "Content-Type: application/json" -d '{"min_age_days":7}' \
    https://food.example.com/api/admin/media/reclaim >> /var/log/footprint-reclaim.log 2>&1
  ```

### 缩略图资源与并发

本地缩略图按需生成并缓存于 `backend/uploads/.thumbnails/`，可用环境变量约束资源占用：

- `IMAGE_MAX_PIXELS`（默认 `80000000`）：解码前允许的最大像素数，超限请求返回 `422`；
- `THUMBNAIL_MAX_CONCURRENCY`（默认 `2`）：同时生成缩略图的请求上限，等待超时返回 `422`；
- `THUMBNAIL_CACHE_MAX_FILES`（默认 `2000`）：缓存 `.webp` 文件数量上限，超出后按修改时间从旧到新清理。

### 启用 HTTPS

1. 将证书放入 `nginx/ssl/`（fullchain.pem + privkey.pem，
   可用 [acme.sh](https://github.com/acmesh-official/acme.sh) 免费签发）
2. 取消 `docker-compose.yml` 中 nginx 服务的两行注释：
   ```yaml
   - "443:443"
   # - ./nginx/ssl:/etc/nginx/ssl:ro
   ```
3. 在 `nginx/nginx.conf` 的 `http` 块内追加 443 server（示例）：
   ```nginx
   server {
       listen 443 ssl;
       http2 on;
       server_name food.example.com;

       ssl_certificate     /etc/nginx/ssl/fullchain.pem;
       ssl_certificate_key /etc/nginx/ssl/privkey.pem;

       client_max_body_size 50m;

       location / {
           proxy_pass http://app:5000;
           proxy_set_header Host $host;
           proxy_set_header X-Real-IP $remote_addr;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
       }
   }
   ```
4. `docker-compose up -d` 重启生效，记得把 `CORS_ORIGINS` 更新为 https 域名

---

## 5. 安全加固核对清单

- [ ] `JWT_SECRET_KEY` 已设置强随机值
- [ ] 管理后台已有 RBAC：仅**首个注册用户**或 `ADMIN_USERNAMES` 指定账号可访问 `/api/admin/*`（其他人 403）
- [ ] 建号完成后 `ALLOW_REGISTRATION=false`
- [ ] HTTPS 已启用，`CORS_ORIGINS` 限定为正式域名
- [ ] 服务器防火墙仅放行 80/443（Docker 的 5000 端口不应直接暴露公网，可从 compose 中移除 `ports: "5000:5000"` 改用内网）
- [ ] 定期备份：SQLite 备份 `./data` 与 `./backend/uploads`；PostgreSQL 使用 `pg_dump` 备份数据库，并单独备份 `./backend/uploads`。管理后台的全量灾备 ZIP 不能替代 PostgreSQL 逻辑备份

---

## 6. 功能与账号说明

| 功能 | 说明 |
|------|------|
| 附近觅食 | 需浏览器定位权限 + 高德 Key；定位失败自动回退到地图中心搜索 |
| 只读分享 | 好友无需注册即可浏览；带密码的分享图片访问同样需要密码 |
| 管理后台 | 登录管理员账号后从右上角进入 |

## 7. 常见问题

**Q: 附近觅食报「地图 API Key 未配置」**
A: `.env` 的 `AMAP_KEY` 未填或服务未重启；或在设置页运行时配置。

**Q: 地图标记与实际位置偏差几百米**
A: GPS 坐标（WGS-84）与高德瓦片（GCJ-02）差异，新版本已内置自动转换；
旧数据如仍有偏差可重新编辑保存该记录。

**Q: 忘记管理员是谁**
A: 首个注册的用户；或在 `.env` 设置 `ADMIN_USERNAMES=某账号` 后重启，该账号即获得管理员权限。

**Q: 分享链接到聊天软件时预览图不显示**
A: `frontend/index.html` 里的 `og:image` / `twitter:image` 默认是相对路径 `icons/icon-512.svg`。
部分平台要求绝对地址，部署到正式域名后把这两处改成 `https://你的域名/icons/icon-512.svg` 即可；
需要指定规范链接时再补 `og:url`。

**Q: 地图区域显示「地图 SDK 未能加载」**
A: 地图 SDK 现在在首次展开地图时才从 CDN 加载，不再阻塞首屏。服务器无法访问 unpkg / jsDelivr 时只有地图受影响，记录、搜索与保存照常可用。
