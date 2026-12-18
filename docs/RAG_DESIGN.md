# 向量检索 / RAG 技术方案（待评审）

> 状态：**方案阶段，尚未实现**。本文只描述设计，不含代码改动、不改测试数、不改 API 契约。
> 评审通过后按第 6 节分阶段落地。

## 0. 现状与结论

先摆三个实测事实，它们直接决定方案走向：

| 事实 | 证据 | 对方案的影响 |
|------|------|-------------|
| 语料极小：40 条房源、每条一句话描述、20 个固定标签、10 个目的地 | `app/seed.py` | 暴力余弦 O(40×d) 是微秒级，向量库的性能优势无从谈起 |
| 无 numpy / sklearn / scipy，项目坚持零新增依赖 | `requirements.txt` 仅 8 项 | 向量与检索必须用标准库实现 |
| 当前 LLM 端点不支持 `/embeddings` | 实测 `jojocode.com/v1/embeddings`：`text-embedding-3-small`/`ada-002` 均 404，对 chat 模型发 embeddings 请求返回 `request_rejected` | 在线 embedding 不能作为默认路径，必须可插拔、默认离线 |

**结论：本阶段不引入独立向量数据库（Milvus / Qdrant / Weaviate），也不上 pgvector。**
理由是：这里的瓶颈不是"检索快不快"，而是"用户模糊描述能否匹配到房源"——换数据库解决不了 embedding 质量问题；而独立服务会引入新端口、新运维面，与项目"零新增依赖、SQLite/PG 双后端一致"的既有约束冲突。

真正的做法：**做一层可插拔的语义层，挂到现有 `Ranker` 协议与 Agent 工具链上**，把"向量数据库"降级为一个未来可替换的存储细节。

## 1. 目标与非目标

**目标**
- 用户用自然语言（"安静、能看星星的院子"）能检索到语义相关房源，而不只靠标签精确匹配。
- 推荐、Agent、客服三个出口共享同一套语义检索能力，不各写一份。
- 检索结果可解释：给出命中片段与语义分，进入已有 `agent_trace`。
- 全程离线可用、确定性可测试；有合规 embedding 端点时可无缝切换提升质量。

**非目标（本阶段明确不做）**
- 不部署任何新服务、不新增 Python 依赖、不改双后端一致性。
- 不把语义分作为唯一排序依据（它只是融合特征之一）。
- 不承诺"真语义理解"——默认哈希向量是词面相似，见第 7 节风险。
- 不做向量库持久化集群、不做分布式检索。

## 2. 总体架构

五个部件，自上而下：

1. **输入**：用户查询串或 `UserPreference`。
2. **Embedding Provider 协议**：两种实现——默认本地哈希向量（纯标准库），可选在线 `/embeddings`（当前端点不支持，留接口）。
3. **向量索引**：40 条房源向量常驻内存做余弦 Top-K；向量可落 DB 缓存，用内容哈希做增量失效。
4. **融合层**：`SemanticRanker` 实现现有 `Ranker` 协议，走已有的 `blend()` 融入规则分。
5. **三个出口**：推荐理由、Agent 的 `semantic_search` 工具、客服 RAG 接地。

`pgvector` 画成虚线可选项：只有数据量上千且有运维资源时才启用，届时只替换索引实现，不动上层。

## 3. 关键设计决策

### 3.1 Embedding 来源：协议 + 双实现

定义 `EmbeddingProvider` 协议（`embed(texts) -> list[list[float]]`，`name`、`dim`），两种实现：

- **`HashEmbedding`（默认）**：字符 n-gram（中文按单字 + 相邻双字，英文/数字按 `\w+`）→ `blake2b` 稳定哈希取模分桶 → 词频加权 → L2 归一化。**必须用 `hashlib` 而非 Python 内置 `hash()`**（后者进程间随机化，会破坏确定性与缓存）。维度固定 256，作为测试断言的一部分。
- **`OpenAIEmbedding`（可选）**：复用 `LLM_BASE_URL` + `LLM_API_KEY`，走 OpenAI-compatible `/embeddings`，模型名与维度由 `EMBEDDING_MODEL` / `EMBEDDING_DIM` 配置。**当前未启用**：端点实测不支持；代码就绪，等有可用端点（或本地 Ollama）时改环境变量即可切换。

选择逻辑与 `agent.py` 里 `OpenAIChatModel` / `HeuristicChatModel` 的降级模式一致：**配置缺失或请求失败自动回退哈希实现**，不让接口 500。

### 3.2 向量存储与索引

- 启动时从 `load_all_listings()`（含上下架覆盖层）构建 40 条向量，常驻内存，余弦相似度 Top-K。
- DB 缓存表 `listing_embeddings(listing_id, provider, model, dim, vec_json, content_hash, updated_at)`，SQLite/PG 通用（向量存 TEXT/JSON，不用 PG 专有类型）。
- `content_hash = sha256(title + description + tags + location + price)`：命中且 provider/model/dim 一致就复用，避免每次启动重算在线向量；房源编辑或上下架后只重算那一条。
- 索引实现藏在 `VectorIndex` 协议后，`InMemoryIndex` 是默认实现；未来 `PgVectorIndex` 可替换而不动上层。

### 3.3 与现有排序融合（最小侵入点）

新增 `SemanticRanker` 实现 `app/ranking.py` 的 `Ranker` 协议，`score()` 返回 0-1 的查询-房源余弦相似度。这样**直接复用已有的 `recommend(..., ranker=...)` 与 `blend()`（0.75×规则分 + 25×模型分）**，不改推荐函数签名、不动现有 338 项测试的契约。

关键约束：**语义只在候选集内重排，不参与硬过滤**。目的地硬约束、预算、人数仍由现有逻辑先行过滤，遵循"过滤型约束必须先于打分"的历史教训。语义分永远不能把异地房源拉进结果。

### 3.4 Agent 与客服工具化

- 在 `agent.py` 注册 `semantic_search(query, limit)` 工具，返回 Top-K 房源 id + 命中片段 + 相似度，并加入 `SYSTEM_PROMPT` 工具清单与 `HeuristicChatModel` 的确定性分支。
- 在 `chat.py` 注册同名只读工具，客服可回答"有没有类似XXX的房源"。
- 现有防线继续生效：**房源 id 只能来自工具观察结果**，模型编造的 id 一律丢弃（已有双重校验）。

### 3.5 RAG 接地与防注入

- 检索片段注入 **user message 的上下文区**，不注入 System Prompt；System Prompt 的安全规则保持不变。
- 回答中引用房源用 `[房源id]` 标记，前端可点击跳详情。
- 政策类问题（退款、入住、支付超时）另建结构化 FAQ 片段：命中后由**标准答案模板**输出，LLM 只做措辞润色，不允许改写规则本身——避免 RAG 把权威政策变成模型自由发挥。

### 3.6 API 与契约影响

- 优先**不加新公开接口**：语义能力作为 `recommend` 的可选 ranker 与 Agent/客服工具暴露，避免触发 `mobile/contract/openapi.json` 与双端路径常量的连锁同步。
- 若评审后决定加 `/api/semantic/search`，必须同步执行 `python scripts/export_mobile_contract.py` 并重跑 `tests/test_mobile_contract.py`——否则"契约 vs 线上 app 逐字一致"断言会失败。
- 响应可选增加 `semantic_score` / `matched_snippet` 字段用于可解释性，向后兼容。

## 4. 数据模型

```text
listing_embeddings
  listing_id     INTEGER  NOT NULL   -- 关联房源
  provider       TEXT     NOT NULL   -- hash / openai
  model          TEXT     NOT NULL   -- 哈希版本或 embedding 模型名
  dim            INTEGER  NOT NULL   -- 向量维度，防混用
  vec_json       TEXT     NOT NULL   -- 向量数组（TEXT 兼容 SQLite/PG）
  content_hash   TEXT     NOT NULL   -- 房源内容指纹，增量失效
  updated_at     TEXT     NOT NULL
  PRIMARY KEY (listing_id, provider, model)
```

## 5. 评测与测试策略

不用大模型评判，用确定性断言 + 小评测集：

- **确定性**：相同输入 → 相同向量；维度=256；L2 范数≈1；内置 `hash()` 禁用（防止随机化）。
- **质量评测集**：10–20 条 query → 期望房源 id，`recall@5` 作为门槛（例："洱海边安静小院" 应命中洱海相关房源；"亲子带狗" 应命中亲子/宠物友好标签房源）。
- **融合不越界**：异地房源即使语义分高也不能进入目的地硬约束后的结果。
- **缓存失效**：内容哈希不变不重算；provider/model/dim 任一变化必须重算。
- **RAG 防注入**：片段里伪造的房源 id 必须被校验丢弃；系统提示不被用户输入改写。
- **反向注入**：注入一条"语义分覆盖硬约束"的断言必须被测试捕获，证明自检不是空壳。

## 6. 分阶段路线

| 阶段 | 内容 | 交付 | 依赖 |
|------|------|------|------|
| P0 | HashEmbedding + InMemoryIndex + SemanticRanker 接入 recommend 可选开关 + 评测集 | 离线可跑、无新依赖、契约不变 | 无 |
| P1 | semantic_search 进 Agent 与客服；片段引用；防注入 | 三个出口共享语义能力 | P0 |
| P2 | OpenAIEmbedding 可插拔 + DB 缓存 + content_hash 增量 | 有端点即可切换真语义 | P0，需可用 `/embeddings` 端点 |
| P3 | pgvector / 独立向量库 | 仅数据上千、有运维资源时 | 规模变化，本阶段不承诺 |

## 7. 风险与诚实边界

- **哈希向量是词面相似，不是语义理解**。"海景"与"看海"未必同向，因此必须与标签/规则分融合，不能单独用语义排序。
- **中文无分词**用字符 n-gram 是权衡：稳定、零依赖，但对长尾表述的泛化弱于真实 embedding。
- **在线端点未验证**：当前端点不支持 `/embeddings`，P2 的"真语义"只有在换成支持该路由的服务（或本地 Ollama）后才成立，届时需在真实环境复验。
- **收益有限**：40 条数据下语义检索的边际价值主要是作品集叙事，不是业务指标；不夸大其实际效果。
- **契约连锁**：任何新 API 都要同步移动端契约，否则 CI 会红——已在 3.6 节列为必做项。

## 8. 待评审确认

1. Embedding 默认策略：先只做哈希离线版（P0），还是同时预留并配置在线端点接口（P0+P2 骨架）？
2. 是否同意"不加新公开接口"，语义能力只通过现有 recommend/Agent/客服暴露？
3. RAG 范围：只做房源语义检索，还是同时做政策 FAQ 的标准答案接地？
4. 是否需要一份 10–20 条 query 的评测集作为验收门槛（建议要，否则质量无从度量）？
