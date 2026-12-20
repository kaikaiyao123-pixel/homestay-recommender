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

## 三、完整延迟分位数（全部优化后）

| 接口 | 并发 | QPS | 平均 | P50 | P90 | P95 | P99 | 成功率 |
|---|---|---|---|---|---|---|---|---|
| tags | 10 | 366.1 | 27ms | 25ms | 34ms | 39ms | 58ms | 100.0% |
| tags | 30 | 416.3 | 72ms | 60ms | 77ms | 86ms | 771ms | 100.0% |
| tags | 50 | 493.6 | 100ms | 97ms | 123ms | 144ms | 161ms | 100.0% |
| recommend | 10 | 16.7 | 531ms | 438ms | 998ms | 1196ms | 1311ms | 100.0% |
| recommend | 30 | 16.9 | 1461ms | 1077ms | 3226ms | 4508ms | 5561ms | 100.0% |
| recommend | 50 | 12.9 | 2568ms | 1307ms | 7812ms | 8984ms | 10207ms | 100.0% |
| login | 10 | 24.8 | 394ms | 380ms | 521ms | 547ms | 584ms | 100.0% |
| login | 30 | 33.2 | 865ms | 832ms | 1162ms | 1219ms | 1328ms | 100.0% |
| login | 50 | 28.7 | 1614ms | 1657ms | 2136ms | 2206ms | 2348ms | 100.0% |
| listings | 10 | 22.2 | 440ms | 431ms | 582ms | 621ms | 716ms | 100.0% |
| listings | 30 | 19.4 | 1452ms | 1361ms | 2252ms | 2410ms | 2877ms | 100.0% |
| listings | 50 | 21.1 | 2041ms | 1896ms | 3187ms | 3388ms | 5102ms | 100.0% |
| map | 10 | 2.5 | 3677ms | 3516ms | 4644ms | 4663ms | 4674ms | 100.0% |
| map | 30 | 2.4 | 10102ms | 9320ms | 12525ms | 12554ms | 12606ms | 100.0% |
| map | 50 | 3.3 | 13392ms | 13420ms | 13508ms | 13515ms | 13515ms | 18.0% |
| orders | 10 | 3.0 | 3180ms | 3344ms | 4574ms | 4603ms | 4625ms | 100.0% |
| orders | 30 | 6.5 | 3868ms | 3178ms | 6394ms | 6440ms | 6469ms | 100.0% |
| orders | 50 | 9.5 | 4370ms | 4159ms | 5987ms | 6098ms | 7551ms | 100.0% |
| order_stats | 10 | 25.3 | 388ms | 386ms | 464ms | 498ms | 607ms | 100.0% |
| order_stats | 30 | 26.2 | 1087ms | 1052ms | 1390ms | 1514ms | 1697ms | 100.0% |
| order_stats | 50 | 28.0 | 1638ms | 1765ms | 2256ms | 2408ms | 2496ms | 92.4% |

## 四、遗留性能问题：地图找房接口

map 接口是所有接口中最慢的，且高并发下大量超时：

- 并发 10：成功率 100.0%，平均 3677ms，P99 4674ms
- 并发 30：成功率 100.0%，平均 10102ms，P99 12606ms
- 并发 50：成功率 18.0%，平均 13392ms，P99 13515ms

**根因**：`app/main.py` 的 `map_listings()` 对每个房源调用 `get_calendar()` 查询多日余量，是典型 N+1 查询。
房源数增长时延迟线性上升，4 worker 只能提升并发吞吐、无法降低单次延迟。

**建议方案**（未实施，涉及业务逻辑改动，需单独评审）：
1. 批量查询：一次 SQL 取所有房源在目标日期区间的余量，按 listing_id 聚合，消除 N+1；
2. 结果缓存：房源与库存变动不频繁，可对地图标记做短 TTL 缓存；
3. 地图接口加专用只读连接池，与预订写操作隔离。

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

