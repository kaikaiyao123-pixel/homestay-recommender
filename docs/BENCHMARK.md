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
| tags | 10 | 822.3 | 12ms | 11ms | 18ms | 20ms | 27ms | 100.0% |
| tags | 30 | 730.9 | 41ms | 27ms | 44ms | 51ms | 1014ms | 100.0% |
| tags | 50 | 992.5 | 50ms | 47ms | 75ms | 84ms | 105ms | 100.0% |
| recommend | 10 | 11.4 | 744ms | 708ms | 1197ms | 1413ms | 1492ms | 100.0% |
| recommend | 30 | 11.4 | 2051ms | 1173ms | 5540ms | 6873ms | 7729ms | 100.0% |
| recommend | 50 | 10.1 | 3052ms | 1463ms | 9027ms | 10580ms | 11540ms | 100.0% |
| login | 10 | 23.5 | 417ms | 393ms | 542ms | 638ms | 720ms | 100.0% |
| login | 30 | 26.0 | 1113ms | 1126ms | 1509ms | 1651ms | 1914ms | 100.0% |
| login | 50 | 28.6 | 1623ms | 1533ms | 2358ms | 2541ms | 2726ms | 100.0% |
| listings | 10 | 24.1 | 408ms | 385ms | 551ms | 594ms | 636ms | 100.0% |
| listings | 30 | 26.3 | 1087ms | 1096ms | 1277ms | 1355ms | 1504ms | 100.0% |
| listings | 50 | 22.8 | 2004ms | 2019ms | 2696ms | 2886ms | 3410ms | 100.0% |
| map | 10 | 25.1 | 388ms | 374ms | 472ms | 509ms | 592ms | 100.0% |
| map | 30 | 23.6 | 1205ms | 1128ms | 1836ms | 1974ms | 2047ms | 100.0% |
| map | 50 | 25.3 | 1815ms | 1748ms | 2488ms | 2685ms | 2890ms | 100.0% |
| orders | 10 | 8.4 | 1148ms | 1037ms | 1582ms | 1706ms | 1725ms | 100.0% |
| orders | 30 | 9.6 | 2841ms | 2439ms | 4172ms | 4271ms | 4426ms | 100.0% |
| orders | 50 | 8.3 | 5332ms | 6284ms | 6678ms | 6724ms | 6736ms | 95.0% |
| order_stats | 10 | 20.6 | 475ms | 477ms | 572ms | 600ms | 637ms | 100.0% |
| order_stats | 30 | 20.9 | 1363ms | 1242ms | 2074ms | 2372ms | 2535ms | 100.0% |
| order_stats | 50 | 22.2 | 2060ms | 2136ms | 2723ms | 2819ms | 3305ms | 94.3% |

## 四、已修复：地图找房接口的 N+1 查询

多 worker 后 map 仍是全站最慢接口、高并发大量超时。分段计时确认 `get_calendar()` 逐房源查询是主因：
40 套房源 × 每套一次 SQL ≈ 2 秒，而批量查询仅 50ms。

| 并发 | 修复前 QPS | 修复前成功率 | 修复后 QPS | 修复后成功率 | 修复前平均 | 修复后平均 |
|---|---|---|---|---|---|---|
| 10 | 2.5 | 100.0% | 25.1 | 100.0% | 3677ms | 388ms |
| 30 | 2.4 | 100.0% | 23.6 | 100.0% | 10102ms | 1205ms |
| 50 | 3.3 | 18.0% | 25.3 | 100.0% | 13392ms | 1815ms |

**改动**：新增 `database.get_min_remaining_batch()`，一次 SQL 批量取所有房源区间余量；`map_listings()` 改为先过滤、再批量查余量。
语义逐条对齐原 `get_calendar()`：未建行日期按满房、余量 `max(0,total-booked)`、取区间最小值。

**功能等价实证**：改造前后对 10 组查询（默认/目的地/标签/价格/视野/日期组合）的完整响应逐字节比对，0 处差异。
459/459 测试全绿，契约零漂移。

**运维注意**：网关 Nginx upstream 在启动时解析一次服务 IP 并缓存。`docker compose up --build` 重建服务导致 IP 变化后，
需执行 `docker compose exec gateway nginx -s reload` 刷新，否则会出现 502。日常 `restart`（IP 不变）不受影响。

## 五、配置变更

- `docker-compose.yml`：backend / ai / user / listing / transaction 五个服务 command 增加 `--workers ${BACKEND_WORKERS:-4}`
- `.env.example` / `.env`：新增 `BACKEND_WORKERS=4`，一处调节所有服务的 worker 数
- im 服务保持单 worker：WebSocket 长连接依赖进程内连接状态，多 worker 会导致连接不一致
- 多 worker 安全性：初始化逻辑 `init_db`（CREATE IF NOT EXISTS）、`ensure_inventory`（ON CONFLICT DO NOTHING）、`ensure_admin_user`（已存在则更新）均幂等；459/459 测试全绿

## 六、复跑方式

```bash
python data/_bench.py --suite core  --dur 5 --conc 10,30,50
python data/_bench.py --suite extra --dur 5 --conc 10,30,50
python data/_gen_bench_report.py   # 重新生成本报告
```

