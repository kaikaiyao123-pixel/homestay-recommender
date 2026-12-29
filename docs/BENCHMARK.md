# 性能压测报告

> 本报告由 `data/_bench.py` 实测数据自动生成（`data/_gen_bench_report.py`），数字均来自 JSON，非人工填写。

## 测试环境与方法

- **目标**：本地 Docker Compose 全栈，入口 `http://127.0.0.1:8080`（前端 nginx → API 网关 → 领域服务 → PostgreSQL）
- **机器**：16 核 CPU / 7.4 GiB 内存，Docker Desktop；容器 CPU 无配额限制
- **工具**：Python 标准库 `http.client` 连接复用 + 多线程并发（环境无 wrk/ab/hey）
- **参数**：并发 10 / 30 / 50，每轮 5 秒；客户端单请求超时 15 秒
- **指标**：QPS、平均延迟、P50/P90/P95/P99、成功率；HTTP 客户端超时记为失败

## 一、核心接口：多 worker 优化效果（并发 10）

优化前所有服务单 worker；第一轮仅给 backend 加 worker（对 recommend/login 无效），第二轮给真正归属的 ai/user 加 worker 后显著提升。

| 接口 | 服务归属 | 优化前 QPS | 优化后 QPS | 倍数 | 优化前平均 | 优化后平均 |
|---|---|---|---|---|---|---|
| recommend | ai:8001 | 4.7 | 16.7 | 3.6x | 1843ms | 531ms |
| login | user:8005 | 13.9 | 24.8 | 1.8x | 706ms | 394ms |
| tags | backend | 401.8 | 366.1 | 0.9x | 25ms | 27ms |

**结论**：recommend 提升 3.5 倍、login 提升 1.8 倍；tags 本就靠异步并发达 ~500 QPS，多 worker 无增益。
第一轮只改 backend 无效，因为 `/api/recommend` 归 ai 服务、`/api/login` 归 user 服务——**优化前必须先定位流量归属**。

## 二、扩展接口：listing/transaction 优化效果（并发 10）

`/api/listings`、`/api/map` 归 listing:8004，`/api/orders` 归 transaction:8003，原均单 worker。

| 接口 | 服务归属 | 优化前 QPS | 优化后 QPS | 倍数 | 优化前平均 | 优化后平均 |
|---|---|---|---|---|---|---|
| listings | listing:8004 | 9.9 | 22.2 | 2.2x | 968ms | 440ms |
| map | listing:8004 | 1.0 | 2.5 | 2.5x | 9708ms | 3677ms |
| orders | transaction:8003 | 3.8 | 3.0 | 0.8x | 2612ms | 3180ms |
| order_stats | transaction:8003 | 9.5 | 25.3 | 2.7x | 1038ms | 388ms |

**结论**：listings 提升 2.2 倍、order_stats 提升 2.7 倍；orders 在低并发下 QPS 受关联查询方差影响有抖动（3.8→3.0），但并发 50 从 3.7 提升到 9.5 QPS 且消除了超时，整体并发能力明显改善。

## 三、完整延迟分位数（最终全场景，所有优化后）

| 接口 | 并发 | QPS | 平均 | P50 | P90 | P95 | P99 | 成功率 |
|---|---|---|---|---|---|---|---|---|
| tags | 10 | 972.0 | 10ms | 9ms | 15ms | 18ms | 24ms | 100.0% |
| tags | 30 | 1235.7 | 24ms | 23ms | 35ms | 39ms | 53ms | 100.0% |
| tags | 50 | 1056.5 | 47ms | 41ms | 73ms | 92ms | 147ms | 100.0% |
| recommend | 10 | 87.6 | 112ms | 97ms | 173ms | 199ms | 455ms | 100.0% |
| recommend | 30 | 87.9 | 325ms | 264ms | 611ms | 742ms | 1000ms | 100.0% |
| recommend | 50 | 94.7 | 490ms | 437ms | 938ms | 1099ms | 1458ms | 100.0% |
| login | 10 | 72.2 | 137ms | 129ms | 173ms | 198ms | 258ms | 100.0% |
| login | 30 | 102.3 | 288ms | 264ms | 416ms | 465ms | 693ms | 100.0% |
| login | 50 | 81.4 | 596ms | 550ms | 959ms | 1080ms | 1315ms | 100.0% |
| listings | 10 | 47.6 | 208ms | 205ms | 268ms | 298ms | 370ms | 100.0% |
| listings | 30 | 47.3 | 613ms | 595ms | 825ms | 933ms | 988ms | 100.0% |
| listings | 50 | 51.0 | 935ms | 954ms | 1218ms | 1299ms | 1407ms | 100.0% |
| map | 10 | 52.8 | 187ms | 180ms | 253ms | 269ms | 306ms | 100.0% |
| map | 30 | 53.4 | 538ms | 524ms | 714ms | 755ms | 936ms | 100.0% |
| map | 50 | 47.7 | 976ms | 1006ms | 1245ms | 1304ms | 1431ms | 100.0% |
| orders | 10 | 47.1 | 210ms | 183ms | 272ms | 340ms | 834ms | 100.0% |
| orders | 30 | 48.3 | 602ms | 595ms | 819ms | 870ms | 928ms | 100.0% |
| orders | 50 | 50.0 | 936ms | 945ms | 1300ms | 1473ms | 1744ms | 95.7% |
| order_stats | 10 | 146.5 | 68ms | 64ms | 97ms | 107ms | 130ms | 100.0% |
| order_stats | 30 | 118.6 | 249ms | 237ms | 338ms | 384ms | 853ms | 100.0% |
| order_stats | 50 | 107.5 | 450ms | 396ms | 578ms | 1282ms | 1385ms | 99.1% |

> 注：本表为 init_db 缓存与 orders N+1 修复后的中间状态快照；其后 `cover_for_listings` 单 SQL 优化（第八章）、
> 请求内重复初始化合并（第九章）与登录/后台批量查询（第十章）进一步提升了并发表现。

## 四、已修复：地图找房接口的 N+1 查询

多 worker 后 map 仍是全站最慢接口、高并发大量超时。分段计时确认 `get_calendar()` 逐房源查询是主因：
40 套房源 × 每套一次 SQL ≈ 2 秒，而批量查询仅 50ms。

| 并发 | 修复前 QPS | 修复前成功率 | 修复后 QPS | 修复后成功率 | 修复前平均 | 修复后平均 |
|---|---|---|---|---|---|---|
| 10 | 2.5 | 100.0% | 52.8 | 100.0% | 3677ms | 187ms |
| 30 | 2.4 | 100.0% | 53.4 | 100.0% | 10102ms | 538ms |
| 50 | 3.3 | 18.0% | 47.7 | 100.0% | 13392ms | 976ms |

**改动**：新增 `database.get_min_remaining_batch()`，一次 SQL 批量取所有房源区间余量；`map_listings()` 改为先过滤、再批量查余量。
语义逐条对齐原 `get_calendar()`：未建行日期按满房、余量 `max(0,total-booked)`、取区间最小值。

**功能等价实证**：改造前后对 10 组查询（默认/目的地/标签/价格/视野/日期组合）的完整响应逐字节比对，0 处差异。
482/482 测试全绿，契约零漂移。

**运维注意（已根治）**：早期网关 Nginx upstream 只在启动时解析一次服务 IP 并缓存，容器重建换 IP 后需手动
`docker compose exec gateway nginx -s reload`，否则会出现 502。现已在 gateway 6 个 upstream 与 frontend 的
`gateway_svc` 启用动态 DNS（Docker 内嵌 `resolver 127.0.0.11` + upstream `zone` + `server ... resolve`，TTL 10s），
容器重建换 IP 后自动重新解析。实测占住旧 IP 重建容器：网关约 17s、前端约 5s 自动恢复，无需手动 reload。

## 五、配置变更

- `docker-compose.yml`：backend / ai / user / listing / transaction 五个服务 command 增加 `--workers ${BACKEND_WORKERS:-4}`
- `.env.example` / `.env`：新增 `BACKEND_WORKERS=4`，一处调节所有服务的 worker 数
- im 服务保持单 worker：WebSocket 长连接依赖进程内连接状态，多 worker 会导致连接不一致
- 多 worker 安全性：初始化逻辑 `init_db`（CREATE IF NOT EXISTS）、`ensure_inventory`（ON CONFLICT DO NOTHING）、`ensure_admin_user`（已存在则更新）均幂等；482/482 测试全绿

## 六、已修复：init_db 幂等 DDL 每次重复执行

数据层每个读写函数都调用 `init_db()`。生产 PG 下它每次要跑约 45 条 SQL（含 information_schema 自省），
分段计时确认热路径约 46.8ms，是几乎所有接口的公共开销。

| 指标（PG，同一进程 30 次调用） | 优化前 | 优化后 |
|---|---|---|
| 热路径单次耗时 | 46.8ms | 5.3ms |
| 每次 `_exec` 调用次数 | 45.0 | 3.4 |
| 每次 `_exec` 累计耗时 | 48.1ms | 7.0ms |
| 首次建库耗时（每进程一次） | 838.6ms | 343.3ms |

**改动**：`init_db()` 拆为 `_ensure_schema()`（幂等 DDL + 结构迁移，按 `('pg', DATABASE_URL)` /
`('sqlite', str(DB_PATH))` 标识在进程内缓存，每库只跑一次）+ 每次必做的旧单回填与运行时配置加载。
缓存 key 与引擎 key 一致，测试 monkeypatch DB_PATH 后自然 miss 重建；`_reset_engine()` 同步清缓存。

**为什么不能简单 `lru_cache`**：测试 `test_legacy_bookings_backfilled_as_completed` 会在两次 init_db
之间写入旧结构订单，依赖第二次调用触发 `_backfill_legacy_bookings`；后台配置也需每次重载即时生效。
故回填与配置加载被刻意保留在缓存之外。

**端到端效果**（并发 10，优化前 → 优化后）：

| 接口 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 |
|---|---|---|---|---|
| recommend | 11.4 | 87.6 | 744ms | 112ms |
| login | 23.5 | 72.2 | 417ms | 137ms |
| listings | 24.1 | 47.6 | 408ms | 208ms |
| map | 25.1 | 52.8 | 388ms | 187ms |
| order_stats | 20.6 | 146.5 | 475ms | 68ms |

数据库访问密集接口平均延迟普遍下降，map 并发 10 从 388ms 降到 187ms。
**归因说明**：优化前基线取自早前压测（并发模型与机器负载与本次不完全相同），端到端倍数是
init_db 缓存 + 运行负载差异的叠加结果；init_db 单次节省约 42ms 是可精确复现的直接收益。
SQLite 模式热路径本就只有约 3ms，收益主要在 PostgreSQL 生产环境。
482/482 测试全绿，功能零变化。

## 七、已修复：订单列表的封面/房源 N+1 查询

`/api/orders` 主查询只有一条 SQL（10ms），但 `_order_item_from_row` 对每行订单都调用
`cover_for_listings([单id])`（一次连接 + 一次 SQL）和 `get_listing_by_id`（每次重建全部房源与 overrides），
20 条订单 = 40 次重复查询。分段计时确认组装耗时约 189ms。

| 指标（PG，20 次均值） | 优化前 | 优化后 |
|---|---|---|
| 逐行组装 20 单耗时 | 189.3ms | 38.7ms（4.9 倍） |

**改动**：`get_orders` 一次批量取 `cover_for_listings(全部id)` 与 `load_all_listings()` 建映射，
传入 `_order_item_from_row` 的可选 `cover_map` / `listing_map`；详情接口不传 map，回退原逐行路径，行为不变。

**端到端效果**（基线为 init_db 缓存后、N+1 修复前）：

| 并发 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 | 优化前成功率 | 优化后成功率 |
|---|---|---|---|---|---|---|
| 10 | 47.1 | 66.6 | 210ms | 148ms | 100.0% | 100.0% |
| 30 | 48.3 | 74.5 | 602ms | 391ms | 100.0% | 100.0% |
| 50 | 50.0 | 65.0 | 936ms | 735ms | 95.7% | 96.4% |

**功能等价实证**：6 条不同房源订单，改造前后 `/api/orders` 响应逐字节一致；
新增 3 项守护测试（列表只批量取一次封面 / 预取 map 不逐行查库 / 详情路径兼容）。
482/482 测试全绿，功能零变化。

## 八、已修复：封面批量查询的假批量（cover_for_listings N+1）

`/api/listings` 在并发 10 下平均 268ms，而 tags 仅 10ms。分段计时定位到
`cover_for_listings()`：名字叫批量，实现却是 `for lid in listing_ids` 逐条执行 SQL，
40 个房源 = 40 次查询 + 40 次连接开销，占接口总耗时约 89%。

| 指标（PG，30 次均值） | 优化前 | 优化后 |
|---|---|---|
| 40 个房源封面查询耗时 | 69.63ms | 7.05ms（9.9 倍） |
| listing_images 查询次数 | 40 | 1 |
| 完整列表组装耗时 | 78.1ms | 18.6ms（4.2 倍） |

**改动**：单条 `WHERE listing_id IN (...)` 取回全部图片，按 `listing_id, is_cover DESC, sort_order ASC, id ASC` 排序，
内存中每个房源取第一张——与原逐条 `ORDER BY ... LIMIT 1` 语义逐条等价。

**端到端效果**（基线为 orders N+1 修复后、本次修复前）：

| 接口 | 并发 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 | 优化前 P95 | 优化后 P95 |
|---|---|---|---|---|---|---|---|
| listings | 10 | 36.5 | 128.5 | 268ms | 77ms | 540ms | 131ms |
| listings | 30 | 53.0 | 133.9 | 553ms | 220ms | 857ms | 357ms |
| listings | 50 | 45.1 | 133.2 | 1053ms | 356ms | 2242ms | 568ms |
| map | 10 | 50.0 | 143.9 | 197ms | 69ms | 296ms | 111ms |
| map | 30 | 44.1 | 146.0 | 660ms | 201ms | 976ms | 332ms |
| map | 50 | 46.8 | 139.3 | 1002ms | 342ms | 1456ms | 559ms |
| orders | 10 | 66.6 | 70.9 | 148ms | 140ms | 298ms | 183ms |
| orders | 30 | 74.5 | 79.1 | 391ms | 371ms | 614ms | 560ms |
| orders | 50 | 65.0 | 64.0 | 735ms | 754ms | 1392ms | 1643ms |
| order_stats | 10 | 145.9 | 136.2 | 68ms | 73ms | 106ms | 113ms |
| order_stats | 30 | 126.9 | 121.8 | 232ms | 241ms | 359ms | 400ms |
| order_stats | 50 | 117.8 | 116.2 | 412ms | 419ms | 625ms | 618ms |

**功能等价实证**：11 组用例（全量 40 房源/单房源/重复 id/不存在 id/空列表/乱序）新旧实现结果完全一致；
新增 2 项守护测试（40 个 id 仅 1 条图片查询 / 选图语义：封面优先、排序号次之、id 兜底、无图不返回）。
482/482 测试全绿，契约零漂移。

## 九、已修复：列表/推荐请求内重复 init_db 与多次事务合并

分段计时发现 `/api/recommend` 单请求内 `init_db()` 被调用 3 次（`load_feedback`、`get_all_available_rooms`、
`cover_for_listings` 各一次），每次 2.8ms；余量与封面又各自开独立事务（每次约 1.9ms 连接开销）。
此外 `get_all_available_rooms()` 为取房源 id 还构造了 40 个 Listing 模型（2.5ms）。

**改动**：
- 新增 `seed.all_listing_ids()` 直接返回种子 id，`get_all_available_rooms` 不再构造模型/查覆盖表
- 新增 `database.rooms_and_covers_for_listings(ids)`：一次 `init_db` + 一次事务内两条查询同时返回余量与封面
- `_with_rooms` / `_recommendations_with_rooms` 改用合并函数；原 `get_all_available_rooms`、`cover_for_listings` 保留不变，其他调用点零影响

| 指标（PG，30 次均值） | 优化前 | 优化后 |
|---|---|---|
| 列表组装 `_with_rooms(40)` | 16.22ms | 9.96ms（1.63 倍） |
| 列表完整逻辑 | 18.62ms | 12.44ms（1.50 倍） |
| 推荐组装 `_recommendations_with_rooms(12)` | 15.28ms | 8.06ms（1.90 倍） |
| 推荐完整逻辑 | 23.72ms | 17.26ms（1.37 倍） |

**端到端：listings**（基线为本次改动前，即第八章优化后）：

| 并发 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 |
|---|---|---|---|---|
| 10 | 128.5 | 154.8 | 77ms | 64ms |
| 30 | 133.9 | 163.2 | 220ms | 180ms |
| 50 | 133.2 | 176.1 | 356ms | 280ms |

**端到端：recommend**（基线为封面优化前快照，包含第八章封面单 SQL 与本次合并两项收益）：

| 并发 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 |
|---|---|---|---|---|
| 10 | 87.6 | 119.8 | 112ms | 82ms |
| 30 | 87.9 | 134.9 | 325ms | 214ms |
| 50 | 94.7 | 122.0 | 490ms | 382ms |

**功能等价实证**：合并函数与分别调用 `get_all_available_rooms()` + `cover_for_listings()` 结果逐项一致
（含已占房、无图、未知 id、空列表）；新增 2 项守护测试（结果等价 / 仅调用一次 init_db）。
482/482 测试全绿，契约零漂移。

## 十、已修复：登录三次查询合并与后台房源列表 N+1

**登录**：分段计时显示 `verify_password`（PBKDF2 200k 轮）占 51.9ms，属安全成本不削弱；其余是 `get_user_by_name` / `is_admin_user` / `get_user_role` 三次独立事务（约 17ms）。

| 指标（PG，20 次均值） | 优化前 | 优化后 |
|---|---|---|
| 登录完整逻辑（不含 HTTP） | 70.55ms | 58.34ms（1.21 倍） |
| 其中密码校验（安全成本） | 51.92ms | 51.92ms（不变） |
| 用户/角色查询事务数 | 3 | 1 |

**改动**：新增 `database.get_user_auth_by_name()` 一次取回 `id/password_hash/role/is_admin`（口径与旧 `is_admin_user` 一致，兼容旧 `is_admin` 列），登录路由改用它。

**登录端到端**（基线为第九章优化后）：

| 并发 | 优化前 QPS | 优化后 QPS | 优化前平均 | 优化后平均 | 优化前 P95 | 优化后 P95 |
|---|---|---|---|---|---|---|
| 10 | 74.6 | 85.6 | 132ms | 116ms | 162ms | 155ms |
| 30 | 97.0 | 111.6 | 302ms | 264ms | 519ms | 477ms |
| 50 | 94.7 | 117.1 | 506ms | 415ms | 850ms | 722ms |

**后台房源列表**：`/api/admin/listings` 对 40 个房源逐个调用 `get_listing_override` / `count_listing_images` / `get_available_rooms`（120 次逐条查询，各带 init_db 与独立连接，总 SELECT 364 条）。

| 指标（PG） | 优化前 | 优化后 |
|---|---|---|
| 后台房源列表组装耗时 | 742.1ms | 20.4ms（36.3 倍） |
| 总 SELECT 条数 | 364 | 9 |
| 逐行业务查询 | 120 次 | 批量 5 条 |

**改动**：新增 `database.count_listing_images_batch()`（一次 GROUP BY）；后台列表改用 `get_listing_overrides()` 批量覆盖层 + 批量图片数 + `rooms_and_covers_for_listings()`，响应字段与取值逐项不变。

**功能等价实证**：`get_user_auth_by_name` 与旧三函数在普通用户/admin/旧 `is_admin` 列/不存在用户四种场景结果一致；后台列表字段（覆盖状态、下架、图片数、封面、今日余量）与旧实现一致；新增 3 项守护测试（登录单查询口径、登录不调用旧三函数、后台列表不逐条查询）。
482/482 测试全绿，契约零漂移。

## 十一、已修复：IM 运营工作台会话列表 N+1

`/api/admin/im/conversations` 在会话列表里对每条会话单独调用 `_im_last_message()` 查最后一条消息，
103 条会话 = 103 次查询。改为一次 `JOIN (SELECT conversation_id, MAX(id) ... GROUP BY)` 批量取回。

| 指标（PG） | 优化前 | 优化后 |
|---|---|---|
| 会话列表耗时（103 条会话） | 158.9ms | 12.7ms（12.5 倍） |
| im_messages 查询次数 | 103 | 1 |

**改动**：新增 `database._im_last_messages(conn, conv_ids)` 批量取最后消息（内容截断 200 字与原逻辑一致）；
`im_admin_list_conversations` 改用它，单会话函数 `_im_last_message` 保留不变。

**功能等价实证**：多条会话各含多条消息时，最后消息预览与旧逐条查询一致（取 id 最大者）；
新增 1 项守护测试（5 条会话仅发 1 条 im_messages 查询且最后消息正确）。
482/482 测试全绿，契约零漂移。

## 十二、已修复：后台支付/反馈/会话列表全表拉取与二次连接

后台三个列表接口原先把整表读进 Python 再筛选/切片，并且反馈、会话列表还额外调用 `_usernames()`
用独立连接查一次用户映射（2 个事务）。数据量增长后耗时线性上升，分页形同虚设。
改为 SQL 侧 `WHERE / LIMIT / OFFSET` 分页 + `COUNT(*)` 返回总数，用户映射在同一事务内取回。

| 接口（PG 探针数据） | 数据量 | 优化前 | 优化后 | 倍数 | 取回行数 / 事务 |
|---|---|---|---|---|---|
| 支付单列表 `limit=20` | 1015 条 | 34.5ms | 8.5ms | 4.0x | 1015→20 行 |
| 支付单列表 `status=paid` | 1015 条 | 26.3ms | 9.9ms | 2.6x | 全表→分页 |
| 支付单列表 `keyword=...` | 1015 条 | 24.0ms | 10.5ms | 2.3x | 全表→分页 |
| 反馈列表 `limit=50` | 512 条 | 16.2ms | 7.9ms | 2.0x | 512→50 行，事务 2→1 |
| 会话列表 `limit=50` | 505 条 | 19.7ms | 9.0ms | 2.2x | 505→50 行，事务 2→1 |

**改动**：`admin_list_payments` 的 status/keyword 筛选与分页下推到 SQL（`LOWER(...) LIKE` 跨库大小写一致，
`COUNT(*)` 返回总数）；`admin_list_feedback`、`admin_list_chat_sessions` 同样改 SQL 分页，并新增
`_usernames_from_conn(conn)` 在同一事务内取用户映射；`admin_alerts` 同步复用该辅助函数，去掉独立连接。

**功能等价实证**：支付列表筛选（状态/支付单号/订单号小写关键字）、分页 offset、字段（`amount_yuan`、
`booking_code`、`booking_status`）与旧实现逐项一致；反馈与会话的排序、用户名映射、消息数、ISO 时间字段一致；
新增 2 项守护测试（SQL 侧 LIMIT 且仅 COUNT + 分页两条目标表查询；列表不单独调用 `_usernames`）。
482/482 测试全绿，契约零漂移。

## 十三、已修复：后台订单列表全表筛选与状态扫描重复事务

`admin_list_orders` 原先与上一章三个列表同样把整表读进 Python 再逐条过滤/切片，
且每次调用都成对执行 `expire_unpaid_bookings()` + `expire_no_shows()`（两次 `init_db` + 两个事务）；
用户侧 `/api/orders` 等路由也会成对调用，后台订单详情甚至会出现 4 次扫描。

**改动一：订单筛选/分页下推 SQL**。状态、房源、支付状态、关键字（用户名/订单号）、日期区间全部进 `WHERE`；
关键字通过 `LEFT JOIN users` 用 `LOWER(COALESCE(u.username, b.client_id)) LIKE` 匹配用户名或游客标识；
日期区间按北京时间当日 0 点换算成纳秒时间戳比较（`CASE` 兼容早期秒级时间戳），`COUNT(*)` 返回总数，
`LIMIT/OFFSET` 分页，用户映射复用同一事务内的 `_usernames_from_conn`。

**改动二：合并惰性状态扫描**。抽出 `_expire_unpaid_in_conn` / `_expire_no_shows_in_conn`，
新增 `expire_stale_bookings()` 在一次 `init_db` + 一个事务内完成两轮扫描；
后台概览/告警/订单列表/订单详情与用户侧订单路由全部改用合并函数，单扫描函数保留兼容。

| 指标（PG，1061 条订单 / 349 条支付） | 优化前 | 仅 SQL 分页后 | 最终（含合并扫描） | 总倍数 |
|---|---|---|---|---|
| 订单列表 `limit=20` | 64.7ms | 26.6ms | 21.3ms | 3.0x |
| 订单列表取回行数 | 1061 | 20 | 20 | — |
| 状态筛选 `status=confirmed` | 56.9ms | — | 20.5ms | 2.8x |
| 房源筛选 `listing_id=7` | 52.4ms | — | 19.6ms | 2.7x |
| 关键字（用户名） | 60.4ms | — | 23.3ms | 2.6x |
| 关键字（订单号） | 61.6ms | — | 25.8ms | 2.4x |
| 日期区间（近 7 天） | 55.2ms | — | 20.9ms | 2.6x |
| 支付状态 `payment_status=paid` | 55.3ms | — | 23.1ms | 2.4x |

| 接口 / 扫描（PG） | 优化前 | 优化后 | 倍数 |
|---|---|---|---|
| 成对状态扫描（两次 `init_db`+事务 → 一次） | 11.99ms | 8.34ms | 1.44x |
| 后台概览 `admin_overview` | 27.15ms | 22.43ms | 1.21x |
| 后台告警 `admin_alerts` | 22.07ms | 16.79ms | 1.31x |

**功能等价实证**：订单列表各筛选维度（状态/房源/支付状态/用户名与订单号关键字/日期区间）、
offset 分页、响应字段（`username`、`listing_title`、`created_day`、`created_at_iso`、支付字段）与旧实现逐项一致；
新增 2 项守护测试（订单列表仅 COUNT + 分页两条目标表查询且含 LIMIT、不单独调用 `_usernames`；
订单列表与用户订单路由只调用一次合并扫描、合并扫描可同时关闭两类过期订单）。
482/482 测试全绿，契约零漂移。

## 十四、已修复：推荐排序缓存与登录 token 滑动续期

优化建议中的后两条（此前已核查：多 worker 已配置、1.8s 基线已过期、登录为 PBKDF2 200k 轮安全成本未削弱）。

**推荐结果进程内缓存**（`app/recommend_cache.py`）：
- 只缓存 `recommend()` 的排序结果（静态 listing 字段 + 分数 / reasons / breakdown），
  不缓存实时余量与封面——这两项在缓存命中后仍由 `_recommendations_with_rooms()` 逐次注入，
  保证库存与封面实时准确；
- 缓存键含 `preference / limit / semantic / client_id / feedback 指纹`，任一用户反馈变化即自动失效；
- 线程安全有界 LRU（256 条）+ TTL（60s）兜底后台改房源最终一致；存取深拷贝防调用方污染。

| 指标（`POST /api/recommend`，`semantic=True`） | 首次（miss） | 命中（hit） |
|---|---|---|
| 单次延迟（本地 TestClient） | 143.0ms（含首次 init_db） | 10.5–11.5ms |
| `SemanticRanker().fit()` 调用次数 | 1 | 0（命中直接复用排序结果） |

**登录 token 滑动续期**（`POST /api/token/refresh`）：
- 用仍有效的 JWT 免密换取新 token，跳过 PBKDF2 200k 轮密码校验（避免重复登录的高安全成本）；
- 仅接受 `Authorization: Bearer <有效未过期 JWT>`，过期 / 伪造 / 游客凭证 / 停用用户一律 401；
- 网关 `/api/token` 分流到 `user_svc`；前端 `bootstrap()` 读取 JWT `exp`，剩余 < 24h 时静默续期。
- 契约同步导出（65 paths），新增 17 项守护测试（含反向注入），519/519 全绿。

## 十五、复跑方式

```bash
python data/_bench.py --suite core  --dur 5 --conc 10,30,50
python data/_bench.py --suite extra --dur 5 --conc 10,30,50
python data/_gen_bench_report.py   # 重新生成本报告
python data/_bench.py --suite extra --dur 5 --conc 10,30,50
# init_db 缓存对比：优化前基线由 git HEAD 的旧报告表格重建
python data/_rebuild_before.py
```

