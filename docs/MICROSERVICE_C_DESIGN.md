# 方案 C：领域微服务 + 网关（详细设计 · 待评审）

> 状态：**方案阶段，尚未实现**。本文只描述架构边界、取舍与落地路径，不含代码改动、不改测试数、不改 API 契约。
> 前置：用户已输入 `C`，选择进入方案 C。A（AI 领域边界收口）与 B（AI/IM 独立服务 + 双模式 + Redis pub/sub）已实施完成。
> 本文是基于真实代码探查后的 C 落地设计，取代 `MICROSERVICE_DESIGN.md` 第 3 节的粗粒度描述。

---

## 0. 一句话结论

C 在本项目**可做，但必须换一种做法**：不能按"每个业务名词一个服务 + 每个服务一个库"的教科书方式拆，否则第一步就会撞碎下单事务和 426 项测试。
可落地的 C 是：**网关无状态前置 + 交易域内聚（库存/订单/支付同库同事务）+ 用户/房源/AI/IM 各自独立**，用"聚合 app / 独立 app"双形态保住测试与契约。

---

## 1. 实测基线（决定 C 形态的事实，非推测）

| 事实 | 证据 | 对 C 的约束 |
|---|---|---|
| 19 张表共享**一个** `engine` | `app/database.py` `CREATE TABLE` 共 19 处；`_get_engine()` 单缓存 | 分库必须逐表归属，且要处理幂等建表/迁移 |
| `create_booking()` 单事务跨 6 类写 | `database.py:795` `engine.begin()`；扣 `room_inventory`、插 `bookings`、建 `payments`、回写 `payment_no`、插 `booking_nights`、插 `booking_events` | **不可跨服务拆分**，否则破坏"绝不超卖"与"支付单与订单一致" |
| `apply_payment_result()` 单事务跨 4 类写 | `database.py:1347`；改 `payments` 状态、改 `bookings` 状态、双审计 | 支付与订单必须同事务，payment-svc 不能独立持有 payments 库 |
| 防超卖依赖行锁/写锁 | 条件 UPDATE `WHERE booked_rooms + :r <= total_rooms` + PG 行锁 / SQLite `BEGIN IMMEDIATE`；按日期升序加锁 | 拆成跨服务调用后，行锁失效，需引入库存预留（TTL + 补偿），复杂度陡增 |
| 64 paths 契约逐字守护 | `mobile/contract/openapi.json` + `test_mobile_contract.py` | 对外路径、字段、docstring 描述都不能变 |
| 426 项测试，主流是单进程 `TestClient(app)` | `tests/` 34 个文件 | 测试必须能在"聚合 app"上继续跑，否则重写成本大于拆分收益 |
| JWT HS256 共享密钥，各服务可本地验签 | `app/auth.py` | 网关只做转发，鉴权下沉各服务，零往返 |
| 已引入 Redis（B 阶段） | `docker-compose.yml` 六服务 | C 不需要新增基础组件，网关可用 Nginx |

**强一致组（必须同库同事务）**：
`bookings` + `room_inventory` + `booking_nights` + `booking_events` + `payments` + `payment_events`

---

## 2. 服务边界与数据归属

### 2.1 推荐边界：6 个服务（不是 7 个）

| 服务 | 领域 | 归属表 | 是否独立库 |
|---|---|---|---|
| gateway | 路由转发 / 限流 / 健康检查 | 无状态 | — |
| user-svc | 用户/游客/角色/设备 | `users`、`device_tokens`、`feedback` | 可独立 |
| listing-svc | 房源/图片/覆盖层/地图 | `listing_images`、`listing_overrides`、`inventory`（旧） | 可独立 |
| **transaction-svc** | **订单/库存/支付（强一致组）** | `bookings`、`room_inventory`、`booking_nights`、`booking_events`、`payments`、`payment_events` | **保留单库** |
| ai-svc | 推荐/语义/Agent/客服 | `chat_sessions`、`chat_messages`（+未来向量缓存） | 已独立（B 阶段） |
| im-svc | 即时通讯 | `im_conversations`、`im_messages`、`im_tickets` | 已独立（B 阶段） |

**关键取舍**：把 `room_inventory` 归给 **transaction-svc** 而不是 listing-svc。语义上库存属于房源，但一致性上它必须和订单同事务。C 的可落地性就建立在这个"以一致性优先于语义纯粹"的妥协上。
`listing-svc` 不持有库存，日历/可售查询通过内网调用 transaction-svc 获取（见 2.2）。

### 2.2 跨服务数据依赖（原单库 join 的退化点）

| 调用方 | 被调方 | 场景 | 退化方式 |
|---|---|---|---|
| listing-svc | transaction-svc | 房源日历 `/api/listings/{id}/calendar`、availability | 内网 HTTP 查 `room_inventory` 聚合 |
| transaction-svc | listing-svc | 下单前校验房源存在/价格/可住人数；订单详情带房源标题 | 内网 HTTP 查房源元数据；**下单金额在请求时快照入库**，避免二次依赖 |
| user-svc | transaction-svc | 用户删除/禁用的订单残留检查 | 可选：只做逻辑禁用，不物理删除，避免跨服务级联 |
| gateway | 各服务 | 统一入口 | 纯转发，不带业务数据、不改 body |
| ai-svc | transaction-svc / listing-svc | 推荐候选、引用房源详情 | 只读；已有 `semantic_search` 走内存房源，不新增跨库 |

**原则**：跨服务只传 ID 与快照值，不做跨库 join；订单金额、房源标题在下单时冗余入库，读时零跨服务依赖。

---

## 3. 核心难点：`create_booking()` 单事务如何拆

### 3.1 三种策略对比

| 策略 | 做法 | 一致性 | 改动量 | 风险 |
|---|---|---|---|---|
| **C1 交易域内聚（推荐）** | 6 类写全部留在 transaction-svc 单事务；listing-svc 不碰库存表 | 强一致，与现状等价 | 中：搬 6 张表 + 2 个事务函数 | 低 |
| C2 Saga + 补偿 | 拆 order / inventory / payment 三服务三库，编排"预留库存→建订单→建支付单"，失败反向补偿 | 最终一致，需处理悬挂/补偿幂等 | 高：三态库存、补偿链路、并发防超卖重写 | 很高 |
| C3 Outbox + 异步扣库存 | order 单事务写订单 + outbox，异步扣库存 | 下单成功但库存异步，存在超卖窗口 | 中高 | 高（不适合"必须原子扣库存"） |

### 3.2 推荐 C1 的具体落地

1. **不拆事务**：`create_booking()`、`apply_payment_result()`、`expire_unpaid_bookings()` 原样迁入 transaction-svc，仍用 `engine.begin()`；数据库仍是同一个（可从共享库切到 transaction 专属库，连接串换一下即可）。
2. **库存归属调整**：`room_inventory`、`booking_nights` 随事务函数一起迁到 transaction-svc；listing-svc 的日历/可售接口改为内网 HTTP 调用。
3. **房源元数据快照**：`create_booking()` 已在事务内读 listing 取价格与 `max_guests`（`database.py:769,824,788`），拆服务后这一步改为"下单请求带价格快照 + 服务端二次校验"，或 transaction-svc 调用 listing-svc 校验；**金额以服务端为准**，不信任客户端。
4. **幂等与并发保持**：`idempotency_key` 唯一索引、`IntegrityError` 回读、按日期升序加锁全部保留，不因拆分退化。

**为什么不选 C2/C3**：现状单事务的价值正是"绝不超卖 + 支付单与订单一致"。为了"库存独立服务"这个语义纯粹性，去换一套 Saga 补偿链路，是拿已解决的问题去换新的分布式难题。除非出现"库存需要独立扩缩/独立团队维护"的真实信号，否则不值得。

---

## 4. 网关与契约保持

### 4.1 网关形态：Nginx 反向代理（非 FastAPI 网关）

- 理由：对外 64 paths 必须逐字不变。若用 FastAPI 做网关并重新声明路由，openapi 的 `description`（docstring）极易漂移——A 阶段已踩过这个坑（docstring 变短导致契约测试红）。
- Nginx 只按前缀转发：`/api/recommend*` → ai-svc，`/api/im*` → im-svc，`/api/admin/*` 按域转发，其余 → transaction/user/listing。
- 鉴权**不在网关做**：JWT HS256 共享密钥，各服务本地验签，网关只透传 `Authorization` / `Cookie` / body / query。
- 网关无状态，健康检查直连各服务 `/api/health`。

### 4.2 契约不变的技术保证：双形态 app

这是保住 426 项测试与契约的核心设计：

```
app/main.py（保留）= 聚合 app
  include ai_router + im_router + user_router + listing_router + transaction_router
  → 供 tests 的 TestClient 使用，openapi 导出源
  → 对外路径与拆分前逐字一致

services/*/main.py = 独立 app
  各自只 include 本域 router
  → 供容器独立部署
```

- `scripts/export_mobile_contract.py` 继续从聚合 app 导出，`saved == live` 天然成立。
- 测试不用改：单进程 `TestClient(app)` 仍跑聚合 app，只是 router 从 `@app.*` 变成 `@router.*` 再被聚合（A 阶段已验证此模式可行且契约零漂移）。
- 新增一组网关级冒烟测试（compose 起全栈，验证对外路径可达），不改原测试断言。

---

## 5. 数据迁移策略

1. **表归属映射**：按第 2.1 节把 19 张表分到 4 个业务库（user / listing / transaction / im），ai 用现有库。
2. **建表幂等**：各服务启动时只建自己归属的表，`init_db()` 拆成按域版本；`_ensure_columns` 迁移逻辑随表走。
3. **迁移顺序**：先"逻辑分库"（同一 PostgreSQL 不同 schema，或同一库不同表前缀），验证无跨库 join 后，再物理分库。这一步可在 C1 内完成，无需 Saga。
4. **回退路径**：保留聚合 app 与单库配置开关，任一阶段可回退到拆分前形态。

---

## 6. 测试分层（426 项不破坏）

| 层 | 覆盖 | 测试形态 | 数量影响 |
|---|---|---|---|
| 领域单测 | semantic / ranking / item_cf / models / auth | 纯函数，不动 | 不变 |
| 聚合 app 集成 | api / booking / orders / payments / admin / ops | `TestClient(聚合 app)` | 不变（router 换挂载方式） |
| 服务独立单测 | 各 `services/*` | `TestClient(独立 app)` | 新增 |
| 契约守护 | mobile contract / openapi | 聚合 app 导出比对 | 不变 |
| 网关 e2e | compose 全栈 | 真实 HTTP | 新增（可选，CI 可跳过） |

**原则**：先把现有 426 项原样跑通，再加新测试；不重写、不删除既有断言。

---

## 7. 新增组件评估

| 组件 | 是否需要 | 说明 |
|---|---|---|
| Nginx 网关 | 是 | 已有 frontend 容器可承载，或独立 gateway 容器 |
| Redis | 已引入 | B 阶段已用于 IM 广播，C 可复用 |
| 服务发现 / 注册中心 | 否 | compose 固定拓扑，DNS 名即可 |
| 熔断 / 限流 | 否（首期） | 网关层预留，非 C 落地前置 |
| 链路追踪 | 否（首期） | 单体聚合 app 仍是测试主路径，暂不需要 |
| 消息队列 | 否 | C1 不依赖异步消息 |

---

## 8. 分阶段落地与风险

| 阶段 | 内容 | 风险 | 可回退 |
|---|---|---|---|
| C-0 | 把 main.py 剩余路由按域切成 APIRouter（user/listing/transaction），聚合 app 挂载 | 低 | 是 |
| C-1 | transaction-svc 独立进程 + 强一致组 6 表迁入，仍单库单事务 | 中 | 是 |
| C-2 | listing-svc 独立，日历/可售改内网调用；user-svc 独立 | 中 | 是 |
| C-3 | Nginx 网关前置对外，契约零漂移验证 | 中 | 是 |
| C-4 | 逻辑分库（schema 隔离）→ 物理分库 | 高 | 部分 |

**总体风险评级：中高**（高于 A/B，低于 D）。最大风险不是技术不可行，而是**运维复杂度与业务叙事的性价比**——对 40 条房源、单库、作品集导向的项目，C 的收益（独立扩缩/故障隔离）暂时用不上，代价（多进程调试、跨服务调用、分库迁移）却是实打实的。

---

## 9. 待确认的关键取舍（决定 C 是否落地、怎么落地）

1. **事务策略**：是否同意 C1（交易域内聚、库存归 transaction-svc、不分库/不分事务），放弃 C2 Saga？这是 C 能否安全落地的分水岭。
2. **落地深度**：做到哪一步为止？C-0/C-1（服务边界 + 交易域独立，风险可控）还是一直做到 C-4（物理分库，高风险）？
3. **网关形态**：Nginx 前置（推荐，契约最稳）还是 FastAPI 网关（需额外守护 openapi 逐字一致）？
4. **服务数量**：是否接受"6 服务但交易域内聚"的务实边界，还是坚持"库存独立服务"的教科书划分（需引入 Saga）？
5. **功能拓展**：C 之后要拓展的具体功能是什么？若只是 AI 能力增强，B 已覆盖大半，C 的边际收益有限。

---

## 10. 我的建议

若你确认推进 C，建议范围锁定在 **C-0 → C-3 + C1 事务策略 + Nginx 网关**：拿到真正的服务边界、独立部署与故障隔离，同时不牺牲下单一致性、不重写 426 项测试、不破坏 64 paths 契约。
C-4 物理分库作为可选终态，等出现"库存独立扩缩/数据量上千/多团队并行"的真实信号再启动。
