# 云端书签后端（FastAPI）

「我的云端书签」课程设计的后端服务，基于 **FastAPI + MongoDB Atlas + DeepSeek**，提供账号鉴权、书签管理、回收站、AI 摘要/分类、智能助手与全站热门排行接口。

## 接口一览

| 模块     | 方法与路径                                                                | 说明                             |
| -------- | ------------------------------------------------------------------------- | -------------------------------- |
| 认证     | `POST /api/auth/register`、`POST /api/auth/login`、`GET /api/auth/me`     | 注册 / 登录 / 当前用户，JWT 鉴权 |
| 书签     | `GET/POST /api/bookmarks`、`PUT/DELETE /api/bookmarks/{id}`               | 列表、新增、编辑、移至回收站     |
| 书签     | `PUT /api/bookmarks/{id}/pin`、`PUT /api/bookmarks/{id}/star`             | 置顶 / 收藏切换                  |
| 回收站   | `GET /api/trash`、`PUT /api/trash/{id}/restore`、`DELETE /api/trash/{id}` | 列表、恢复、彻底删除             |
| 智能辅助 | `POST /api/ai/suggest`、`POST /api/chat`                                  | AI 生成摘要与分类、书签智能助手  |
| 数据洞察 | `GET /api/insights/top-sites`                                             | 全站公开书签聚合 Top 10          |
| 健康检查 | `GET /api/health`                                                         | 部署平台探活                     |

所有书签与回收站接口都会校验 JWT，并按 `userId` 隔离数据。

## 本地运行

```bash
pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 3000
```

在目录下创建 `.env`（已加入 `.gitignore`，不要提交到仓库）：

```env
MONGO_URI=mongodb+srv://<user>:<password>@<cluster>/...
JWT_SECRET=<随机长字符串>
JWT_EXPIRE_HOURS=168
DEEPSEEK_API_KEY=<DeepSeek API Key>
DEEPSEEK_BASE_URL=https://api.deepseek.com
```

## 部署到 Render

仓库已包含 `render.yaml`（Blueprint 配置，新加坡区域 + 免费套餐），二选一：

1. **Blueprint 一键部署**：打开 <https://render.com/deploy>，选择本仓库，按提示填写 `MONGO_URI`、`JWT_SECRET`、`DEEPSEEK_API_KEY` 三个环境变量即可。
2. **手动创建 Web Service**：连接本仓库后填写
   - Build Command：`pip install -r requirements.txt`
   - Start Command：`uvicorn main:app --host 0.0.0.0 --port $PORT`
   - 环境变量同上，另可设置 `PYTHON_VERSION=3.12.8`、`JWT_EXPIRE_HOURS=168`、`DEEPSEEK_BASE_URL=https://api.deepseek.com`

部署完成后在 MongoDB Atlas 的 Network Access 中确认允许 Render 访问（学习/演示环境可临时放行 `0.0.0.0/0`）。

旧的 Node/Express 后端已停用，`index.js` 仅保留一段提示并直接退出，避免未鉴权的旧接口绕过 JWT 用户隔离。
