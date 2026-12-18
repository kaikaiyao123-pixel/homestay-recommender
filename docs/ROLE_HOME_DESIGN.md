# 角色化主页路由方案（评审稿）

> 目标：不同权限账号登录后进入不同主页；越权访问自动回退到本人主页。
> 状态：**仅方案，未改代码**。确认后再实施。

## 1. 现状（基于实际代码）

| 事实 | 位置 | 影响 |
|---|---|---|
| 后端有 4 级角色 `user(0) / viewer(1) / operator(2) / admin(3)` | `app/database.py` 的 `ROLES` / `ROLE_LEVEL` | 权限基础现成，无需新增 |
| `/api/me` 已返回 `role` 与 `is_admin` | `app/main.py` 约 1023 行 | 前端可直接判定角色，无需新接口 |
| 登录成功统一跳 `nextUrl`，默认 `index.html`，**不看角色** | `frontend/login.html` 的 `goHome()` | 这是要改的核心点 |
| 主页 `index.html` bootstrap 只记录 `window.__IS_ADMIN__`，任何登录用户都能进 | `frontend/index.html` 约 1652 行 | 运营角色登录后会落在用户端 |
| 后台 `admin.html` 以 `me.is_admin` 为门槛，仅 admin 可进 | `frontend/admin.html` 约 447 行 | viewer/operator 被挡在后台外 |
| 后台内部已有 `canWrite()`（≥operator）/ `canAdmin()`（=admin）按钮级控制 | `frontend/admin.html` 约 403 行 | 角色分级 UI 现成，复用即可 |
| `safeNext()` 已防开放重定向（仅允许站内路径） | `frontend/login.html` 约 130 行 | 角色路由须继续复用它 |

结论：**后端零改动**，全部工作在前端三个文件的路由与门槛判断。

## 2. 目标映射（本次评审确认）

| 角色 | 级别 | 登录后主页 | 后台内可见能力 |
|---|---|---|---|
| `user` | 0 | `index.html`（用户端） | 不进后台 |
| `viewer` | 1 | `admin.html`（运营后台） | 只读：看概览/房源/订单/财务/用户/审计，无编辑、无 IM 回复 |
| `operator` | 2 | `admin.html`（运营后台） | 可写：房源编辑、订单/IM 操作；无用户角色管理、无设置 |
| `admin` | 3 | `admin.html`（运营后台） | 全部能力 |

即"两级主页"：用户端 / 运营后台；后台内按现有 `canWrite` / `canAdmin` 分级。

## 3. 核心设计：一处判定，两处消费

### 3.1 角色 → 主页的唯一映射（新增，放在共享脚本 `config.js`）

避免每个页面各写一套规则导致漂移。新增一个纯函数：

```js
function homeForRole(role) {
  // user 及未知角色 → 用户端；viewer/operator/admin → 运营后台
  return (role === 'viewer' || role === 'operator' || role === 'admin')
    ? 'admin.html' : 'index.html';
}
```

> `config.js` 已被所有页面以 `<script src="/config.js">` 引入，是天然的共享位置。它只注入全局变量、不含密钥，把路由映射放这里最省事且不破坏现有结构。

### 3.2 登录页：登录后按角色去本人主页

`goHome(token)` 改为先查 `/api/me` 拿角色，再决定落地页：

```
登录成功 → 存 token → GET /api/me → homeForRole(role) → 跳转
```

- `next` 参数仍然保留，但**仅当目标页与角色匹配时才生效**：
  - 例：管理员从 `admin.html` 被踢去登录，登录回来应回 `admin.html` ✅
  - 例：普通用户伪造 `next=admin.html`，校验不匹配 → 强制回 `index.html` ✅（与"越权回退"一致）
- `/api/me` 失败时降级为 `index.html`，不阻塞登录。

### 3.3 各主页 bootstrap：越权回退本人主页

在两页拿到 `/api/me` 之后，各加一道对称校验：

- **`index.html`**：若角色是 viewer/operator/admin（运营侧），说明他不该在用户端 → 回退 `admin.html`。
- **`admin.html`**：门槛从 `me.is_admin` 放宽为 `role ≥ viewer`；若角色是 `user`，回退 `index.html`（替换现在的"提示 1.5 秒后跳"为直接回退，符合你选的"回退本人主页"）。

两页都复用 3.1 的 `homeForRole(role)` 判定，得到"该角色应去的页面"，与当前页比较，不一致就 `location.replace(homeForRole(role))`。这样规则只有一份。

### 3.4 回退体验

- 用 `location.replace`（不产生历史记录，避免回退按钮死循环）。
- 回退时给一句轻提示（沿用 `admin.html` 的 `globalNotice`：如"该页面需要运营权限，已返回您的主页"），1 秒后跳转，让用户明白发生了什么而不是"莫名其妙被踢"。

## 4. 改动清单（预估）

| 文件 | 改动 | 风险 |
|---|---|---|
| `frontend/config.js` | 新增 `homeForRole()` | 极低 |
| `frontend/login.html` | `goHome()` 按角色决定落地页；`next` 增加角色匹配校验；补一个测试锚点函数 | 中（核心流程，需覆盖测试） |
| `frontend/index.html` | bootstrap 增加"运营角色回退后台"判断 | 低 |
| `frontend/admin.html` | 门槛 `is_admin` → `role≥viewer`；`user` 回退用户端 | 低（内部按钮级权限逻辑不动） |
| `tests/test_frontend.py` 等 | 新增路由断言 | 无 |
| README / 作品集 | 测试数 + 功能描述同步 | 无 |

**后端零改动**，`/api/me`、`ROLE_LEVEL` 现成。

## 5. 需要新增的测试（防回归）

1. `config.js` 含 `homeForRole` 且四类角色映射正确。
2. 登录页 `goHome` 内含角色判定调用，`next` 有角色匹配校验。
3. `index.html` bootstrap 含运营角色回退判断。
4. `admin.html` 门槛用角色级别判断、`user` 会回退。
5. 反向注入：删掉任一判断，测试必须变红。

## 6. 边界与权衡（请留意）

1. **管理员想预览用户端怎么办？** 按本次方案，运营角色访问 `index.html` 会被回退到后台，管理员无法在浏览器里体验用户端。若要保留预览能力，可加一个显式入口（如后台顶栏「预览用户端」链接带 `?preview=1`，校验该参数时跳过回退）。**需你确认是否要这个口子。**
2. **`viewer` 是否算"进后台"？** 本方案按你选的两级处理（viewer 进后台只读）。若你更希望 viewer 有独立只读看板，那是"三级"方案，需另做。
3. **首屏闪烁**：/bootstrap 先渲染再判断角色，可能有极短的页面闪现。可在判断完成前给 `body` 加 `visibility:hidden`，判定后再显示；属体验优化，可放第二阶段。

## 7. 验收方式

- 全量 pytest（现 387 项 + 新增路由测试）。
- 用真实后端建 4 个角色的账号，逐一走登录 → 落地页 → 越权访问地址栏 → 回退，人工/CDP 各验一遍。
- 提交后 CI 6 项全绿 + Pages 可访问。

## 8. 待你拍板

- [ ] 是否给管理员保留「预览用户端」的显式入口（第 6 节第 1 点）？
- [ ] 首屏防闪烁是否纳入本次，还是放第二阶段？
- [ ] 确认后我按第 4 节清单实施。
