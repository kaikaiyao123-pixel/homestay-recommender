# 民宿房源智能推荐系统（MVP）

[![Tests](https://github.com/kaikaiyao123-pixel/homestay-recommender/actions/workflows/test.yml/badge.svg?branch=master)](https://github.com/kaikaiyao123-pixel/homestay-recommender/actions/workflows/test.yml)

一个可运行的民宿推荐 MVP：用户填写偏好 → 系统给出带理由的推荐 → 用户反馈沉淀到数据库。

🔗 **GitHub 仓库**：https://github.com/kaikaiyao123-pixel/homestay-recommender

🌐 **在线作品集**：https://kaikaiyao123-pixel.github.io/homestay-recommender/

## 功能

- **偏好问卷**：目的地、预算区间、入住人数、风格标签
- **智能推荐**：基于内容匹配 + 规则加权（标签、目的地、价格、评分、人数），输出可解释的推荐理由
- **房源浏览**：卡片列表、房源详情；卡片按房源标签展示内联 SVG 场景插画（海景/湖景/山景/古城/温泉/田园/默认），零外部依赖
- **地图找房**：推荐结果支持「列表 / 地图」切换，基于腾讯地图 GL JS 展示 GCJ-02 近似坐标的价格气泡标记（内联 SVG），按所选日期显示余量并可点击标记查看详情或直接预订；未配置 Key 或 SDK 加载失败时自动提示并降级为列表视图
- **房源图片与管理后台**：管理员在 `admin.html` 为房源批量上传照片、设封面、排序、删除；前台卡片/订单/地图使用封面图，详情弹窗展示图集，未上传或加载失败自动回退内联 SVG 插画
- **完整运营后台**：单页 `admin.html` 左侧导航 + 七大多视图（概览 / 房源与库存 / 订单 / 支付与财务 / 用户与权限 / 内容与客服 / 设置与审计）；`admin / operator / viewer` 三级角色 + 用户启停 + 全量写操作审计；房源基础信息可编辑与上下架（`listing_overrides` 覆盖表），按夜库存日历与容量调整；跨用户订单/支付/财务视图、管理员代办入住/退房/取消/强制退款、运行时配置热更新；趋势图为内联 SVG，零外部依赖
- **反馈闭环**：收藏 / 跳过 / 不喜欢写入 SQLite，仅影响当前用户的推荐排序
- **用户隔离**：反馈按登录身份隔离存储，不同用户互不干扰
- **登录注册**：独立页面 `login.html`，支持登录/注册双模式与回跳；用户名密码注册/登录，JWT（HS256）凭证；身份由服务端从 token 解析，**不再信任请求体的 client_id**，杜绝冒充
- **强制登录**：未登录访问主页自动跳转登录页（带 `next` 回跳），接口返回 401 时清理凭证并跳转；已取消前端自动游客凭证，全部功能需登录后使用（后端保留游客凭证接口兼容旧客户端，登录/注册时仍可迁移历史游客反馈）
- **可插拔模型层**：Ranker 协议 + ItemCF 协同过滤，模型分与规则分融合；无模型时行为不变
- **大模型 Agent Loop**：思考 → 工具调用 → 观察 → 再决策，真实调用 OpenAI-compatible 大模型；返回可审计的逐轮轨迹，无密钥时自动降级为确定性启发式 Loop
- **反馈幂等**：同一用户对同一房源的反馈以最新一次为准（覆盖而非累加），刷新页面后按钮状态保持一致
- **输入校验**：拒绝矛盾的预算区间（最低价 > 最高价）
- **冷启动降级**：目的地无匹配房源时推荐热门房源并提示，不返回空白结果
- **种子数据**：40 条房源，覆盖 10 个目的地、20 个风格标签
- **多日预订与按夜库存**：入住/离店日期区间（离店日不占当晚），按天展示余量与总价（单价快照 × 晚数 × 间数）；单事务内按日期升序原子扣减每晚库存，任一晚不足整单回滚，绝不超卖；支持幂等键防重复提交
- **订单状态与入住退房**：订单状态机 `待支付 → 待入住 → 已入住 → 已退房`，待支付可随时取消，已支付入住前可取消（全额退款），逾期未入住自动关闭；用户本人可办理入住/退房（支持提前退房并释放未住夜库存），所有流转写入事件时间线
- **在线支付（Mock 收银台）**：下单先锁库存进入 `pending_payment`，15 分钟内完成支付才确认订单，超时自动关闭并释放房间；独立收银台 `pay.html` 展示金额、倒计时与模拟二维码，支持模拟支付成功/失败/取消；支付确认与网关回调均为条件更新幂等，回调验签 + 金额校验，已支付订单入住日前取消全额退款；支付网关抽象为可插拔 Provider（默认 Mock），真实网关按 `PAYMENT_PROVIDER` 切换
- **订单中心**：「我的订单」按身份隔离展示历史预订（状态徽章、入住/离店日期、晚数、总价、订单号、支付状态与时间线），待支付订单提供「去支付/取消订单」，已支付订单提供入住/退房/取消退款，支持分页、状态筛选与累计消费统计；订单只从 JWT 解析身份（后端兼容游客凭证），客户端无法查他人订单
- **智能客服**：右下角悬浮图标发起自然语言对话，客服可查房源/余量/反馈并给具体方案；只读不代订，会话按用户隔离，无密钥时离线降级
- **即时通讯**：悬浮面板「智能助手 / 人工客服」双 tab；每位用户一个固定会话，用户与运营真人客服通过 WebSocket 实时双向聊天，含一次性握手票据、Origin 白名单、心跳、输入中、已读回执与未读数；消息先落库再广播且 `client_msg_id` 幂等，断线指数退避重连并按 `after_id` 增量补齐；后台第八视图「即时通讯工作台」支持接单/关闭/回复与审计；与 AI 客服会话表完全隔离
- **微服务拆分（A→B→C 渐进）**：方案 A 把 AI 路由（推荐 / Agent / 客服）收口为独立 `app/ai_api.py` APIRouter，交易链路不动、openapi 契约逐字不变；方案 B 提供可独立部署的 AI 服务（`services/ai`，双模式：`AI_SERVICE_MODE=embed` 本地直连 / `remote` 经内网 HTTP 转发）与 IM 服务（`services/im`，Redis pub/sub 跨实例广播、实例 ID 防回环）；方案 C 把剩余路由切为 `user/listing/transaction` 三个领域 APIRouter（只换挂载、函数体与 docstring 一字不动，64 paths 契约零漂移），新增 transaction / listing / user 三个独立服务与 Nginx API 网关（按领域前缀分流、透传身份头、WebSocket 独立 Upgrade）——**强一致组（库存/订单/支付 6 表）内聚在 transaction-svc 单事务，不引入跨服务 Saga**，网关未匹配路径兜底到聚合 app 作回退；共享 JWT 本地验签、ticket 存共享库，前端契约与移动端契约零改动（方案见 `docs/MICROSERVICE_DESIGN.md` 与 `docs/MICROSERVICE_C_DESIGN.md`）

## 技术栈

- **前后端分离**：前端 Nginx 独立托管，后端 FastAPI 纯 API，通过 CORS 跨域通信
- 后端：Python 3.12+ / FastAPI + SQLAlchemy Core + PyJWT
- 数据库：**PostgreSQL 16**（生产/docker）+ SQLite（本地与测试，零配置）
- 前端：原生 HTML/CSS/JS 单页（零构建；除地图按需加载腾讯官方 SDK 外无外部依赖），`config.js` 注入 API 基址、地图 Key 与 WebSocket 地址
- 认证：JWT（HS256）+ pbkdf2_hmac 加盐哈希（200000 轮）+ 恒定时间比较
- 编排：Docker Compose 一键拉起 db + redis + backend + ai + im + transaction + listing + user + gateway + frontend 十服务（领域服务可独立部署扩缩，Nginx 网关按前缀分流，默认单端口启动仍可用聚合 app 兼容；方案见 `docs/MICROSERVICE_C_DESIGN.md`）
- 测试：pytest + FastAPI TestClient（451 项，含即时通讯票据/实时帧/限流自检、CI 配置自检、鉴权越权矩阵、生产密钥强制、独立登录页自检、收银台自检、支付幂等与回调验签、地图找房与合规自检、JSON 解析容错、订单列表闭环、Docker 前端页面完整性、多端契约一致性与反向注入自检、语义检索 20 条评测集与哈希向量自检、UI 设计页发布一致性自检、角色化主页路由自检）
- CI：GitHub Actions，push/PR 时在 Python 3.11/3.12/3.13 三个版本自动跑测试

## 启动

### 方式 A：Docker Compose 一键（前后端分离 + PostgreSQL，推荐）

```bash
# 1. 准备环境变量（首次）
cp .env.example .env
#   编辑 .env：设置 POSTGRES_PASSWORD、JWT_SECRET 强随机值

# 2. 一键构建并启动三个服务
docker compose up --build -d

# 3. 浏览器打开前端
http://localhost:8080

# 后端 API 文档：http://localhost:8000/docs
```

`docker compose down` 停止；数据保存在命名卷 `pgdata`，重建容器不丢数据。
前端 API 基址由 `API_BASE_URL` 注入到 `config.js`，跨域来源由 `CORS_ORIGINS` 控制；即时通讯 WebSocket 走同源 `/api/im/ws`（Nginx Upgrade 反代到后端），地址由 `WS_BASE_URL` 注入。

### 方式 B：本地单端口（SQLite，零配置，适合开发/测试）

```bash
# 1. 安装依赖（使用隔离 venv）
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt

# 2. 启动服务（前端由 FastAPI 一并托管）
uvicorn app.main:app --reload --port 8000

# 3. 浏览器打开
http://localhost:8000
```

未设置 `DATABASE_URL` 时自动用 SQLite 文件 `data/homestay.db`（由 `HOMESTAY_DB_PATH` 可改）；
`SERVE_FRONTEND=0` 可关闭静态挂载，让后端变纯 API。接口文档：http://localhost:8000/docs

## 测试

```bash
pytest tests/ -q
```

当前共 519 项测试，覆盖数据模型、推荐算法、API 接口、用户隔离、反馈幂等性、输入校验、冷启动降级、JWT 认证、鉴权防串号（越权矩阵）、生产密钥强制、游客迁移、模型层、大模型客户端、Agent Loop、库存并发预订、智能客服、PostgreSQL 时间戳迁移、多日预订与按夜库存、并发抢房与整单回滚、幂等重放、取消回补、入住/退房状态机、逾期未入住、订单越权隔离、旧数据迁移、在线支付（下单锁库存、Mock 支付成功/失败/重试、支付幂等、回调验签与金额校验、超时释放、待支付取消、已支付退款、支付与取消并发竞态、支付越权隔离）、地图找房（GCJ-02 坐标合法性、视野/标签/价格过滤、按日期余量、参数校验）、房源图片（纯标准库校验 JPG/PNG/WebP 魔数与尺寸、批量上传、管理员越权矩阵、封面唯一、排序/删除同步删文件、静态托管 nosniff）、运营后台（角色矩阵、停用用户 token 失效、审计日志、房源覆盖层与下架兼容、库存容量边界、管理员代办与强制退款幂等、指标与财务对账、趋势按北京时间分组、设置白名单与运行时生效）、即时通讯（一次性票据/过期与伪造拒绝、Origin 白名单、双连接实时收发、消息幂等与增量补齐、内容与限流、越权串号、已读未读、viewer 只读与接单关闭审计、AI 客服隔离）、多端接入（Android/iOS 路径常量与服务端 OpenAPI 一致性、双端常量逐字对齐、IM 帧协议、Keystore/Keychain 凭证安全、深链语义、PWA 离线资源、Xcode 工程完整性及反向注入）、管理后台多视图自检与反向注入、前端自检、本地生活风格首页自检（暖黄令牌、8 分类金刚区联动、卡片流、防闪烁、地图合规、品牌中性，含反向注入）、强制登录自检、独立登录页自检、收银台自检、地图 UI 与合规自检、JSON 解析容错、订单列表闭环、CI 配置自检、Docker 前端页面完整性、作品集交付物自检、语义检索（哈希向量确定性/L2 归一化、20 条 query Top-1 与 recall@5、缓存失效、语义不越目的地硬约束、反向注入）、UI 设计页发布一致性（设计原型同步到 Pages 发布目录且与源文件逐字一致、作品集入口链接可达）、角色化主页路由（config.js 唯一映射 homeForRole、登录后按角色落地、next 角色匹配校验、运营角色越权回退后台、user 越权回退用户端、管理员预览用户端入口、首屏防闪烁，含反向注入）、init_db 幂等 DDL 缓存（按库标识缓存建表、重复调用不重跑 DDL、旧单回填与运行时配置每次重载、切库/引擎重置重建、含反向注入）、订单列表 N+1 修复（封面与房源一次批量预取、列表只查一次、详情逐行路径兼容、响应逐字节等价）、网关与前端 Nginx 动态 DNS（Docker 内嵌 resolver、upstream zone+resolve、容器重建换 IP 自动切换、含反向注入）、封面批量查询单 SQL 化（cover_for_listings 40 次查询降为 1 次、选图语义封面优先/排序号次之/id 兜底、等价性覆盖）、列表与推荐请求内查询合并（余量与封面单连接批量取、all_listing_ids 免模型构造、单次 init_db、等价性与调用次数守护）、登录单查询与后台房源列表批量化（用户与角色一次取回、覆盖层/图片数/余量/封面全批量、120 次逐条查询降为 5 条、响应字段等价）、IM 运营工作台会话列表批量取最后消息（JOIN MAX(id) 单查询替代逐会话查询）、后台支付/反馈/会话列表 SQL 侧筛选分页与单事务用户映射（全表拉取改为 COUNT+LIMIT、独立连接合并、筛选下推、等价性与查询次数守护）、后台订单列表 SQL 侧筛选分页与合并状态扫描（状态/房源/支付/日期/用户名与订单号下推 SQL、COUNT+LIMIT、expire_stale_bookings 单事务替代成对扫描、路由去重、等价性与调用次数守护）、容器 entrypoint 注入不破坏角色映射（逐行替换运行时变量、保留 homeForRole/isOpsRole 登录跳转函数、反向注入）、全站暖黄视觉统一（登录/收银台/后台与首页共用 --mt-* 令牌、层叠覆盖不动 JS/DOM、标签配对与反向注入）、首页认证栏入口清理（移除安装到桌面按钮、[hidden] !important 覆盖 display 使登录后登录键与普通用户后台入口真正隐藏、含反向注入）、顶栏关键词真实搜索（GET /api/listings?q= 覆盖 title/location/description/tags、空格分词 AND、大小写不敏感、与 destination/tag 组合、结果复用推荐卡片流与空结果提示、含反向注入）、推荐结果进程内缓存（有界 LRU+TTL、键含偏好/身份/反馈指纹、命中跳过语义拟合但余量封面实时注入、存取深拷贝、含反向注入）、登录 token 滑动续期（POST /api/token/refresh 免密换 token、过期/伪造/停用/游客凭证 401、网关分流 user_svc、前端临近过期静默续期、含反向注入）。

## API 一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查 |
| GET | `/api/listings` | 房源列表（支持 `destination`、`tag` 筛选） |
| GET | `/api/map/listings` | 地图找房标记：返回带 GCJ-02 近似坐标的房源，支持 `destination`/`tags`（逗号分隔且全部命中）/`price_min`/`price_max`/`bounds`（`min_lat,max_lat,min_lng,max_lng`）/`check_in`/`check_out`，按所选日期区间最小余量返回 |
| GET | `/api/listings/{id}` | 房源详情 |
| GET | `/api/listings/{id}/images` | 房源图片列表（按展示顺序，含封面标记） |
| GET | `/uploads/{filename}` | 上传图片静态访问（`nosniff` + 缓存头） |
| GET | `/api/tags` | 标签词表 |
| GET | `/api/destinations` | 目的地列表 |
| POST | `/api/register` | 注册并签发 JWT（可带 `guest_client_id` 迁移反馈） |
| POST | `/api/login` | 登录并签发 JWT |
| GET | `/api/me` | 查看当前登录身份 |
| POST | `/api/recommend` | 获取推荐（带 `Authorization: Bearer <token>` 时身份以 token 为准） |
| POST | `/api/recommend-agent` | 大模型 Agent Loop 推荐，返回 `recommendations` + `agent_trace` + `mode`/`llm_used`/`rounds`/`fallback` |
| GET | `/api/listings/{id}/calendar` | 按天查询容量与余量（`from`/`to`，默认今天起 30 天） |
| GET | `/api/listings/{id}/availability` | 查询日期区间可订性、最低余量与总价（`check_in`/`check_out`/`rooms`） |
| POST | `/api/bookings` | 多日预订：`check_in`/`check_out`/`rooms`/`guests`/`idempotency_key`；按夜原子扣减并创建待支付订单与支付单，返回 `payment_no`/`payment_amount`/`hold_expires_at`/`pay_url`，售罄 409 并指出冲突日期 |
| GET | `/api/payments/{payment_no}` | 查询支付单状态（金额、支付状态、订单状态、倒计时截止时间与支付事件；仅本人） |
| POST | `/api/payments/{payment_no}/pay` | 模拟收银台确认支付：`{"result":"success"\|"fail"}`；仅 Mock 网关启用、仅本人；成功幂等确认订单，失败可重试 |
| POST | `/api/payments/notify/{provider}` | 支付网关异步回调：验签 + 金额校验 + 幂等应用结果（无需 JWT） |
| GET | `/api/orders` | 订单列表（支持 `status` 筛选），返回日期、晚数、总价、状态、支付信息与 `can_pay`/`can_check_in`/`can_check_out`/`can_cancel` |
| GET | `/api/orders/{id}` | 订单详情 + 状态事件时间线 + 支付事件（仅本人） |
| POST | `/api/orders/{id}/check-in` | 办理入住（仅本人，入住日当天至离店日前） |
| POST | `/api/orders/{id}/check-out` | 办理退房（仅本人，已入住；支持提前退房释放剩余夜） |
| POST | `/api/orders/{id}/cancel` | 取消订单（仅本人）：待支付直接关闭支付单并释放库存；已支付入住日前取消全额退款并释放库存 |
| GET | `/api/bookings/count` | 预订流水条数（可按 `listing_id` 过滤） |
| POST | `/api/chat` | 智能客服对话，返回 `reply`/`session_id`/`mode`/`tools_used` |
| GET | `/api/chat/history` | 读取客服会话历史（需 `session_id` + `client_id`，按身份隔离） |
| POST | `/api/im/ticket` | 用 JWT 换 60 秒一次性 WS 握手票据（票据只存前端内存） |
| WS | `/api/im/ws?ticket=...` | 即时通讯实时通道：`send`/`ack`/`message`/`typing`/`read`/`presence`/`ping`，关闭码 4401/4403 |
| POST · GET | `/api/im/conversations` | 创建/复用固定会话；我的会话列表（未读数、最后一条） |
| GET | `/api/im/conversations/{id}/messages` | `after_id` 增量拉取消息（断线补齐），仅本人或后台角色 |
| POST | `/api/im/conversations/{id}/message` · `/read` | 用户 HTTP 发送兜底（WS 断开时）与已读回执 |
| GET | `/api/admin/im/conversations` | **后台**：全用户会话列表（用户名、未读、最后消息、状态筛选） |
| GET | `/api/admin/im/conversations/{id}/messages` | **后台**：工作台会话消息（view 及以上） |
| POST | `/api/admin/im/conversations/{id}/assign` · `/close` · `/message` | **运营**：接单 / 关闭（写审计）/ HTTP 回复兜底 |
| GET | `/api/admin/listings` | **管理员**：房源列表 + 图片数量与封面缩略图 |
| GET | `/api/admin/listings/{id}/images` | **管理员**：房源图片管理列表 |
| POST | `/api/admin/listings/{id}/images` | **管理员**：`multipart/form-data` 批量上传（单次 ≤ 10 张），返回新记录与逐文件错误 |
| PATCH | `/api/admin/images/{image_id}` | **管理员**：设为封面（同房源其它图片自动取消封面） |
| PUT | `/api/admin/listings/{id}/images/order` | **管理员**：批量排序（须包含该房源全部图片 id） |
| DELETE | `/api/admin/images/{image_id}` | **管理员**：删除记录与磁盘文件，删封面后自动顺延 |
| GET | `/api/admin/overview` | **后台**：核心指标（用户/房源/订单状态分布/营收/退款/净收入/客单价） |
| GET | `/api/admin/trends?days=14` | **后台**：每日新增订单/支付成功/取消/营收（北京时间自然日） |
| GET | `/api/admin/alerts` | **后台**：即将超时、今日入住、待退房、售罄日期与异常支付待办 |
| PATCH | `/api/admin/listings/{id}` | **运营**：编辑房源基础信息，写入 `listing_overrides` 覆盖表（价格快照保护历史订单） |
| POST | `/api/admin/listings/{id}/online` · `/offline` | **运营**：上下架；下架后不出现在推荐/列表/地图，历史订单仍可查 |
| GET | `/api/admin/listings/{id}/inventory` | **后台**：按夜库存日历（总容量/已占用/剩余） |
| PUT | `/api/admin/listings/{id}/inventory` | **运营**：批量调整容量，低于已占用返回 409 |
| GET | `/api/admin/orders` · `/api/admin/orders/{id}` | **后台**：跨用户订单列表（状态/用户/日期/支付筛选 + 分页）与详情时间线 |
| POST | `/api/admin/orders/{id}/action` | **运营**：代办 `check_in` / `check_out` / `cancel` / `refund`，复用同一状态机与事务 |
| GET | `/api/admin/payments` · `/api/admin/finance/summary` | **后台**：支付流水与营收/退款/净收入/客单价汇总 |
| GET | `/api/admin/users` · `PATCH /api/admin/users/{id}` | **管理员**：用户列表、角色调整与启停（禁止停用自己、保留最后一个管理员） |
| GET | `/api/admin/feedback` · `/api/admin/chat/sessions` | **后台**：反馈与客服会话只读视图 |
| GET | `/api/admin/settings` · `PATCH /api/admin/settings` | **后台**：运行时配置读取；**管理员**修改白名单 key 并即时生效 |
| GET | `/api/admin/audit-log` | **管理员**：后台写操作审计日志（操作人/动作/目标/IP/before/after） |
| POST | `/api/feedback` | 记录反馈（身份以 token 为准） |
| GET | `/api/feedback` | 查看反馈（带 token 查当前用户，否则按 `client_id`） |

JWT 密钥取环境变量 `JWT_SECRET`；未设置时使用开发默认值（本地可离线运行），**生产环境务必设置强随机密钥**。

## 大模型 Agent Loop（可选）

`/api/recommend-agent` 是真正的 Agent 循环：**思考 → 调用工具 → 观察结果 → 再决策 → 输出排序**，前端「AI 深度推荐」按钮会展示每一轮的轨迹。

可用工具：`search_listings`（检索候选房源）、`get_user_feedback`（读取历史反馈）、`rerank_with_itemcf`（协同过滤重排）。响应中的 `agent_trace` 逐轮记录思考、工具名、参数与观察结果。

配置任意 OpenAI-compatible 服务即可**真实调用大模型**（用标准库发 `POST /chat/completions`，无 SDK 依赖）：

| 环境变量 | 说明 | 默认值 |
|---------|------|--------|
| `LLM_API_KEY` | API 密钥；**未设置时不会联网** | 空 |
| `LLM_BASE_URL` | 兼容端点 | `https://api.openai.com/v1` |
| `LLM_MODEL` | 模型名 | `gpt-4o-mini` |
| `LLM_TIMEOUT` | 单次请求超时（秒） | `20` |

```bash
export LLM_API_KEY="sk-..."
export LLM_BASE_URL="https://api.deepseek.com/v1"   # 示例：DeepSeek，也可换成通义/Moonshot/OpenAI 等
export LLM_MODEL="deepseek-chat"
```

未配置密钥时，自动改用确定性启发式策略驱动**同一套循环**（`mode=heuristic`），离线也能完整演示工具调用与轨迹。模型输出非法 JSON、工具名不存在或调用异常时安全降级到规则推荐（`mode=fallback`），接口始终返回 200。模型给出的房源 id 会做存在性校验，编造的 id 不会进入结果。循环轮数有硬上限，不会失控。

Docker Compose 部署时，backend 服务会从 `.env` 读取上述四个 `LLM_*` 变量并注入容器（`docker-compose.yml` 已配置），因此容器内同样能真实调用大模型。密钥只存在本地 `.env`（已被 git 忽略），不会进入镜像或作品集。

**实测记录**：配置 OpenAI-compatible 中转端点后，`POST /api/recommend-agent` 返回 `mode=llm`、`llm_used=true`、`fallback=false`，`agent_trace` 含完整的「思考 → `search_listings` 工具调用 → 观察 → 最终排序理由」多轮轨迹；智能客服 `POST /api/chat` 同样返回 `mode=llm`、`tools_used=['search_listings']`，能结合实时房源数据生成中文推荐。整条链路使用真实大模型输出，非模板拼装。

## 推荐算法

总分 100，由五个维度加权组成：

| 维度 | 权重 | 说明 |
|------|------|------|
| 目的地匹配 | 30 | 房源所在城市与偏好目的地一致 |
| 标签匹配 | 30 | 房源标签与偏好标签的交集比例 |
| 价格匹配 | 20 | 预算内满分，超预算按比例衰减 |
| 评分 | 10 | 房源评分 / 5 × 10 |
| 人数适配 | 10 | 房源可住人数满足需求 |

反馈调整：收藏 +10、跳过 -5、不喜欢 -30。每个用户对每个房源仅保留最新一条反馈，重复提交为覆盖而非累加。总分最终裁剪到 0-100，保持百分制语义。

## 库存与并发预订

每套房源初始 3 间可订房，余量实时显示在房源卡片、详情与推荐结果中。库存按**夜**管理：`room_inventory(listing_id, stay_date)` 记录每晚容量与占用，订单用 `booking_nights` 记录占用的夜晚。下单在单事务内按日期升序执行条件更新 `UPDATE room_inventory SET booked_rooms = booked_rooms + :r WHERE listing_id = :lid AND stay_date = :d AND booked_rooms + :r <= total_rooms`，任一晚未扣到 1 行即整单回滚并返回 409（含冲突日期）；SQLite 用 `BEGIN IMMEDIATE` 写锁，PostgreSQL 靠行级锁，升序加锁避免交叉日期死锁。离店日不占当晚，相邻日期互不冲突。

`tests/test_booking.py` 与 `tests/test_multiday_booking.py` 用多线程 Barrier 对齐发起请求，验证：库存 1 间时 2 人争抢只有 1 人成功；库存 3 间时 10 人抢恰好 3 人成功、余量归零；多日订单某一晚售罄时整单回滚不留部分扣减。

## 在线支付（Mock 收银台）

下单与支付拆成两步：`POST /api/bookings` 先锁库存并创建 `pending_payment` 订单与待支付支付单（金额按「分」存储，取订单 `total_price` 快照），默认保留 15 分钟；前端跳转独立收银台 `pay.html` 展示金额、倒计时与模拟二维码，可模拟支付成功/失败/取消。支付成功用条件更新 `UPDATE payments SET status='paid' WHERE payment_no=:no AND status IN ('pending','failed')` 抢占，并同步 `UPDATE bookings SET status='confirmed' WHERE id=:bid AND status='pending_payment'`，重复支付/重复回调直接幂等返回；支付失败只置支付单 `failed`，订单仍待支付可重试。

- **超时释放**：订单列表/详情/支付查询/支付/下单前惰性扫描 `pending_payment` 且超过 `hold_expires_at` 的订单，关闭支付单、取消订单并回补 `booking_nights` 库存；与支付成功并发时由条件更新保证只有一方生效。
- **回调验签**：`POST /api/payments/notify/{provider}` 由 `app/payments.py` 的 Provider 验签（Mock 用 HMAC-SHA256 模拟真实网关），校验金额与应付一致后才确认，金额不一致记录 `notify_reject` 事件并返回 400。
- **退款**：待支付订单取消直接关闭支付单并释放库存；已支付订单在入住日前取消全额退款（Mock 即时 `paid → refunded`）并释放库存，入住当天及之后不可取消。
- **可插拔网关**：`PAYMENT_PROVIDER=mock` 时注册模拟支付接口；切到真实网关后 `/pay` 自动禁用，仅回调接口生效。相关环境变量：`PAYMENT_PROVIDER`、`PAYMENT_TIMEOUT_MINUTES`、`PAYMENT_CURRENCY`、`MOCK_PAYMENT_SECRET`。

## 管理后台与房源图片

管理员账号由 `.env` 自动创建，**仓库不包含任何默认口令**：

1. 在项目根目录 `.env` 中设置 `ADMIN_USERNAME`（例如 `admin`）与 `ADMIN_PASSWORD`（至少 8 位）；
2. 执行 `docker compose up -d backend frontend` 重建容器（启动时若用户不存在则创建并置 `is_admin=1`；已存在则只提升标记，不改密码）；
3. 用该账号在登录页登录，主页顶部会出现「管理后台」入口；非管理员访问 `admin.html` 会被拦下并返回首页。

后台功能：左侧房源列表可搜索标题/目的地；右侧为所选房源的图片网格，支持多选上传（前端先校验类型与 5MB 限制）、设封面、上移/下移排序、删除（二次确认），并显示原文件名、尺寸与文件大小。前台推荐卡片、订单卡片、地图卡片自动使用封面图，详情弹窗展示主图 + 缩略图图集；未上传图片或图片加载失败时回退到原有的内联 SVG 场景插画。

### 完整运营后台

后台 `admin.html` 采用**左侧导航 + 右侧多视图**（切换视图时才拉数据），七大模块：

| 视图 | 能力 |
|---|---|
| 概览 | 核心指标卡、近 14 天内联 SVG 趋势图、运营待办与订单状态分布 |
| 房源与库存 | 房源基础信息编辑、上下架、按夜库存日历与容量调整；图片管理作为子面板 |
| 订单 | 跨用户筛选/分页、状态与支付时间线、代办入住/退房/取消/强制退款 |
| 支付与财务 | 营收/退款/净收入/客单价、支付单流水 |
| 用户与权限 | 角色调整、启停、订单数与消费额 |
| 内容与客服 | 反馈与客服会话只读查看 |
| 设置与审计 | 运行时配置热更新、操作审计日志 |

权限与数据设计：

- `users.role`（`admin` / `operator` / `viewer`）与 `is_active`；`require_role` 分级依赖，停用用户 token 立即失效。viewer 只读、operator 可处理订单/房源/内容、admin 全部。
- 所有后台写操作写入 `admin_audit_log`（事务成功后记录，失败不落日志），记录操作人、动作、目标、IP 与 before/after。
- 房源编辑写入 `listing_overrides` 覆盖表；`seed.resolve_listings()` 统一合并种子数据与覆盖值，因此推荐、列表、地图、订单展示同步生效，且**不改 seed 源码**。下架房源在公开列表/详情/地图过滤，历史订单仍通过含下架的 `resolve_listing` 展示。
- 管理员代办复用用户侧同一状态机与事务（条件 UPDATE、按夜释放、支付单退款、事件时间线），事件里记录真实管理员；强制退款幂等。
- 营收口径：`total_price` 累加、排除 `cancelled / pending_payment / no_show`，与用户侧 `get_order_stats` 一致；趋势按北京时间自然日分组。
- 运行时配置仅允许白名单 key（`allow_same_day_cancel` / `payment_timeout_minutes` / `initial_rooms`），写入 `admin_settings` 并立即覆盖内存常量。

上传规格与安全边界：

| 项 | 规格 |
|---|---|
| 格式 | 仅 JPG / PNG / WebP；用**文件头魔数与结构**判定（JPEG SOF、PNG IHDR、WebP VP8/VP8L/VP8X 解析尺寸），不信任扩展名与 `Content-Type`；拒绝 SVG |
| 大小 / 数量 | 单文件 ≤ 5MB，单次 ≤ 10 张，单房源 ≤ 12 张（超限 413/422） |
| 依赖 | **不新增依赖**：`app/images.py` 用纯标准库解析 multipart 与图片结构，无需 `python-multipart` / Pillow；原样存储，不重编码 |
| 文件名 | 服务端 `uuid4` 生成，原文件名只用于展示；读写均做 `basename`/扩展名白名单校验，杜绝路径穿越 |
| 存储 | `listing_images` 表记录元数据，文件落在 `uploads` 命名卷（Docker），Nginx 把 `/uploads/` 反代到后端，容器重建不丢图 |
| 一致性 | 入库失败回滚并删除已写文件；删除记录同步删磁盘文件；删除封面自动把下一张设为封面 |
| 响应头 | `X-Content-Type-Options: nosniff` + `Cache-Control: public, max-age=86400` |
| 权限 | 所有 `/api/admin/*` 要求有效 JWT 且具备对应后台角色（未登录 401 / 权限不足 403）；公开只读接口无需登录 |

相关环境变量（均见 `.env.example`）：`ADMIN_USERNAME`、`ADMIN_PASSWORD`、`UPLOAD_DIR`（本地开发时指定上传目录，默认 `./uploads`；Docker 下由 `docker-compose.yml` 固定为 `/app/uploads`）。备份只需备份 `uploads` 卷与 `listing_images` 表。

## 地图找房（腾讯地图 GL JS）

推荐结果区右上角可切换「列表 / 地图」。地图使用**腾讯位置服务 JavaScript API GL**（合规白名单地图源），坐标统一为 **GCJ-02**，40 条房源坐标为所在村镇/景区中心的近似值（约 100m 级）。价格气泡图标为内联 SVG（`data:image/svg+xml`），不引用任何外部图片；点击标记可查看所选日期余量、总价，并直接查看详情或预订（复用现有下单与收银台流程）。未配置 Key 或 SDK 加载失败时，页面会提示并自动切回列表视图，不影响其他功能。

### 如何申请并配置腾讯地图 Key

1. 打开腾讯位置服务官网 <https://lbs.qq.com/>，用 QQ 或微信登录。
2. 进入「控制台」→「应用管理」（<https://lbs.qq.com/dev/console/application/mine>），点击「创建应用」，填写应用名称（如 `homestay-map`）并选择应用类型，保存。
3. 在该应用下点击「添加 Key」：
   - Key 名称随意（如 `web-map`）；
   - 启用产品勾选 **JavaScript API GL**（Web 端）；
   - **域名白名单 / Referer 白名单**：开发阶段可先填 `localhost` 或 `*`，上线后改成实际部署域名（如 `https://your-domain.com/*`），防止 Key 被其他站点盗用。
4. 复制生成的 Key（形如 `XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`）。
5. 在项目根目录 `.env` 中写入（`.env` 已被 git 忽略，不会提交）：

   ```bash
   TMAP_KEY=你的Key
   ```

6. 重建前端容器让 entrypoint 把 Key 注入 `config.js`：

   ```bash
   docker compose up -d --force-recreate frontend
   ```

7. 验证：`curl -s http://localhost:8080/config.js` 应能看到 `window.__TMAP_KEY__ = '你的Key';`；打开页面完成推荐后切到「地图」，即可看到底图与价格气泡。

> 说明：本部署为纯静态前端 + 自有 Key 模式，Key 会出现在 `config.js` 中（前端可见），因此**务必配置 Referer 白名单**并只放在 `.env`；不要把真实 Key 提交到仓库。若暂不申请 Key，地图入口会自动降级为列表视图，其余功能不受影响。相关环境变量：`TMAP_KEY`（`docker-compose.yml` 已透传到 frontend 容器）。

## 即时通讯（WebSocket）

前台悬浮面板分「智能助手」（原 `/api/chat` 逻辑完全不变）与「人工客服」两个 tab；后台 `admin.html` 增加第八个视图「即时通讯工作台」。每位用户只有一个固定会话（`im_conversations` 的 `client_id` 唯一索引），消息与在线状态与 AI 客服的 `chat_sessions` / `chat_messages` 完全隔离。

**实时通道**：浏览器 WebSocket 不能带自定义头，所以先用 `POST /api/im/ticket`（带 `Authorization`）换一个 60 秒一次性票据，再以 `WS /api/im/ws?ticket=...` 握手，服务端立即销毁票据；握手时手工比对 `Origin` 白名单（CORS 对 WS 不生效）防跨站 WebSocket 劫持。身份只从票据解析，客户端声称的 `sender_id` 一律忽略；用户只能进自己的会话，客服订阅 `@agents` 广播频道。

**可靠性**：消息先落库（`client_msg_id` 唯一键幂等）→ 回 `ack` → 广播 `message`；重复提交只重发 `ack`。断线后指数退避重连（1s→30s），用 `after_id` 增量补齐；WS 不可用时用户与客服都有 HTTP 发送兜底。心跳 30s ping、连续 3 次无响应剔除；在线状态、输入中、已读回执与未读数由内存 `ConnectionManager` + 会话表维护，容器重启后自动重建。

**安全与部署**：单条 ≤ 2000 字、10 条/10 秒/连接限流；消息一律 `textContent` 渲染；票据不写 localStorage；停用用户签票与握手均被拒。Nginx 用 `location /api/im/ws` 反代并透传 `Upgrade`/`Connection`、`proxy_buffering off`、`proxy_read_timeout 3600s`；`config.js` 注入 `window.__WS_BASE__`（默认同源 `/api/im/ws`，可用 `WS_BASE_URL` 覆盖）。`requirements.txt` 增加 `websockets>=12.0,<14`（uvicorn `--ws auto` 探测所需，唯一新增依赖）；可调参数见 `.env.example` 的 `IM_TICKET_TTL_SECONDS` / `IM_WS_HEARTBEAT_SECONDS` / `IM_RATE_LIMIT`。

## 智能客服

右下角悬浮图标打开聊天面板，用户用自然语言提问。客服复用 `app/llm.py` 与 Agent 的工具循环，拥有四个**只读**工具：房源检索（含实时余量）、历史反馈、偏好推荐、预订流水。它会先查真实数据再作答，例如"大理洱海边白族院落还剩 2 间，符合湖景偏好，建议点击卡片预订"。

安全边界：客服不执行预订等写操作，只给信息并引导用户点击按钮；用户输入始终作为数据传入，System Prompt 明确防 Prompt 注入；会话存 SQLite 并按 `client_id` 隔离，用户 A 无法读写用户 B 的对话（403）。未配置 `LLM_API_KEY` 时用关键词规则驱动同一套工具循环，离线也能工作。

**健壮性处理：**
- 预算区间校验：`budget_min` 不得大于 `budget_max`，否则返回 422
- 冷启动降级：目的地无匹配房源时，返回不限目的地的热门房源（按评分降序），结果标记 `degraded=true` 并给出提示
- 推荐理由：反馈相关理由优先展示，区分"跳过/不喜欢/收藏"文案

## 多端原生接入（Android / iOS / PWA）

`mobile/` 交付原生双端骨架 + PWA，三端复用同一套后端 API 与 WebSocket 协议。地图、收银台、运营后台通过 WebView 复用现有 Web 页面，端上不重复造轮子。

- **服务端适配**：`device_tokens` 表 + `/api/mobile/config`（只读启动配置，不泄露密钥）、`/api/mobile/device`（登记/解绑，需登录）；`X-Client-Type: android|ios` 头写入 IM 会话；Nginx `location /api/` 同源反代。
- **契约先行**：`scripts/export_mobile_contract.py` 从 FastAPI app 导出 `mobile/contract/openapi.json`（64 路径）与 `im_frames.json`（WebSocket 帧协议）。双端 Path 常量与服务端逐字对齐，24 项自检含反向注入防漂移。
- **Android**（Kotlin + Compose）：`Api.kt`（Bearer/401 清理）、`TokenStore.kt`（Keystore + EncryptedSharedPreferences）、`WsClient.kt`（一次性票据握手 + 帧 + 指数退避重连）、`DeepLinks.kt`、`WebViewScreen.kt`（JS 桥注入 token）、用户侧核心页 + 运营多视图。
- **iOS**（Swift + SwiftUI）：同构的 `Api.swift` / `TokenStore.swift`（Keychain `WhenUnlockedThisDeviceOnly`）/ `WsClient.swift`（`URLSessionWebSocketTask`）/ `WKWebView` / 深链 / 用户侧页 + 完整运营多视图，`Homestay.xcodeproj` 可直接用 Xcode 打开。
- **PWA**：`manifest.webmanifest` + `sw.js` + `icon.svg`，`index.html` 注册 SW 与「安装到桌面」按钮（仅 HTTPS/localhost）， Dockerfile/Nginx 已纳入。

**交付口径**：当前环境无 Android SDK / Xcode，交源码 + 契约测试 + 静态自检；**编译与真机验收是前置条件**（需在装有 Android Studio / Xcode 的机器上构建并走登录→推荐→订单→支付→客服闭环）。详见 `mobile/README.md`。

## 语义检索（离线哈希向量，可插拔）

`app/semantic.py` 提供轻量语义层：字符 n-gram + `blake2b` 稳定哈希分桶 + L2 归一化（256 维），内存暴力余弦 Top-K（40 条房源微秒级），**零新增依赖**。语义分通过 `SemanticRanker`（实现 `Ranker` 协议）用已有 `blend()` 融入规则分，只在候选内重排——目的地/预算等硬过滤仍先于打分，语义不能把异地房源拉进结果。

三出口复用已有接口：`POST /api/recommend` 加可选 `semantic: true`（默认 off，行为不变）；Agent 与智能客服新增只读 `semantic_search` 工具，可用"安静能看星星的院子"这类自然语言检索。**P1 让默认（无密钥）路径真正用上语义**：无明确目的地 + 描述性偏好词时，客服/Agent 的启发式决策器主动调用 `semantic_search`（有明确目的地仍走精确检索，避免语义拉进异地房源）；回答里的房源带 `[房源id]` 引用，前端用 DOM 节点安全渲染成可点击链接（不拼 innerHTML），id 只来自工具观察结果，编造/伪造 id 一律剥离。哈希向量是**词面相似而非真语义**，故只作融合特征不单独排序；当前 LLM 端点不支持 `/embeddings`，在线 embedding 与 DB 缓存作为 P2 预留。不引入独立向量库、不上 pgvector。

评测集 `tests/semantic_eval.py` 含 20 条自然语言 query → 期望房源，门槛 Top-1 = 100%、recall@5 = 100%；自检覆盖向量确定性/L2、缓存失效（内容哈希）、语义不越硬约束、语义意图分流、引用 id 合法性与伪造剥离、提示词注入防护、前端链接安全渲染与反向注入。方案见 `docs/RAG_DESIGN.md`（P0 总方案）与 `docs/RAG_P1_DESIGN.md`（P1 引用与防注入）。

## MVP 范围之外

真实支付网关对接（当前为自建 Mock 收银台，已抽象 Provider 接口）、在线 embedding / 真向量数据库（当前为离线哈希向量，端点不支持 `/embeddings`，方案见 `docs/RAG_DESIGN.md`）、政策 FAQ 的 RAG 接地、原生端真机验收（源码与契约已就绪，待有 SDK 的环境构建）。

## 项目亮点（作品集）

- **完整的工程闭环**：每个功能模块独立 commit + 配套测试，共 83 个 commit，519 项测试全绿
- **即时通讯闭环**：WebSocket 一次性票据握手 + Origin 白名单 + 心跳重连 + 幂等落库广播 + `after_id` 断线补齐，真人客服工作台与 AI 助手双 tab 并存
- **支付闭环**：Mock 收银台 + 可插拔 Provider，覆盖下单锁库存、15 分钟超时释放、支付幂等、回调验签与金额校验、取消退款与支付/取消并发竞态
- **地图找房**：腾讯地图 GL JS 合规接入 + GCJ-02 近似坐标 + 内联 SVG 价格气泡，按日期显示余量并支持标记直接预订，无 Key 自动降级列表视图
- **可审计的 AI 决策**：Agent loop 逐轮记录思考与工具观察，真实大模型与离线降级两条路径共用同一套循环，异常一律降级不 500
- **可解释推荐**：每条推荐附具体理由，并优先展示反馈相关的降权/加权原因
- **健壮性设计**：用户隔离、反馈幂等、预算校验、冷启动降级，覆盖真实边界场景
- **零外部依赖前端**：原生单页 + 内联 SVG 插画，离线可用，无需构建步骤
- **CI 保障**：GitHub Actions 多版本 Python 自动测试
- **端到端验证**：`docs/e2e-verified.png` 为真实浏览器验收截图
- **自包含作品集页**：`docs/portfolio.html` 汇总项目指标与验收证据，零外部依赖、截图内嵌，可直接离线打开或分享；由 `scripts/build_portfolio.py` 生成并通过反向注入测试验证自检有效

## 提交历史

每个功能模块独立 commit，且配套测试。详见 `git log`。
