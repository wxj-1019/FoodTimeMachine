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

**注册开关**：`.env` 中 `ALLOW_REGISTRATION=false` 可关闭注册。
建议流程：先开放注册创建自己的账号（**首个注册用户自动成为管理员**），
再关闭注册防止陌生人注册。

---

## 4. Docker 部署

```bash
# 克隆代码并配置 .env 后：
docker-compose up -d --build

# 验证
curl http://localhost/api/health
```

数据持久化在 `./data`（数据库）与 `./backend/uploads`（图片），升级时保留这两个目录即可。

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
- [ ] 定期备份：管理后台「数据库监控」支持一键全量灾备 ZIP（含记录与图片），或直接打包 `./data` 与 `./backend/uploads`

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
