# ==========================================
# 第一部分：导入所有需要的库
# ==========================================
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from bson import ObjectId
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from motor.motor_asyncio import AsyncIOMotorClient
from openai import OpenAI
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError


def _load_dotenv() -> None:
    """加载同目录下的 .env 文件（仅在系统环境变量未设置时生效）。"""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def _require_env(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量 {name}，请在 .env 或系统环境变量中配置")
    return value


_load_dotenv()

# ==========================================
# 第二部分：初始化应用与中间件
# ==========================================
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# 第三部分：配置数据库、鉴权与大模型
# ==========================================
MONGO_URI = _require_env("MONGO_URI")

client = AsyncIOMotorClient(MONGO_URI)
db = client.bookmarks
collection = db.bookmarks_collection
users_collection = db.users

# JWT 配置
JWT_SECRET = _require_env("JWT_SECRET")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.environ.get("JWT_EXPIRE_HOURS", "168"))

# 大模型（DeepSeek，OpenAI 兼容接口）
llm_client = OpenAI(
    api_key=_require_env("DEEPSEEK_API_KEY"),
    base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
)

# ==========================================
# 第四部分：鉴权工具（标准库实现 JWT + PBKDF2）
# ==========================================
def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, expected_hash: str) -> bool:
    _, digest = hash_password(password, salt_hex)
    return hmac.compare_digest(digest, expected_hash)


def create_access_token(user_id: str, username: str) -> str:
    now = int(time.time())
    header = {"alg": JWT_ALGORITHM, "typ": "JWT"}
    payload = {
        "sub": user_id,
        "username": username,
        "iat": now,
        "exp": now + JWT_EXPIRE_HOURS * 3600,
    }
    header_part = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}"
    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def decode_access_token(token: str) -> dict:
    try:
        header_part, payload_part, signature_part = token.split(".")
        signing_input = f"{header_part}.{payload_part}"
        expected = hmac.new(JWT_SECRET.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
        actual = _b64url_decode(signature_part)
        if not hmac.compare_digest(expected, actual):
            raise ValueError("签名不匹配")
        header = json.loads(_b64url_decode(header_part))
        if header.get("alg") != JWT_ALGORITHM:
            raise ValueError("不支持的算法")
        payload = json.loads(_b64url_decode(payload_part))
        if int(payload.get("exp", 0)) < int(time.time()):
            raise ValueError("令牌已过期")
        return payload
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录") from exc


bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> dict:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=401, detail="请先登录")
    payload = decode_access_token(credentials.credentials)
    try:
        user_id = ObjectId(payload.get("sub", ""))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录") from exc
    user = await users_collection.find_one({"_id": user_id})
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在或登录已失效")
    return {"id": str(user["_id"]), "username": user["username"]}


# ==========================================
# 第五部分：数据模型 (Pydantic)
# ==========================================
class AuthRequest(BaseModel):
    username: str = Field(min_length=2, max_length=30)
    password: str = Field(min_length=6, max_length=64)


class BookmarkCreate(BaseModel):
    title: str
    url: str
    category: str
    desc: Optional[str] = "暂无描述"
    isPinned: Optional[bool] = False
    isStarred: Optional[bool] = False
    isPublic: Optional[bool] = True


class BookmarkUpdate(BaseModel):
    title: Optional[str] = None
    url: Optional[str] = None
    category: Optional[str] = None
    desc: Optional[str] = None
    isPublic: Optional[bool] = None


class ChatRequest(BaseModel):
    message: str


class AISuggestRequest(BaseModel):
    title: str
    url: Optional[str] = ""


# ==========================================
# 第六部分：通用辅助函数
# ==========================================
def serialize_bookmark(bookmark: dict) -> dict:
    """把文档里的 ObjectId 转为字符串，方便 JSON 返回。"""
    result = {}
    for key, value in bookmark.items():
        result[key] = str(value) if isinstance(value, ObjectId) else value
    return result


def parse_object_id(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except Exception as exc:
        raise HTTPException(status_code=404, detail="书签不存在") from exc


def is_http_url(url: str) -> bool:
    try:
        parsed = urlparse((url or "").strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def extract_domain(url: str) -> str:
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ==========================================
# 第七部分：用户注册 / 登录
# ==========================================
@app.post("/api/auth/register", status_code=201)
async def register(payload: AuthRequest):
    username = payload.username.strip()
    if len(username) < 2:
        raise HTTPException(status_code=400, detail="用户名至少需要 2 个字符")
    existing = await users_collection.find_one({"username": username})
    if existing:
        raise HTTPException(status_code=400, detail="用户名已存在")

    # 确保用户名唯一索引存在，防止并发注册重名
    try:
        await users_collection.create_index("username", unique=True)
    except Exception:
        pass

    salt_hex, password_hash = hash_password(payload.password)
    doc = {
        "username": username,
        "salt": salt_hex,
        "passwordHash": password_hash,
        "createdAt": now_utc(),
    }
    try:
        result = await users_collection.insert_one(doc)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=400, detail="用户名已存在") from exc
    user_id = str(result.inserted_id)
    token = create_access_token(user_id, username)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user_id, "username": username},
    }


@app.post("/api/auth/login")
async def login(payload: AuthRequest):
    username = payload.username.strip()
    user = await users_collection.find_one({"username": username})
    if not user or not verify_password(payload.password, user["salt"], user["passwordHash"]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    user_id = str(user["_id"])
    token = create_access_token(user_id, user["username"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user_id, "username": user["username"]},
    }


@app.get("/api/auth/me")
async def get_me(current_user: dict = Depends(get_current_user)):
    return current_user


# ==========================================
# 第八部分：书签业务接口（全部按用户隔离）
# ==========================================
@app.get("/api/bookmarks")
async def get_bookmarks(current_user: dict = Depends(get_current_user)):
    cursor = collection.find(
        {"userId": ObjectId(current_user["id"]), "isDeleted": {"$ne": True}}
    ).sort([("isPinned", -1), ("isStarred", -1), ("createdAt", -1)])
    bookmarks = await cursor.to_list(length=1000)
    return [serialize_bookmark(b) for b in bookmarks]


@app.post("/api/bookmarks", status_code=201)
async def create_bookmark(bookmark: BookmarkCreate, current_user: dict = Depends(get_current_user)):
    content = bookmark.model_dump()
    title = (content.get("title") or "").strip()
    url = (content.get("url") or "").strip()
    category = (content.get("category") or "").strip()
    desc = (content.get("desc") or "").strip() or "暂无描述"
    if not title or not url or not category:
        raise HTTPException(status_code=400, detail="请填写网站名称、链接和分类")
    if not is_http_url(url):
        raise HTTPException(status_code=400, detail="链接需以 http:// 或 https:// 开头")

    new_bookmark = {
        "userId": ObjectId(current_user["id"]),
        "title": title,
        "url": url,
        "category": category,
        "desc": desc,
        "domain": extract_domain(url),
        "isPinned": bool(content.get("isPinned", False)),
        "isStarred": bool(content.get("isStarred", False)),
        "isPublic": bool(content.get("isPublic", True)),
        "isDeleted": False,
        "createdAt": now_utc(),
        "updatedAt": now_utc(),
    }
    result = await collection.insert_one(new_bookmark)
    new_bookmark["_id"] = result.inserted_id
    return serialize_bookmark(new_bookmark)


@app.put("/api/bookmarks/{bookmark_id}")
async def update_bookmark(
    bookmark_id: str,
    bookmark_update: BookmarkUpdate,
    current_user: dict = Depends(get_current_user),
):
    oid = parse_object_id(bookmark_id)
    owner_filter = {
        "_id": oid,
        "userId": ObjectId(current_user["id"]),
        "isDeleted": {"$ne": True},
    }
    existing = await collection.find_one(owner_filter)
    if not existing:
        raise HTTPException(status_code=404, detail="书签不存在")

    update_data = bookmark_update.model_dump(exclude_none=True)
    if "url" in update_data:
        update_data["url"] = update_data["url"].strip()
        if not is_http_url(update_data["url"]):
            raise HTTPException(status_code=400, detail="链接需以 http:// 或 https:// 开头")
        update_data["domain"] = extract_domain(update_data["url"])
    for key in ("title", "category"):
        if key in update_data:
            update_data[key] = (update_data[key] or "").strip()
            if not update_data[key]:
                raise HTTPException(status_code=400, detail="请填写网站名称、链接和分类")
    if "desc" in update_data:
        update_data["desc"] = (update_data["desc"] or "").strip() or "暂无描述"
    update_data["updatedAt"] = now_utc()

    await collection.update_one({"_id": oid}, {"$set": update_data})
    updated = await collection.find_one({"_id": oid})
    return serialize_bookmark(updated)


@app.delete("/api/bookmarks/{bookmark_id}")
async def delete_bookmark(bookmark_id: str, current_user: dict = Depends(get_current_user)):
    oid = parse_object_id(bookmark_id)
    result = await collection.update_one(
        {"_id": oid, "userId": ObjectId(current_user["id"]), "isDeleted": {"$ne": True}},
        {"$set": {"isDeleted": True, "updatedAt": now_utc()}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="书签不存在")
    return {"message": "已移至回收站"}


@app.put("/api/bookmarks/{bookmark_id}/pin")
async def toggle_pin(bookmark_id: str, current_user: dict = Depends(get_current_user)):
    oid = parse_object_id(bookmark_id)
    bookmark = await collection.find_one(
        {"_id": oid, "userId": ObjectId(current_user["id"]), "isDeleted": {"$ne": True}}
    )
    if not bookmark:
        raise HTTPException(status_code=404, detail="书签不存在")
    new_pin_status = not bookmark.get("isPinned", False)
    await collection.update_one(
        {"_id": oid}, {"$set": {"isPinned": new_pin_status, "updatedAt": now_utc()}}
    )
    return {"isPinned": new_pin_status}


@app.put("/api/bookmarks/{bookmark_id}/star")
async def toggle_star(bookmark_id: str, current_user: dict = Depends(get_current_user)):
    oid = parse_object_id(bookmark_id)
    bookmark = await collection.find_one(
        {"_id": oid, "userId": ObjectId(current_user["id"]), "isDeleted": {"$ne": True}}
    )
    if not bookmark:
        raise HTTPException(status_code=404, detail="书签不存在")
    new_star_status = not bookmark.get("isStarred", False)
    await collection.update_one(
        {"_id": oid}, {"$set": {"isStarred": new_star_status, "updatedAt": now_utc()}}
    )
    return {"isStarred": new_star_status}


@app.get("/api/trash")
async def get_trash(current_user: dict = Depends(get_current_user)):
    cursor = collection.find(
        {"userId": ObjectId(current_user["id"]), "isDeleted": True}
    ).sort("updatedAt", -1)
    bookmarks = await cursor.to_list(length=1000)
    return [serialize_bookmark(b) for b in bookmarks]


@app.delete("/api/trash/{bookmark_id}")
async def delete_forever(bookmark_id: str, current_user: dict = Depends(get_current_user)):
    oid = parse_object_id(bookmark_id)
    result = await collection.delete_one(
        {"_id": oid, "userId": ObjectId(current_user["id"]), "isDeleted": True}
    )
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="书签不存在")
    return {"message": "彻底删除成功"}


@app.put("/api/trash/{bookmark_id}/restore")
async def restore_bookmark(bookmark_id: str, current_user: dict = Depends(get_current_user)):
    oid = parse_object_id(bookmark_id)
    result = await collection.update_one(
        {"_id": oid, "userId": ObjectId(current_user["id"]), "isDeleted": True},
        {"$set": {"isDeleted": False, "updatedAt": now_utc()}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="书签不存在")
    return {"message": "恢复成功"}


# ==========================================
# 第九部分：智能辅助（LLM 生成摘要 / 智能分类）
# ==========================================
def _parse_ai_json(content: str) -> dict:
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL)
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise ValueError("模型未返回 JSON")
    return json.loads(match.group(0))


@app.post("/api/ai/suggest")
def suggest_bookmark_meta(payload: AISuggestRequest, current_user: dict = Depends(get_current_user)):
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="请先填写网站名称")
    prompt = (
        "你是书签整理助手。请根据网站名称和链接，输出严格的 JSON（不要 markdown 代码块），格式为：\n"
        '{"summary": "不超过30字的中文网站摘要", "category": "从 学习/工具/娱乐/资讯/购物/社交/其他 中选择一个最合适的分类"}\n'
        f"网站名称：{title}\n网站链接：{payload.url.strip() or '未知'}"
    )
    try:
        response = llm_client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": "你只输出合法 JSON，不要输出其他内容。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=200,
        )
        data = _parse_ai_json(response.choices[0].message.content)
        summary = str(data.get("summary") or "").strip()[:120]
        category = str(data.get("category") or "").strip()[:20]
        if not summary or not category:
            raise ValueError("模型返回字段不完整")
        return {"summary": summary, "category": category}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 服务暂时不可用：{exc}") from exc


# ==========================================
# 第十部分：全局数据洞察（MongoDB 聚合 Top 10）
# ==========================================
@app.get("/api/insights/top-sites")
async def top_sites(limit: int = 10, current_user: dict = Depends(get_current_user)):
    limit = max(1, min(limit, 50))
    pipeline = [
        {
            "$match": {
                "isDeleted": {"$ne": True},
                "isPublic": {"$ne": False},
                "userId": {"$exists": True},
            }
        },
        {
            "$addFields": {
                "siteKey": {
                    "$cond": [
                        {"$gt": [{"$ifNull": ["$domain", ""]}, ""]},
                        "$domain",
                        {"$ifNull": ["$url", "未知网站"]},
                    ]
                }
            }
        },
        {
            "$group": {
                "_id": "$siteKey",
                "count": {"$sum": 1},
                "userIds": {"$addToSet": "$userId"},
                "title": {"$first": "$title"},
            }
        },
        {
            "$project": {
                "_id": 0,
                "domain": "$_id",
                "title": 1,
                "count": 1,
                "userCount": {"$size": "$userIds"},
            }
        },
        {"$sort": {"count": -1, "userCount": -1, "domain": 1}},
        {"$limit": limit},
    ]
    results = await collection.aggregate(pipeline).to_list(length=limit)
    return results


# ==========================================
# 第十一部分：AI 对话接口
# ==========================================
@app.post("/api/chat")
async def chat_with_ai(req: ChatRequest, current_user: dict = Depends(get_current_user)):
    try:
        system_prompt = "你是一个智能云端书签助手。请你用简短、友好的中文，回答用户关于这个书签网站的任何问题。"
        response = llm_client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": req.message},
            ],
            temperature=0.7,
            max_tokens=500,
        )
        return {"reply": response.choices[0].message.content}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ==========================================
# 第十二部分：健康检查（供 Render 等平台探活）
# ==========================================
@app.get("/api/health")
async def health_check():
    return {"status": "ok", "service": "cloud-bookmarks-backend"}
