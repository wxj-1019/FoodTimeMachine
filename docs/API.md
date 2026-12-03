# 足迹 API 文档

## 基础信息

- **Base URL**: `http://localhost:5000/api`
- **Content-Type**: `application/json`
- **字符编码**: UTF-8
- **认证**: 除特别说明外，所有端点均需携带 JWT Token（见 [认证](#认证authentication)）

## 目录

- [认证](#认证authentication)
- [健康检查](#健康检查)
- [记录管理](#记录管理)
- [图片上传](#图片上传)
- [地理编码](#地理编码)
- [运行时配置](#运行时配置)
- [统计数据](#统计数据)
- [费用追踪](#费用追踪)
- [数据导出](#数据导出)
- [城市统计](#城市统计)
- [AI 故事](#ai-故事)
- [批量照片上传](#批量照片上传)
- [错误响应](#错误响应)
- [环境变量](#环境变量)

---

## 认证(Authentication)

除 `POST /api/auth/register`、`POST /api/auth/login`、`GET /api/health` 外，所有 API 端点均要求携带有效 JWT Token。未认证请求返回 `401`：

```json
{
    "error": "未认证，请先登录",
    "code": 401
}
```

**认证方式:**

- 请求头：`Authorization: Bearer <token>`
- Token 有效期默认 24 小时，可通过环境变量 `JWT_EXPIRY_HOURS` 调整
- 签名密钥来自环境变量 `JWT_SECRET_KEY`（生产环境必须设置固定值；未设置时每次启动随机生成，重启后所有 Token 失效）

**受保护图片与媒体鉴权:**

`GET /uploads/<filename>` 提供上传的图片，具备严格的 Owner 级访问控制：

- **权限范围**: 仅允许图片上传者或包含该图片的足迹拥有者访问；未授权访问返回 `403 Forbidden`。
- **认证方式**:
  - `Authorization: Bearer <token>` 请求头（支持主凭证）；
  - `?token=<media_token>` 查询参数：**仅限使用受限短期的 media token**（通过 `GET /api/auth/media-token` 换取），主登录 JWT 禁止在 URL 中传递（直接拦截返回 `401 Unauthorized`），以防浏览器历史与服务端访问日志泄露主凭证。

**本地缩略图变体:**

- `GET /uploads/<filename>?variant=thumb&token=<media_token>` 返回最大边 640px 的 WebP 缩略图，首次请求生成并缓存，旧上传同样适用；无 variant 或 `variant=full` 返回原图，未知变体返回 `400`。
- 分享图片使用同一参数：`GET /api/share/<token>/media/<filename>?variant=thumb&mt=<signed>`。`mt` 的签名内容与有效期不变，记录 JSON 和画廊仍使用原始 URL。
- 认证与 owner/share 权限先于缩略图生成；云存储和外部图片不提供该变体。
- **解压炸弹防护**：`Image.open` 只读取文件头，像素总数超过 `IMAGE_MAX_PIXELS`（默认 `80000000`）时在 EXIF 旋转与缩略图缩放前直接返回 `422`；Pillow 抛出的 `DecompressionBombError` 同样映射为 `422`，不会生成缓存。
- **并发与容量**：同时生成缩略图的请求受 `THUMBNAIL_MAX_CONCURRENCY`（默认 `2`）限制，等待超过 30 秒返回 `422`；`.thumbnails` 缓存按修改时间保留最新的 `THUMBNAIL_CACHE_MAX_FILES`（默认 `2000`）个 `.webp`，超出部分自动清理。
- EXIF 方向为 `1` 或缺失时直接使用原图；其他方向先按 EXIF 旋转再缩放。

**数据隔离:**

每个用户只能访问自己创建的记录、费用与配置；后端按用户 ID 过滤，无法跨用户读取或修改。

### POST /api/auth/register

注册新用户，成功后直接返回 Token。支持通过环境变量 `ALLOW_REGISTRATION=false` 关闭公开注册。

**请求体:**
```json
{
    "username": "traveller",
    "password": "secret1234"
}
```

- `username`: 必填，3-32 个字符
- `password`: 必填，至少 8 个字符

**响应:** `201 Created`
```json
{
    "message": "注册成功",
    "token": "<jwt>",
    "user": {
        "id": "a1b2c3d4...",
        "username": "traveller"
    }
}
```

**错误情况:**
- `400`: 用户名/密码为空、用户名长度不符合要求、密码少于 8 位
- `403`: 系统已关闭公开注册
- `409`: 用户名已存在

### POST /api/auth/login

登录，校验用户名密码并返回 Token。

**请求体:** 同注册（`username` + `password`）

**响应:**
```json
{
    "token": "<jwt>",
    "user": {
        "id": "a1b2c3d4...",
        "username": "traveller"
    }
}
```

**错误情况:**
- `400`: 用户名或密码为空
- `401`: 用户名或密码错误

**登录失败锁定:** 同一账号连续 5 次密码错误后锁定 15 分钟。锁定期间即使密码正确也返回与密码错误完全相同的 `401`：

```json
{
    "error": "用户名或密码错误"
}
```

锁定到期后自动恢复，成功登录会清零失败计数。不存在的用户名始终返回同样的 `401`，且不会产生任何账号记录。

### GET /api/auth/me

获取当前登录用户信息。

**请求头:** `Authorization: Bearer <token>`

**响应:**
```json
{
    "user_id": "a1b2c3d4...",
    "username": "traveller"
}
```

**错误情况:**
- `401`: 未认证或 Token 无效

### GET /api/auth/media-token

为当前登录用户换取用于图片 URL 访问的专用受限只读 Token（`scope=media`）。有效期默认 1 小时。

**请求头:** `Authorization: Bearer <token>`

**响应:**
```json
{
    "media_token": "<jwt>",
    "expires_in": 3600
}
```

---

## 健康检查

### GET /api/health

检查服务是否正常运行。无需认证，供容器探针与前端使用。只返回状态，不暴露地图/存储/数据库类型。

除存储连通性外，还会在上传目录写入并删除临时探针文件，并检查剩余磁盘空间不低于 `MIN_FREE_DISK_MB`（默认 200MB）。存储不可用、上传目录不可写或磁盘空间不足时返回 `503` 与 `{"status": "error"}`。

**响应示例:**
```json
{
    "status": "ok"
}
```

---

## 记录管理

### GET /api/records

获取记录列表。

**查询参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| mode | string | 否 | 过滤模式: `travel`, `food`, `love` |
| keyword | string | 否 | 标题、描述或地点的精确子串搜索 |
| year | integer | 否 | 按记录日期的年份过滤 |
| page | integer | 否 | 页码，从 1 开始；与 per_page 任一出现时启用分页 |
| per_page | integer | 否 | 每页数量，范围 1–100，默认 20 |

未传分页参数时返回完整数组，保持旧客户端兼容。分页时返回：

```json
{
    "items": [{"id": "abc123", "title": "北京旅行"}],
    "pagination": {
        "page": 1,
        "per_page": 20,
        "total": 101,
        "total_pages": 6,
        "has_next": true,
        "has_prev": false
    }
}
```

结果按 `date DESC NULLS LAST, created_at DESC NULLS LAST, id DESC` 稳定排序。

**未分页响应示例:**
```json
[
    {
        "id": "abc123",
        "mode": "travel",
        "title": "北京旅行",
        "description": "参观了天安门",
        "location": "北京市天安门",
        "latitude": 39.9042,
        "longitude": 116.4074,
        "date": "2024-01-15",
        "images": ["/uploads/abc123.jpg"],
        "createdAt": "2024-01-15T10:30:00.000Z"
    }
]
```

### GET /api/records/:id

获取单条记录。

**路径参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| id | string | 是 | 记录ID |

**响应:** 同上

### POST /api/records

创建记录。

**请求体:**
```json
{
    "mode": "travel",
    "title": "北京旅行",
    "description": "参观了天安门",
    "location": "北京市天安门",
    "latitude": 39.9042,
    "longitude": 116.4074,
    "date": "2024-01-15",
    "images": ["data:image/jpeg;base64,..."]
}
```

**必填字段:**
- `mode`: 记录模式
- `title`: 标题

**响应:**
- `201 Created`：新记录创建成功，初始 `revision=1`。
- `200 OK`：同一用户的相同 ID、相同业务内容请求为重放，直接返回云端当前记录，不重复写入或递增版本。
- `409 Conflict`：相同 ID 已存在但内容不同，或创建重试时记录已被更新。响应包含 `current_revision` 和同用户的 `current_record`；跨用户 ID 冲突不会返回记录内容。

### PUT /api/records/:id

更新记录。支持多设备版本冲突检测 (Optimistic Concurrency Control)。更新接口只修改仍存在的记录，并发删除后返回 `404`，不会重新创建。

**请求体:** 同创建，所有字段可选。
- `revision`: 可选的正整数，必须与服务器当前版本**精确相等**；过期或未来版本均返回 `409 Conflict`。旧客户端未提供时可继续更新，服务端仍会原子递增版本。

**响应:** `200 OK`，返回实际持久化的记录及新版本。

**冲突响应 (409 Conflict):**
```json
{
    "error": "记录版本冲突：该记录已被其他设备修改",
    "code": 409,
    "current_revision": 3,
    "current_record": {
        "id": "record-1",
        "title": "云端版本",
        "revision": 3
    }
}
```

### DELETE /api/records/:id

删除记录。

**响应:**
```json
{
    "message": "删除成功"
}
```

### POST /api/records/import

批量导入记录。设置页导入 JSON 时会调用该接口。记录可带 `revision`（正整数）：带版本时必须与线上当前版本精确相等，否则按版本冲突处理；不带版本时保持旧客户端的最后写入语义。

- `replace=true`：在单个存储事务中按当前用户应用差异，保留 ID 的记录原地更新，新增 ID 插入，未包含在导入中的当前用户记录才删除。任一写入失败或任一记录版本冲突都会回滚整批并返回 `409`，因此用较旧的导出覆盖新数据会被拒绝（先导出最新数据，或清空线上记录后再导入）。
- `replace=false`（默认）：逐条合并，单条冲突不会中断整批。已存在的记录按版本规则更新；并发删除后按新增处理；重放返回已存在的记录计入跳过。

**请求体:**
```json
{
    "replace": true,
    "records": [
        {
            "id": "record-1",
            "mode": "travel",
            "title": "北京旅行",
            "date": "2026-01-01",
            "images": [],
            "revision": 3
        }
    ]
}
```

**响应:**
```json
{
    "message": "导入成功",
    "count": 1,
    "records": [{"id": "record-1", "revision": 4}],
    "created": 0,
    "updated": 1,
    "skipped": [],
    "conflicts": []
}
```

`count` 是成功写入的条数，`records` 返回实际存储的内容；`skipped` 为 `[{id, reason}]`，`conflicts` 为 `[{id, current_revision, current_record}]`。

删除、清空、更新和导入成功后，服务端会在数据库提交之后再清理媒体：只有不再被任何记录引用的本地图片才会被删除，并同步释放上传配额。

### DELETE /api/records

清空全部记录（原子操作），成功后清理不再被引用的图片。

**响应:**
```json
{
    "message": "清空成功",
    "count": 42
}
```

---

## 图片上传

### POST /api/upload

上传单张图片。

**请求:** `multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| file | File | 是 | 图片文件 |

**响应:**
```json
{
    "url": "/uploads/abc123.jpg",
    "filename": "abc123.jpg",
    "original_name": "photo.jpg",
    "storage_provider": "local",
    "storage_key": "abc123.jpg",
    "latitude": 39.9042,
    "longitude": 116.4074,
    "date_taken": "2024-01-15",
    "exif": {
        "latitude": 39.9042,
        "longitude": 116.4074
    },
    "image_info": {
        "width": 4032,
        "height": 3024,
        "format": "JPEG",
        "mode": "RGB"
    }
}
```

### POST /api/upload/batch

批量上传图片。

**请求:** `multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| files | File[] | 是 | 多个图片文件 |

**响应:**
```json
[
    {
        "url": "/uploads/abc123.jpg",
        "filename": "abc123.jpg"
    }
]
```

### POST /api/validate-url

验证图片URL是否有效。

**请求体:**
```json
{
    "url": "https://example.com/image.jpg"
}
```

**响应:**
```json
{
    "valid": true,
    "url": "https://example.com/image.jpg",
    "content_type": "image/jpeg"
}
```

---

## 地理编码

### GET /api/geocode

地址转坐标。接口会按运行时配置或 `MAP_PROVIDER` 使用高德、百度、腾讯或必应地图。

**查询参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| address | string | 是 | 地址 |

**响应:**
```json
{
    "success": true,
    "provider": "amap",
    "latitude": 39.9042,
    "longitude": 116.4074,
    "formatted_address": "北京市东城区天安门广场",
    "province": "北京市",
    "city": "北京市",
    "district": "东城区"
}
```

### GET /api/reverse-geocode

坐标转地址。

**查询参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| lat | number | 是 | 纬度 |
| lng | number | 是 | 经度 |

**响应:**
```json
{
    "success": true,
    "provider": "amap",
    "formatted_address": "北京市东城区天安门广场",
    "province": "北京市",
    "city": "北京市",
    "district": "东城区"
}
```

### GET /api/search-poi

搜索POI。

**查询参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| keywords | string | 是 | 搜索关键词 |
| city | string | 否 | 城市 |

**响应:**
```json
{
    "success": true,
    "provider": "amap",
    "pois": [
        {
            "name": "天安门广场",
            "address": "东城区天安门广场",
            "latitude": 39.9042,
            "longitude": 116.4074,
            "type": "风景名胜"
        }
    ]
}
```

---

## 运行时配置

### GET /api/config

读取设置页同步到后端的运行时配置摘要。密钥字段会以 `***` 脱敏返回。

### POST /api/config

保存地图和云存储配置，用于后端地理编码、图片上传和云存储。普通用户只能写入 `apiBase` 等个人偏好键，其余键仅管理员可写（响应中的 `ignored` 列出被忽略的键）。地图 Key 会下发给已登录用户（浏览器端加载地图所需），云存储/AI/微信等机密仍以 `***` 脱敏。

**请求体示例:**
```json
{
    "mapProvider": "amap",
    "amapKey": "your-amap-key",
    "storageProvider": "aliyun",
    "aliyunAccessKey": "your-access-key",
    "aliyunSecretKey": "your-secret-key",
    "aliyunBucket": "my-photos",
    "aliyunEndpoint": "oss-cn-hangzhou.aliyuncs.com"
}
```

**响应示例:**
```json
{
    "message": "配置已保存",
    "config": {
        "mapProvider": "amap",
        "amapKey": "your-amap-key",
        "storageProvider": "aliyun",
        "aliyunAccessKey": "***",
        "aliyunSecretKey": "***",
        "aliyunBucket": "my-photos",
        "aliyunEndpoint": "oss-cn-hangzhou.aliyuncs.com"
    }
}
```

---

## 统计数据

### GET /api/stats

获取统计数据。

**响应:**
```json
{
    "total_records": 42,
    "travel_count": 20,
    "food_count": 15,
    "love_count": 7,
    "total_photos": 156,
    "total_places": 28
}
```

---

## 费用追踪

### GET /api/expenses

获取当前用户的费用列表。

**查询参数:**
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| record_id | string | 否 | 按关联记录过滤 |
| page | int | 否 | 页码（从 1 开始） |
| per_page | int | 否 | 每页条数，默认 20，最大 100 |

不传分页参数时返回费用数组；传了 `page` 或 `per_page` 时返回分页结构：

```json
{
    "items": [],
    "pagination": {
        "page": 1,
        "per_page": 20,
        "total": 0,
        "total_pages": 1,
        "has_next": false,
        "has_prev": false
    }
}
```

**费用对象字段:**
| 字段 | 类型 | 说明 |
|------|------|------|
| id | string | 费用 ID |
| record_id | string | 关联记录 ID（可空） |
| mode | string | 模式：travel/food/love，默认 travel |
| category | string | 分类，默认 其他 |
| amount | number | 金额 |
| currency | string | 币种，默认 CNY |
| description | string | 描述 |
| date | string | 日期，格式 YYYY-MM-DD，默认当天 |

### POST /api/expenses

创建费用记录。

**请求体:** 字段同费用对象，`amount` 必填，其余可选

```json
{
    "amount": 128.5,
    "record_id": "abc123",
    "mode": "food",
    "category": "餐饮",
    "currency": "CNY",
    "description": "晚餐",
    "date": "2024-01-15"
}
```

**响应:** `201 Created`，返回创建后的费用对象（含 `id`）

**错误情况:**
- `400`: 缺少 `amount` 或请求体无效

### PUT /api/expenses/<expense_id>

更新费用记录。请求体字段同创建，均可选。

**响应:** `200 OK`，返回更新后的费用对象

**错误情况:**
- `400`: 请求体无效
- `404`: 费用不存在（`{"error": "费用不存在"}`）

### DELETE /api/expenses/<expense_id>

删除费用记录。

**响应:**
```json
{
    "message": "删除成功"
}
```

**错误情况:**
- `404`: 费用不存在

### GET /api/expenses/stats

获取费用统计（按分类与模式汇总金额）。

**响应:**
```json
{
    "total_count": 5,
    "total_amount": 1234.5,
    "by_category": [
        {"category": "餐饮", "count": 3, "amount": 300}
    ],
    "by_mode": [
        {"mode": "travel", "count": 2, "amount": 934.5}
    ]
}
```

---

## 只读分享

分享链接可选择密码保护、有效期（1/7/30/90/365 天）与记录筛选条件。

### POST /api/share/<token>

公开获取分享数据。带密码的分享请求体为 `{"password": "<明文密码>"}`；校验成功后图片地址会带上短时效签名令牌 `mt`，明文密码不会进入 URL。

**密码错误 / 需要密码 / 锁定期间统一返回 `401`：**
```json
{
    "error": "密码错误",
    "need_password": true
}
```

**密码失败锁定:** 同一分享连续 5 次非空错误密码后锁定 15 分钟。锁定期间即使密码正确也返回上述完全相同的 `401`；空密码只提示需要密码，不累计失败次数。锁定到期后计数清零。

已签发的媒体签名令牌（`GET /api/share/<token>/media/<filename>?mt=...`）不受分享入口锁定影响，在令牌有效期内仍可访问。

### POST /api/share-links

创建分享链接（需登录）。请求体：`modeFilter`（`all`/`food`/`travel`）、`highScoreOnly`、`password`（至少 8 位）、`expiresInDays`。

### GET /api/share-links

列出当前用户的分享链接（不返回密码哈希）。

### DELETE /api/share-links/<token>

撤销分享链接。

---

## 数据导出

所有导出接口均返回文件下载（`Content-Disposition: attachment`），导出内容为当前登录用户自己的记录。导出前请确保已携带 Token。

### GET /api/export/gpx

导出 GPX 1.1 格式轨迹，仅包含有经纬度的记录。

- **响应类型**: `application/gpx+xml`
- **文件名**: `footprint_YYYYMMDD.gpx`

### GET /api/export/geojson

导出 GeoJSON 格式（FeatureCollection，点要素），仅包含有经纬度的记录。

- **响应类型**: `application/geo+json`
- **文件名**: `footprint_YYYYMMDD.geojson`
- **properties 字段**: `id`、`title`、`description`、`location`、`date`、`mode`、`rating`、`image_count`

### GET /api/export/csv

导出 CSV 表格。

- **响应类型**: `text/csv`
- **文件名**: `footprint_YYYYMMDD.csv`
- **列**: `id, mode, title, description, location, latitude, longitude, date, rating, price, image_count, created_at`

### GET /api/admin/backup/full

导出当前管理员的灾备 ZIP，包含记录、扩展特性、费用、有效分享链接，以及记录实际引用的本地上传文件。外部 URL 和标记为云存储的 metadata 不会作为本地文件打包。

- **请求头**: `Authorization: Bearer <管理员 token>`
- **响应类型**: `application/zip`
- **文件名**: `footprint_backup_YYYYMMDD_HHMMSS.zip`
- **ZIP 结构**:
  - `manifest.json`: v1 兼容元数据；保留 `record_count`、`features_count`、`expense_count`、`share_link_count` 和 `media_count`
  - `records.json`: 当前用户全部足迹记录明细
  - `features.json`: 当前用户所有扩展特性与配置（愿望清单、纪念日等）
  - `expenses.json`: 费用明细，保留 `record_id` 关联
  - `share_links.json`: 分享过滤条件及密码哈希（不包含明文密码）
  - `media/`: 实际存在的本地图片实体文件

`manifest.json` 另外包含：

- `expected_media_count`: 记录引用的不同本地媒体总数，包括导出时已经缺失的文件。
- `media_count`: 实际写入 ZIP 的媒体数。
- `media`: 每个已收录文件的描述符数组；每项含 `name`、`archive`（固定为 `media/<name>`）、字节数 `size` 和小写 SHA-256 `sha256`。
- `missing_media`: 导出时已不存在的本地文件名数组。此数组非空表示备份本身不完整，但其他已存在文件仍有校验信息。

```json
{
    "version": "1.0",
    "record_count": 42,
    "features_count": 3,
    "expense_count": 12,
    "share_link_count": 2,
    "media_count": 15,
    "expected_media_count": 16,
    "media": [
        {
            "name": "abc123.jpg",
            "archive": "media/abc123.jpg",
            "size": 102400,
            "sha256": "<64 位 SHA-256>"
        }
    ],
    "missing_media": ["already-missing.jpg"]
}
```

### POST /api/admin/restore/full

从灾备 ZIP 还原数据与本地媒体。任何文件或业务数据库写入前，接口会完成整个 ZIP 的 CRC 检查、JSON 类型与 manifest 数量检查，以及所有应收录媒体的存在性、大小和 SHA-256 检查。预检失败返回 `400`，目标记录与媒体不变。

没有 manifest 或没有逐文件校验字段的旧版归档仍可恢复，此时 `checksum_status` 为 `unavailable`。新归档的全部已收录媒体校验通过后为 `verified`。

- **请求头**: `Authorization: Bearer <管理员 token>`
- **Content-Type**: `multipart/form-data`
- **查询参数**: `dry_run`（可选，`1` / `true` / `yes`）。为真时只预演，绝不创建目录、登记媒体或写入记录/费用/特性/分享。
- **表单字段**: `file` (上传 .zip 文件)

**dry_run 预演响应**: `200 OK`
```json
{
    "success": true,
    "dry_run": true,
    "message": "恢复预演完成：未写入任何数据库或媒体文件",
    "checksum_status": "verified",
    "missing_media": [],
    "records": {
        "would_create": 2,
        "would_update": 1,
        "would_skip": 1,
        "conflicts": [
            {"id": "rec_001", "supplied_revision": 1, "current_revision": 3}
        ]
    },
    "features": {"would_create": 1, "would_update": 2},
    "expenses": {"would_create": 1, "would_skip": 2},
    "share_links": {"would_create": 1, "would_skip": 1},
    "media": {"would_publish": 1, "would_fill_missing": 2, "would_skip": 1},
    "details": {
        "media": {
            "would_publish": ["abc123.jpg"],
            "would_fill_missing": ["missing-in-target.jpg"],
            "would_skip": ["kept-because-record-skipped.jpg"]
        }
    }
}
```
- 记录比较按 `(id, 现有 revision)`：新 ID 计 `would_create`；已存在且提供的整数 revision 与当前 revision 不同计 `would_skip` 并列入 `conflicts`；其余已存在记录计 `would_update`。
- 媒体只做分类：目标缺失计 `would_fill_missing`，目标存在且被将创建/更新的记录引用计 `would_publish`，目标存在但只会被跳过的记录引用计 `would_skip`。`details` 给出各分类的具体 ID/文件名。

**真实恢复响应**: `200 OK`
```json
{
    "success": true,
    "dry_run": false,
    "message": "全量数据与本地媒体恢复完成，媒体校验通过",
    "partial": false,
    "checksum_status": "verified",
    "records_restored": 42,
    "features_restored": 3,
    "expenses_restored": 12,
    "share_links_restored": 2,
    "media_restored": 15,
    "media_skipped_existing": 0,
    "missing_media": [],
    "skipped_records": [],
    "skipped_features": [],
    "skipped_expenses": [],
    "skipped_share_links": [],
    "staged_not_published": []
}
```

- `*_restored` 只统计本次实际成功写入的项目；`features_restored` 是成功保存的特性键数量。
- 记录已存在时使用更新路径；版本/属主冲突进入 `skipped_records`，不计为成功。已存在费用和分享令牌分别进入 `skipped_expenses`、`skipped_share_links`，不会被覆盖；已撤销分享不会因恢复而复活。
- **媒体暂存后发布**：所有应收录媒体先流式写入 `uploads/.restore-*` 暂存目录，数据库写入全部成功后才发布。仅当文件名被本次实际恢复/更新的记录引用、或目标文件缺失时才用 `os.replace` 原子替换；否则已有文件和同名缩略图保持原样，计入 `media_skipped_existing`。媒体登记在发布成功后写入。暂存目录总会在 `finally` 中清理。
- 有缺失媒体或任何跳过项时，`partial=true`，`message` 会明确要求核对结果，不再宣称全部完整恢复。缺失文件名同时列在 `missing_media`。
- **运行期失败返回 `500`**：预检通过后的任何异常（暂存、记录/费用/特性/分享写入、媒体发布、登记）返回 `success=false`、`partial=true`、`error`、`stage`，并附带已真实积累的 `records_restored`、`features_restored`、`expenses_restored`、`share_links_restored`、`media_restored`、`skipped_*`、`missing_media` 与 `staged_not_published`（已暂存但未发布也未被有意跳过的文件名）。客户端应据此核对目标数据后重试。
- **写入过程仍非跨数据库与文件系统的原子事务**：数据库写入与媒体发布先后有序，但磁盘错误、数据库故障、进程中断仍可能留下部分结果，不会自动回滚。应结合 `stage`、进度计数、目标数据和独立数据库备份检查/重试。
- 该 ZIP 只恢复本地媒体，不下载云存储对象，也不恢复用户账号或运行时密钥。部署恢复步骤见 `docs/DEPLOY-食光机.md`。

### POST /api/admin/media/reclaim

回收不再被任何记录引用、且超过保护期的本地媒体原图、缩略图缓存与媒体登记行。仅管理员可调用。

- **请求头**: `Authorization: Bearer <管理员 token>`
- **Content-Type**: `application/json`（也可使用查询参数）
- **查询参数 / JSON 字段**:
  - `dry_run`: `1` / `true` / `yes` 为预演；默认 `false`
  - `min_age_days`: 保护天数，默认读取环境变量 `MEDIA_ORPHAN_MIN_AGE_DAYS`（默认 `7`），小于 `0` 时按 `0` 处理

**响应**: `200 OK`
```json
{
    "success": true,
    "dry_run": false,
    "min_age_days": 7,
    "candidates": 5,
    "results": [
        {"filename": "abc123.jpg", "status": "deleted", "reason": null, "detail": "bytes=20480"},
        {"filename": "still-used.jpg", "status": "skipped", "reason": "referenced", "detail": null},
        {"filename": "just-uploaded.jpg", "status": "skipped", "reason": "too_new", "detail": "age_seconds=120"}
    ],
    "would_delete_count": 1,
    "deleted_count": 1,
    "bytes_reclaimable": 20480,
    "bytes_reclaimed": 20480,
    "errors": 0
}
```

- 逐个媒体登记处理：不安全文件名（`unsafe_name`）直接跳过；年龄优先取 `created_at`，缺失或非法时回退文件 mtime；未达保护期计 `too_new`。
- 删除前必须得到存储层 `media_is_referenced()` 的**明确 `False`**；返回 `True` 计 `referenced`，查询异常计 `error` 并保留文件。实际删除前会再次复查引用关系。
- 原图已缺失时仍会清理缩略图与登记行（结果 `status=deleted`、`reason=missing_original`）。单项删除/注销失败只计入 `errors` 并继续处理其他项，接口不会抛出异常。
- 建议先用 `dry_run=1` 核对 `would_delete_count` / `bytes_reclaimable`，再执行真实回收。

---

## 城市统计

### GET /api/cities

从当前用户的记录中提取城市统计（按 `location` 字段中的省/市/区/县/镇前缀归类，按数量降序）。

**响应:**
```json
{
    "cities": [
        {"name": "北京市", "count": 5},
        {"name": "上海市", "count": 2}
    ],
    "total_cities": 2
}
```

---

## AI 故事

### POST /api/ai/story

基于记录生成旅行故事（模板方式，非大模型调用）。

**请求体:**
```json
{
    "record_ids": ["abc123", "def456"],
    "style": "travel"
}
```

- `record_ids`: 可选，指定参与生成的记录 ID 列表；缺省时使用最近 10 条记录
- `style`: 可选，`travel` / `romantic` / `foodie`，默认 `travel`

**响应:**
```json
{
    "story": "🗺️ 这是一段关于 2 个足迹的旅行故事。\n从 2024-01-01 到 2024-01-15，\n足迹遍布 北京市 等地。..."
}
```

**错误情况:**
- `400`: 没有记录

---

## 批量照片上传

### POST /api/upload/batch-photos

批量上传照片并自动提取 EXIF；其中包含 GPS 信息的照片会按平均坐标自动创建一条记录。

**请求:** `multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| files | File[] | 是 | 多个图片文件（png/jpg/jpeg/gif/bmp/webp/heic/heif） |
| mode | string | 否 | 生成记录的模式，默认 travel |
| title | string | 否 | 生成记录的标题，默认 批量导入 |

**响应:**
```json
{
    "total": 2,
    "located": 1,
    "record_created": true,
    "record": {
        "id": "abc123",
        "mode": "travel",
        "title": "批量导入",
        "description": "批量导入 2 张照片",
        "latitude": 39.9042,
        "longitude": 116.4074,
        "date": "2024-01-15",
        "images": ["/uploads/abc123.jpg"]
    },
    "files": [
        {
            "url": "/uploads/abc123.jpg",
            "filename": "abc123.jpg"
        }
    ]
}
```

- `total`: 成功保存的文件数
- `located`: 含 GPS 信息的文件数
- `record_created`: 是否自动创建了记录
- `record`: 自动创建的记录（未创建时为 `null`）
- `files`: 每张文件的保存结果（结构同单张上传响应）

**错误情况:**
- `400`: 缺少 `files` 字段

---

## 网页管理后台 (Admin CMS)

### GET /api/admin/overview
获取系统全局健康度、记录数与存储模式。

**请求头:** `Authorization: Bearer <token>`

**响应 (200):**
```json
{
    "total_records": 48,
    "total_users": 2,
    "storage_type": "Local (本地持久化存储)",
}
```

### GET /api/admin/layout
获取前台排版与站点个性化配置。

**响应 (200):**
```json
{
    "siteTitle": "足迹 Footprint",
    "featureOrder": ["map", "replay", "timeline", "globe", "passport", "badges"],
    "heroSubtitle": "探索大千世界，寻味人间烟火"
}
```

### POST /api/admin/layout
保存前台排版与个性化配置。

**请求头:** `Authorization: Bearer <token>`

---

## 扩展功能数据

用户扩展特性（行程、愿望、食材库、纪念日、爱情笔记等）的多端同步接口：

- `GET /api/features`：获取当前用户全部特性
- `GET /api/features/<feature_key>`：获取单个特性
- `PUT|POST /api/features/<feature_key>`：保存单个特性（请求体可为数组/对象，或 `{"data": ...}`）
- `DELETE /api/features/<feature_key>`：删除单个特性

保存时按序列化后的 UTF-8 字节数限制单次数据量：默认 1MB，可用环境变量 `MAX_FEATURE_BYTES` 调整。超过上限返回 `413`：

```json
{
    "error": "数据过大，单次不能超过 1048576 字节"
}
```

---

## 错误响应

所有错误响应格式:

```json
{
    "error": "错误描述"
}
```

**请求 ID:** 所有响应都会回显 `X-Request-ID` 响应头。客户端可传入 8-64 位且仅含 `A-Z a-z 0-9 . _ -` 的 `X-Request-ID`，否则服务端生成新的 32 位十六进制 ID。定位 500 错误时请同时提供服务端日志中的该 ID。

`/api/*` 下未处理异常返回 `500`，并携带请求 ID（非 API 路径返回纯文本 500；404/405 等 HTTP 异常保持标准响应）：

```json
{
    "error": "服务器内部错误",
    "code": 500,
    "request_id": "5f1c2b3a4d5e6f708192a3b4c5d6e7f8"
}
```

常见HTTP状态码:
- `200`: 成功
- `201`: 创建成功
- `400`: 请求参数错误
- `401`: 未认证或 Token 无效（见 [认证](#认证authentication)）
- `404`: 资源不存在
- `413`: 请求体超过大小限制（上传默认 50MB，可用 `MEDIA_MAX_MB` 调整；扩展特性默认 1MB，可用 `MAX_FEATURE_BYTES` 调整）
- `500`: 服务器内部错误

---

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| AMAP_KEY | 高德地图API Key | - |
| BAIDU_MAP_KEY | 百度地图API Key | - |
| TENCENT_MAP_KEY | 腾讯地图API Key | - |
| BING_MAP_KEY | 必应地图API Key | - |
| MAP_PROVIDER | 默认地图服务: amap/baidu/tencent/bing | amap |
| DB_TYPE | 数据库类型：sqlite/postgres/json | sqlite |
| DB_NAME | SQLite 文件路径，或 PostgreSQL 数据库名 | footprint.db / foodtime_machine |
| DB_HOST | PostgreSQL 主机 | localhost |
| DB_PORT | PostgreSQL 端口 | 5432 |
| DB_USER | PostgreSQL 用户 | - |
| DB_PASSWORD | PostgreSQL 密码 | - |
| DB_CONNECT_TIMEOUT | PostgreSQL 连接超时（秒） | 10 |
| DB_SSLMODE | PostgreSQL TLS 模式（公网建议 require/verify-full） | prefer |
| STORAGE_PROVIDER | 存储提供商 | local |
| FLASK_ENV | 运行环境 | production |
| FOOTPRINT_CONFIG_FILE | 设置页运行时配置文件 | backend/runtime_config.json |
| JWT_SECRET_KEY | JWT 签名密钥（生产环境必须设置固定值；未设置时每次启动随机生成，重启后所有 Token 失效） | 随机生成 |
| JWT_EXPIRY_HOURS | Token 有效期（小时） | 24 |
| CORS_ORIGINS | 允许的跨域来源（逗号分隔） | http://localhost:5000,http://127.0.0.1:5000,http://localhost:3000,http://127.0.0.1:3000 |
| MEDIA_MAX_MB | 单次上传大小限制（MB） | 50 |
| MAX_FEATURE_BYTES | 单个扩展特性数据序列化后的字节上限 | 1048576（1MB） |
| MAX_IMPORT_RECORDS | 单次导入记录条数上限；非法/非正数回退默认值 | 1000 |
| MIN_FREE_DISK_MB | 健康检查与上传要求的最小剩余磁盘空间（MB） | 200 |
| RATELIMIT_STORAGE_URI | 限流存储地址；非 memory:// 不可用时自动回退 memory:// | memory:// |
