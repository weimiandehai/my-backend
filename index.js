// 旧的 Express 后端已废弃：后端已迁移到 FastAPI（main.py），
// 本文件不再启动任何服务，避免未鉴权的旧接口绕过 JWT 用户隔离。
console.error(
  '旧版 Node 后端已废弃，请改用 FastAPI 后端：\n' +
    'python -m uvicorn main:app --host 127.0.0.1 --port 3000'
)
process.exit(1)
