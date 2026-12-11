# 小晴 · 天气对话助手

一个「能记住你在说什么」的轻量天气助手：用一句自然语言问天气，它直接告诉你**穿什么、带什么**，而不是甩给你十几个气象指标。

- 对话是唯一入口：`/chat` 同步返回，`/chat/stream` 用 SSE 逐字推送
- 只查天气、只给穿搭，不做检索、不做知识库、不建业务数据库
- 记忆只存在 Redis：LangGraph checkpointer 保存多轮状态，7 天 TTL
- 穿搭判断由 Python 规则引擎完成，模型只负责理解问题、选工具和组织语言

## 目录结构

```text
AI_weather_assistant/
├── src/
│   ├── api/
│   │   ├── main.py              # FastAPI 入口、lifespan、CORS
│   │   ├── schemas.py           # 请求/响应/穿搭卡模型
│   │   └── routers/
│   │       └── chat.py          # /chat、/chat/stream
│   ├── prompts/
│   │   └── xiaoqing.md          # 小晴的人设与输出规则
│   ├── config.py                # 环境变量集中配置
│   ├── rules.py                 # 穿搭规则引擎（温度分档 + 修正）
│   ├── tools.py                 # 唯一的天气工具（wttr.in）
│   └── weather_graph.py         # LangGraph 图 + 记忆 + 滚动摘要
├── tests/
│   ├── test_rules.py            # 规则单测，不依赖网络
│   └── test_api.py              # 端到端验收（需服务启动）
├── .github/workflows/build.yml  # 语法检查 + 构建推送到 ghcr
├── .env.example                 # 环境变量模板
├── Dockerfile
├── docker-compose.yml           # redis + app 两个容器
├── pyproject.toml
└── requirements.txt
```

## 快速开始

### 方式一：Docker Compose（推荐）

```bash
cp .env.example .env        # 填入 DEEPSEEK_API_KEY
docker compose up -d --build
docker compose ps           # aw-redis 和 aw-app 都应 healthy
```

服务只监听 `127.0.0.1:8000`，避免直接暴露到局域网。需要手机/同网段访问时，把 `docker-compose.yml` 里 app 的端口改成 `0.0.0.0:8000:8000`。

### 方式二：本地运行

```bash
uv sync                     # 或 pip install -r requirements.txt
docker compose up -d redis  # 只起 Redis
uv run uvicorn src.api.main:app --reload --port 8000
```

> Redis 必须用 **Redis Stack**（带 RedisJSON / RediSearch），普通 `redis:7` 镜像会让 `AsyncRedisSaver` 初始化失败。

## 接口

### `POST /chat`

```bash
curl -s http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"今天深圳穿什么？","session_id":"demo-001"}'
```

```json
{
  "answer": "今天深圳体感 28℃，短袖配薄长裤就够，记得防晒。体感偏高、紫外线 7 级，中午尽量走阴凉处。数据时间 2026-12-11 15:40，仅供参考。",
  "card": {
    "band": "温热",
    "summary": "体感28℃，短袖T恤配薄长裤，注意防晒",
    "upper": "短袖T恤或薄衬衫",
    "lower": "薄长裤或长裙",
    "accessories": ["太阳镜", "遮阳帽"],
    "carry": ["防晒霜"],
    "tips": ["出汗较多，记得补水", "紫外线较强，尽量走阴凉处"],
    "basis": "体感28℃，气温28℃，降水10%，紫外线7级，风力2级，湿度60%"
  },
  "data_time": "2026-12-11 15:40"
}
```

同一个 `session_id` 共享记忆。第二轮直接问「那明天呢？」，不需要重复城市。

### `POST /chat/stream`

```bash
curl -N http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"question":"明天广州穿什么？","session_id":"demo-002"}'
```

SSE 事件：

```text
data: {"type":"delta","content":"明天广州"}
data: {"type":"delta","content":"体感 24℃……"}
data: {"type":"card","card":{...},"data_time":"2026-12-11 15:41"}
data: {"type":"done"}
```

出错时是 `{"type":"error","message":"生成中断，请重试"}`。

请求参数：

| 字段 | 类型 | 说明 |
|---|---|---|
| `question` | string | 1—2000 字，空字符串会被 422 拒绝 |
| `session_id` | string | 1—64 字，默认 `default`；相同 ID 共享 Redis 记忆 |

没有鉴权、没有限流、没有 `/health`。服务存活由 compose 的 TCP 健康检查判断。

## 穿搭规则

`src/rules.py` 按**体感温度**分 6 档，再叠加降水、紫外线、风力修正：

| 体感温度 | 分档 | 上装 | 下装 | 配件 |
|---|---|---|---|---|
| ≤ 0℃ | 极寒 | 羽绒服/厚棉服 + 加绒毛衣 | 加绒长裤/保暖秋裤 | 毛线帽、围巾、手套 |
| 0—10℃ | 寒冷 | 羽绒服/呢大衣/厚夹克 | 加绒长裤/厚牛仔裤 | 围巾 |
| 10—18℃ | 微凉 | 夹克/风衣/薄羽绒 + 长袖 | 长裤 | — |
| 18—24℃ | 舒适 | 长袖T恤/薄衬衫/薄针织 | 长裤/牛仔裤 | — |
| 24—30℃ | 温热 | 短袖T恤/薄衬衫 | 薄长裤/长裙 | 太阳镜 |
| > 30℃ | 炎热 | 短袖/背心/速干衣 | 短裤/薄裙 | 遮阳帽、太阳镜 |

修正规则：

- 降水概率 ≥ 40%：带折叠伞；≥ 70%：提醒穿防滑鞋
- 紫外线 ≥ 6：带防晒霜、加遮阳帽；≥ 8：提醒补涂
- 风力 ≥ 5 级：外套选防风款；≥ 7 级：建议别打伞
- 湿度 ≥ 80% 且体感 ≥ 26℃：提醒选透气速干面料
- 早晚温差 ≥ 8℃：提醒带薄外套
- 体感 ≤ 0℃：提醒路面可能结冰

所有阈值都是 `BANDS` 常量和 `render_outfit` 里的显式判断，改起来不用碰模型。

## 记忆设计

- **checkpointer**：`AsyncRedisSaver`，`thread_id = weather:{session_id}`，TTL 7 天（`REDIS_TTL_MINUTES=10080`，单位是分钟）
- **滑动窗口**：每次只把最近 12 条消息（约 6 轮）送进模型
- **滚动摘要**：窗口外再积压 12 条时，把旧对话压成 ≤120 字摘要写回 state，只保留城市、日期、偏好和已给出的结论
- **天气缓存**：`weather:{城市}:{日期}:{时段}`，TTL 10 分钟，重复追问不重复打 wttr.in

## 测试

```bash
# 规则 + 工具解析单测：不联网、不启动服务
pytest tests -q

# 端到端验收：需要 Redis + 服务 + 真实 Key + 外网
RUN_INTEGRATION=1 BASE_URL=http://127.0.0.1:8000 pytest -m integration -v
```

验收用例对应报告 N1 / N3 / E1 / E3 和 SSE 主链路。

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 无（必填） | DeepSeek Key |
| `DEEPSEEK_API_URL` | `https://api.deepseek.com/v1` | OpenAI 兼容地址 |
| `MODEL` | `deepseek-flash` | 模型名 |
| `REDIS_URL` | `redis://localhost:6379/0` | 容器内会被覆盖成 `redis://redis:6379/0` |
| `REDIS_TTL_MINUTES` | `10080` | 记忆 TTL，单位分钟（7 天） |
| `WEATHER_TIMEOUT` | `12` | wttr.in 超时秒数（容器内实测 6—7 秒） |
| `WEATHER_RETRIES` | `1` | 天气查询失败后的重试次数 |
| `WEATHER_CACHE_TTL` | `600` | 天气缓存秒数 |
| `LOG_LEVEL` | `INFO` | 日志级别 |

## 数据来源与边界

- 天气数据来自 [wttr.in](https://wttr.in/) 的 `format=j1`，免 Key，覆盖实况 + 未来 3 天 + 分时；只保留回答需要的字段，原始数据不进 prompt。
- 中文城市走内置别名表（约 50 个常用城市），未命中会透传；「深圳湾 / 南山公园」这类地点会先去掉后缀再查。
- 只支持今天、明天、后天；更远的日期会返回明确错误，不编造。
- 穿搭建议仅供参考，极端天气请以官方预警为准。

## 与课程设计报告的关系

报告里的检索、Postgres、JWT、限流、多模态、MCP 文件工具都没有带过来——这个项目只保留「对话 + 天气工具 + Redis 记忆 + 穿搭规则」这一条主链路，属于报告 MVP 的最小可运行实现。
