# 🍜 食光机 FoodTimeMachine

> 发现附近的美味，记录每一刻食光 —— 旅行 × 美食足迹记录与推荐平台

基于开源项目 [linkingoscar/footprint](https://github.com/linkingoscar/footprint)（MIT License）二次开发，在其「旅行 + 美食足迹记录」底座上，新增了**附近餐厅推荐、美食地图强化、好友只读分享**等能力，并完成品牌化与公网部署安全加固。

---

## ✨ 核心特性

### 🆕 二次开发新增

| 功能 | 说明 |
|------|------|
| 📍 **附近觅食** | 基于高德/百度/腾讯地图周边搜索 API，按定位推荐附近餐厅（距离/评分/人均/菜系），**一键记入美食足迹**；内置 WGS-84 ↔ GCJ-02 坐标转换，解决 GPS 与高德瓦片偏移 |
| ⭐ **高分金标 + 筛选** | 地图上 ⭐≥4 的高分店以鎏金标记呈现，支持「只看高分」开关 |
| 🧭 **离我最近排序** | 足迹卡片按距当前位置由近到远排序，附距离角标 |
| 🏆 **城市美食榜** | 按地区聚合美食打卡：打卡数、平均分、高分店数、当地最佳 |
| 🔗 **只读分享** | 生成公开链接发给好友（免登录浏览），支持范围/仅高分/密码/有效期筛选；图片经后端代理输出，杜绝越权访问 |
| 🛡️ **Admin RBAC** | 管理后台角色隔离（首个注册用户或 `ADMIN_USERNAMES` 指定），旧库自动迁移提权 |
| 🌐 **品牌化 + 双语** | 全站中英 i18n，PWA 离线可用 |

### 继承自上游 Footprint

1/4/9 宫格多图排版 · 流光时光轨迹轴 · 3D WebGL 点亮地球 · 虚拟通关护照 · 8 阶成就勋章 · 「今天吃什么」寻味轮盘 · 3 秒极速闪录（EXIF 智能解析）· 情侣双人空间 · 多云存储（OSS/COS/S3）· 多数据库（SQLite/Postgres）

---

## 🚀 快速开始

```bash
git clone https://github.com/wxj-1019/FoodTimeMachine.git
cd FoodTimeMachine

# Python 全栈
python -m venv venv && venv\Scripts\activate   # Windows
pip install -r requirements.txt
python -m backend.app                           # http://localhost:5000

# 或 Docker
docker-compose up -d --build
```

> 「附近觅食」需要高德 **Web 服务** API Key（免费）：到 [高德开放平台](https://lbs.amap.com/) 创建应用并选择「Web服务」，填入 `.env` 的 `AMAP_KEY`。

## 📦 部署

公网部署（HTTPS、安全加固清单、高德 Key 申请详解）请看 **[docs/DEPLOY-食光机.md](docs/DEPLOY-食光机.md)**。

## 🧪 测试

```bash
pip install -r requirements-dev.txt
pytest tests/ -v        # 105+ 项自动化测试
```

## 📁 目录速览

```
├── backend/            # Flask 3 API（records/share/nearby/geocode/auth...）
├── frontend/           # 免构建原生 JS SPA + PWA（share.html 为公开分享页）
├── miniapp/            # 微信小程序伴端
├── docs/               # 架构文档 + 部署指南
└── tests/              # pytest 测试套件
```

## 📄 许可证

[MIT](LICENSE) —— 感谢上游 [linkingoscar/footprint](https://github.com/linkingoscar/footprint) 的开源贡献。
