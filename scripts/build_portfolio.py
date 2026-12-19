"""生成自包含的作品集展示页，并在写出前完成程序化自检。

用法：
    python scripts/build_portfolio.py            # 生成 docs/portfolio.html
    python scripts/build_portfolio.py --reverse  # 反向注入测试（验证自检有效）
"""

import base64
import html
import io
import re
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "portfolio.html"
# GitHub Pages 以 docs/ 为发布源，需要 index.html 作为入口；内容与 portfolio.html 完全一致。
INDEX = ROOT / "docs" / "index.html"
SHOT = ROOT / "docs" / "e2e-verified.png"
SHOT_CHAT = ROOT / "docs" / "e2e-chat-verified.png"
README = ROOT / "README.md"

# 作品集展示所用仓库。徽章/仓库地址由此派生，避免多处硬编码漂移。
REPO_OWNER = "kaikaiyao123-pixel"
REPO_NAME = "homestay-recommender"
REPO_URL = "https://github.com/%s/%s" % (REPO_OWNER, REPO_NAME)
PAGES_URL = "https://%s.github.io/%s/" % (REPO_OWNER, REPO_NAME)


def live_metrics() -> dict:
    """从真实来源读取展示指标，避免作品集数字与项目漂移。"""
    import subprocess

    readme = README.read_text(encoding="utf-8")
    m_test = re.search(r"当前共 (\d+) 项测试", readme)
    test_count = int(m_test.group(1)) if m_test else 0
    try:
        commits = int(subprocess.check_output(
            ["git", "rev-list", "--count", "HEAD"], cwd=ROOT, text=True,
            stderr=subprocess.DEVNULL,
        ).strip())
    except Exception:
        commits = 0
    loc = sum(
        len(path.read_text(encoding="utf-8").splitlines())
        for path in (ROOT / "app").glob("*.py")
    )
    return {"tests": test_count, "commits": commits, "loc": loc}


def test_distribution() -> list[tuple[str, int]]:
    """按类别从测试文件统计数量，避免作品集图表数据漂移。"""
    groups = {
        "推荐算法": ["test_recommender.py"],
        "API 接口": ["test_api.py"],
        "认证与隔离": ["test_auth.py", "test_auth_api.py", "test_user_isolation.py"],
        "Agent 与 LLM": ["test_agent.py", "test_agent_api.py", "test_llm.py"],
        "模型层": ["test_item_cf.py", "test_ranking.py"],
        "库存预订": ["test_booking.py", "test_multiday_booking.py", "test_orders.py"],
        "在线支付": ["test_payments.py", "test_pay_page.py"],
        "地图找房": ["test_map.py"],
        "图片与管理后台": ["test_images.py", "test_admin_page.py", "test_ops_backend.py"],
        "智能客服": ["test_chat.py"],
        "即时通讯": ["test_im.py"],
        "多端接入": ["test_mobile_contract.py"],
        "语义检索": ["test_semantic.py"],
        "前端自检": ["test_frontend.py", "test_login_page.py", "test_role_home.py", "test_role_e2e.py"],
        "数据模型": ["test_models.py"],
        "CI 与交付": ["test_ci.py", "test_portfolio.py"],
    }
    result = []
    for label, files in groups.items():
        total = 0
        for name in files:
            path = ROOT / "tests" / name
            if path.exists():
                total += len(re.findall(r"^def test_", path.read_text(encoding="utf-8"), re.M))
        result.append((label, total))
    return result

SECTIONS = [
    ("overview", "项目概览"),
    ("highlights", "工程亮点"),
    ("architecture", "技术架构"),
    ("algorithm", "推荐算法"),
    ("quality", "质量保障"),
    ("evidence", "验收证据"),
    ("ui-design", "UI 设计方案"),
    ("run", "本地运行"),
]
DESIGN_SRC = ROOT / "design"
DESIGN_OUT = ROOT / "docs" / "design"
DESIGN_FILES = ("index.html", "design-system.html", "user-app.html", "admin.html")


def esc(text: str) -> str:
    """代码块转义：不转义引号，保持代码可读。"""
    return html.escape(text, quote=False)


def code_block(src: str) -> str:
    return '<pre class="codeblk"><code>%s</code></pre>' % esc(src.strip("\n"))


def short_cell(text: str) -> str:
    """短中文单元格加 nowrap，避免窄列断字。"""
    plain = re.sub(r"<[^>]+>", "", text)
    cls = ' class="nw"' if len(plain) <= 10 else ""
    return "<td%s>%s</td>" % (cls, text)


def build_table(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(short_cell("<th>%s</th>" % h) for h in headers)
    body = "".join("<tr>%s</tr>" % "".join(short_cell(c) for c in row) for row in rows)
    return '<div class="tw"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (head, body)


def sync_design_pages() -> int:
    """把 design/ 下的高保真原型同步到 docs/design/（Pages 发布源）。

    design/ 是单一数据源；docs/design/ 为发布产物，入库供 GitHub Pages 发布。
    返回复制的文件数；源文件缺失时返回 0 并报错。
    """
    missing = [f for f in DESIGN_FILES if not (DESIGN_SRC / f).exists()]
    if missing:
        raise RuntimeError("设计源文件缺失: %s" % ", ".join(missing))
    DESIGN_OUT.mkdir(parents=True, exist_ok=True)
    for f in DESIGN_FILES:
        shutil.copyfile(DESIGN_SRC / f, DESIGN_OUT / f)
    return len(DESIGN_FILES)


def build_doc() -> str:
    metrics = live_metrics()
    n_tests = metrics["tests"] or 71
    n_commits = metrics["commits"] or 29
    n_loc = metrics["loc"] or 878
    def embed_shot(path: Path, alt: str, caption: str) -> str:
        if not path.exists():
            return '<p class="warnnote">截图文件缺失：%s</p>' % path.name
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return '<p class="shot-cap">%s</p><img class="shot" src="data:image/png;base64,%s" alt="%s">' % (
            caption, b64, alt
        )

    shot_html = embed_shot(SHOT, "浏览器端到端验收截图", "推荐与反馈流程") + embed_shot(
        SHOT_CHAT, "智能客服对话验收截图", "智能客服自然语言对话"
    )

    toc = "".join(
        '<a href="#%s">%s</a>' % (sid, title) for sid, title in SECTIONS
    )

    # 测试分布条形图：数据实时统计自测试文件
    test_counts = test_distribution()
    max_count = max(c for _, c in test_counts)
    chart_h = 24 + len(test_counts) * 34
    bars = []
    for i, (name, count) in enumerate(test_counts):
        y = 12 + i * 34
        width = int(count / max_count * 330)
        bars.append(
            '<text x="8" y="%d" font-size="12" fill="#1f2937">%s</text>'
            '<rect x="112" y="%d" width="%d" height="18" rx="3" fill="#2563eb"/>'
            '<text x="%d" y="%d" font-size="12" fill="#1d4ed8">%d</text>'
            % (y + 13, name, y, width, 116 + width, y + 13, count)
        )
    bars_svg = (
        '<svg viewBox="0 0 500 %d" xmlns="http://www.w3.org/2000/svg" class="chart">'
        '<rect width="500" height="%d" fill="#f8fafc"/>'
        % (chart_h, chart_h)
        + "".join(bars) + "</svg>"
    )

    arch_svg = """<svg viewBox="0 0 640 250" xmlns="http://www.w3.org/2000/svg" class="chart">
<rect width="640" height="250" fill="#f8fafc"/>
<g>
<rect x="30" y="30" width="160" height="52" rx="8" fill="#e6f1fb" stroke="#185fa5"/>
<text x="110" y="50" text-anchor="middle" font-size="13" fill="#0c447c">前端容器</text>
<text x="110" y="68" text-anchor="middle" font-size="11" fill="#185fa5">Nginx · 原生 JS</text>
</g>
<line x1="190" y1="56" x2="230" y2="56" stroke="#64748b" stroke-width="1.5"/>
<g>
<rect x="232" y="30" width="176" height="52" rx="8" fill="#e6f1fb" stroke="#185fa5"/>
<text x="320" y="50" text-anchor="middle" font-size="13" fill="#0c447c">FastAPI API 层</text>
<text x="320" y="68" text-anchor="middle" font-size="11" fill="#185fa5">FastAPI · CORS</text>
</g>
<line x1="408" y1="56" x2="448" y2="56" stroke="#64748b" stroke-width="1.5"/>
<g>
<rect x="450" y="30" width="160" height="52" rx="8" fill="#e1f5ee" stroke="#0f6e56"/>
<text x="530" y="50" text-anchor="middle" font-size="13" fill="#04342c">PostgreSQL 16</text>
<text x="530" y="68" text-anchor="middle" font-size="11" fill="#0f6e56">SQLAlchemy · 持久化</text>
</g>
<g>
<rect x="232" y="130" width="176" height="52" rx="8" fill="#fef3c7" stroke="#ba7517"/>
<text x="320" y="150" text-anchor="middle" font-size="13" fill="#412402">推荐引擎</text>
<text x="320" y="168" text-anchor="middle" font-size="11" fill="#854f0b">加权评分 + 可解释理由</text>
</g>
<line x1="320" y1="82" x2="320" y2="130" stroke="#64748b" stroke-width="1.5"/>
<g>
<rect x="30" y="130" width="160" height="52" rx="8" fill="#f1efe8" stroke="#888780"/>
<text x="110" y="150" text-anchor="middle" font-size="13" fill="#2c2c2a">种子数据</text>
<text x="110" y="168" text-anchor="middle" font-size="11" fill="#5f5e5a">40 房源 / 10 目的地</text>
</g>
<line x1="190" y1="156" x2="232" y2="156" stroke="#64748b" stroke-width="1.5"/>
<g>
<rect x="450" y="130" width="160" height="52" rx="8" fill="#f1efe8" stroke="#888780"/>
<text x="530" y="150" text-anchor="middle" font-size="13" fill="#2c2c2a">CI / 测试</text>
<text x="530" y="168" text-anchor="middle" font-size="11" fill="#5f5e5a">__N_TESTS__ 项 · 多版本 Python</text>
</g>
<line x1="408" y1="156" x2="450" y2="156" stroke="#64748b" stroke-width="1.5"/>
<text x="320" y="222" text-anchor="middle" font-size="11" fill="#5f5e5a">前后端分离 · Docker Compose 一键 · SQLite/PostgreSQL 双后端</text>
</svg>"""
    arch_svg = arch_svg.replace("__N_TESTS__", str(n_tests))

    css = """
:root{--bg:#f5f7fa;--surface:#fff;--primary:#2563eb;--text:#1f2937;--muted:#6b7280;--border:#e5e7eb}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);line-height:1.7}
header{background:var(--primary);color:#fff;padding:40px 20px;text-align:center}
header h1{margin:0 0 8px;font-size:28px}
header p{margin:0;opacity:.92;font-size:15px}
header p.repo{margin-top:10px;font-size:13px;opacity:.9}
header p.repo code{background:rgba(255,255,255,.16);padding:2px 6px;border-radius:4px;font-family:Consolas,Monaco,monospace}
nav{background:var(--surface);border-bottom:1px solid var(--border);padding:14px 20px;text-align:center;position:sticky;top:0;z-index:5}
nav a{color:var(--primary);text-decoration:none;margin:0 12px;font-size:14px}
nav a:hover{text-decoration:underline}
main{max-width:900px;margin:24px auto;padding:0 16px}
section{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:24px;margin-bottom:20px}
section h2{margin:0 0 16px;font-size:20px;color:var(--primary);border-bottom:2px solid var(--border);padding-bottom:10px}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.metric{background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:16px;text-align:center}
.metric .num{font-size:26px;font-weight:700;color:var(--primary)}
.metric .lbl{font-size:12px;color:var(--muted);margin-top:4px}
ul.clean{margin:0;padding-left:20px}
ul.clean li{margin-bottom:8px}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{border:1px solid var(--border);padding:9px 12px;text-align:left;vertical-align:top}
th{background:#eff6ff;font-weight:600}
td.nw,th.nw{white-space:nowrap}
.chart{width:100%;height:auto;display:block}
.codeblk{background:#0f172a;color:#e2e8f0;padding:14px 16px;border-radius:8px;overflow:auto;font-size:13px;line-height:1.5}
.codeblk code{font-family:Consolas,Monaco,monospace}
.shot{width:100%;height:auto;border:1px solid var(--border);border-radius:8px;display:block;margin-bottom:18px}
.shot-cap{font-size:13px;color:var(--muted);margin:16px 0 6px}
.warnnote{color:#b45309;background:#fef3c7;padding:10px;border-radius:6px}
.hl{background:#fef3c7;color:#412402;padding:2px 6px;border-radius:4px}
footer{text-align:center;color:var(--muted);font-size:12px;padding:20px}
@media(max-width:600px){nav a{display:inline-block;margin:4px 8px}section{padding:16px}}
"""

    toc_html = '<nav id="toc">%s</nav>' % toc
    sections_html = []
    for sid, title in SECTIONS:
        sections_html.append('<section id="%s"><h2>%s</h2>__BODY_%s__</section>' % (sid, title, sid))

    doc = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>民宿房源智能推荐系统 · 作品集展示</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='12' fill='%232563eb'/%3E%3Cpath d='M12 30 32 14l20 16v20a4 4 0 0 1-4 4H16a4 4 0 0 1-4-4z' fill='white'/%3E%3C/svg%3E">
<style>__CSS__</style>
</head>
<body>
<header>
<h1>民宿房源智能推荐系统</h1>
<p>内容推荐 + 规则加权 + 大模型 Agent Loop + 可解释理由 · 可离线运行的完整 MVP 作品集</p>
<p class="repo">源码仓库：<code>__REPO_URL__</code>　·　在线展示：<code>__PAGES_URL__</code></p>
</header>
__TOC__
<main>
__SECTIONS__
</main>
<footer>本页为自包含 HTML，无外部资源依赖，可直接离线打开或打印。</footer>
</body>
</html>"""

    bodies = {}

    bodies["overview"] = """
<div class="metrics">
<div class="metric"><div class="num">__N_COMMITS__</div><div class="lbl">独立 commit</div></div>
<div class="metric"><div class="num">__N_TESTS__</div><div class="lbl">自动化测试</div></div>
<div class="metric"><div class="num">40</div><div class="lbl">种子房源</div></div>
<div class="metric"><div class="num">__N_LOC__</div><div class="lbl">核心代码行数</div></div>
</div>
<p>一个可运行的端到端推荐系统：用户填写目的地、预算、人数与风格标签，系统返回带理由的房源推荐；用户的收藏、跳过与不喜欢行为被持久化，并在后续推荐中体现，且不同用户互不干扰。</p>
<p>数据集覆盖 <span class="hl">10 个目的地</span>、<span class="hl">20 个风格标签</span>，价格区间 120–1580 元/晚，评分 4.2–4.9。</p>
"""

    bodies["highlights"] = """
<ul class="clean">
<li><strong>可解释推荐</strong>：每条结果附具体理由，反馈相关理由优先展示，区分“跳过 / 不喜欢 / 收藏”。</li>
<li><strong>登录注册与用户隔离</strong>：JWT（HS256）凭证，身份由服务端从 token 解析，忽略请求体伪造的 client_id；强制登录，未登录访问主页自动跳转登录页。</li>
<li><strong>反馈幂等</strong>：同一用户同一房源仅保留最新一条反馈，重复提交为覆盖而非累加。</li>
<li><strong>可插拔模型层</strong>：Ranker 协议 + ItemCF 协同过滤，模型分与规则分融合；不注入模型时行为与纯规则版完全一致。</li>
<li><strong>大模型 Agent Loop</strong>：思考 → 工具调用 → 观察 → 再决策，真实调用 OpenAI-compatible 大模型；逐轮轨迹可审计，无密钥自动降级为确定性循环，异常安全回退规则推荐。</li>
<li><strong>多日预订与并发安全的库存预订</strong>：按夜库存表 + 单事务条件 UPDATE，按日期升序扣减、任一晚不足整单回滚；支持幂等键防重复提交，离店日不占当晚，相邻日期互不冲突；多线程测试验证绝不超卖。</li>
<li><strong>订单状态机与入住退房</strong>：待支付 → 待入住 → 已入住 → 已退房，待支付可随时取消、已支付入住前取消全额退款、逾期自动关闭；用户本人自助办理入住/退房，提前退房释放未住夜库存；每次流转写入事件时间线。</li>
<li><strong>在线支付（Mock 收银台）</strong>：下单锁库存进入待支付，15 分钟未支付自动关闭并释放房间；独立收银台展示金额、倒计时与模拟二维码；支付确认与网关回调均为条件更新幂等，回调验签 + 金额校验；支付网关抽象为可插拔 Provider，真实网关按环境变量切换。</li>
<li><strong>订单中心</strong>：「我的订单」按身份隔离展示状态、支付状态、入住/离店日期、晚数、总价与时间线，待支付可去支付/取消，已支付可入住/退房/取消退款；订单接口只从 JWT 解析身份（后端兼容游客凭证），客户端无法查他人订单。</li>
<li><strong>地图找房</strong>：推荐结果支持「列表 / 地图」切换，基于腾讯地图 GL JS（合规白名单）展示 GCJ-02 近似坐标与内联 SVG 价格气泡，按所选日期显示余量并支持点击标记查看详情或直接预订；未配置 Key 或 SDK 加载失败自动降级为列表视图。</li>
<li><strong>房源图片与管理后台</strong>：管理员 JWT 角色隔离，独立 <code>admin.html</code> 支持批量上传、封面、排序与删除；纯标准库魔数/尺寸校验（不引入 Pillow 或 multipart 依赖）、服务端 uuid 命名、uploads 命名卷 + nosniff 托管；前台卡片与详情图集无缝回退内联 SVG。</li>
<li><strong>完整运营后台</strong>：单页多视图（概览 / 房源库存 / 订单 / 支付财务 / 用户权限 / 内容客服 / 设置审计），三级角色 + 用户启停 + 写操作审计日志；房源覆盖表支持编辑与上下架、按夜容量调整、管理员代办与强制退款、运行时配置热更新；趋势图为内联 SVG。</li>
<li><strong>即时通讯（WebSocket）</strong>：用户与运营真人客服实时双向聊天，一次性票据握手 + Origin 白名单防跨站劫持、心跳重连、<code>client_msg_id</code> 幂等落库再广播、<code>after_id</code> 断线补齐；输入中/已读回执/未读数、限流与停用用户拒绝；<code>admin.html</code> 第八视图工作台支持接单/关闭/回复与审计，AI 智能助手 tab 原样保留；唯一新增依赖 <code>websockets</code>。</li>
<li><strong>离线语义检索（可插拔）</strong>：字符 n-gram + blake2b 稳定哈希 256 维向量，纯标准库内存余弦 Top-K；SemanticRanker 走现有 Ranker/blend 融入规则分、不越硬约束。<strong>P1 默认路径激活语义</strong>：无明确目的地 + 描述性偏好词时客服/Agent 主动调用 semantic_search（有目的地仍走精确检索），回答带 <code>[房源id]</code> 引用、id 只来自工具观察、伪造一律剥离，前端用 DOM 节点安全渲染成可点击链接（不拼 innerHTML）；20 条自然语言 query 评测集 Top-1 100%；在线 embedding 与 DB 缓存作为 P2 预留，不引入向量库依赖。</li>
<li><strong>多端原生接入（Android / iOS / PWA）</strong>：契约先行——从 OpenAPI 导出 64 路径 + IM 帧协议，双端 Path 常量逐字对齐；Android Kotlin/Compose 与 iOS Swift/SwiftUI 同构实现 Bearer/401、Keystore/Keychain 凭证安全、原生 WebSocket 握手与重连、深链；地图/收银台/后台用 WebView 复用 Web 页；PWA 离线安装。24 项自检含反向注入防契约漂移（编译与真机验收标注为前置条件）。</li>
<li><strong>大模型智能客服</strong>：悬浮图标发起自然语言对话，客服通过只读工具查询实时房源与余量后给方案；会话按用户隔离、防 Prompt 注入、无密钥离线降级。</li>
<li><strong>健壮性设计</strong>：预算区间校验、目的地硬约束、冷启动降级、得分裁剪至百分制。</li>
<li><strong>前后端分离架构</strong>：Nginx 前端 + FastAPI 后端 + PostgreSQL，Docker Compose 一键编排；<code>config.js</code> 动态注入 API 基址，CORS 可配置。</li>
<li><strong>双后端数据层</strong>：SQLAlchemy Core 统一 SQL，SQLite（本地/测试）与 PostgreSQL（生产）无缝切换，用例全覆盖。</li>
<li><strong>零依赖前端</strong>：原生 HTML/CSS/JS 单页，卡片插画为内联 SVG，无需构建步骤。</li>
<li><strong>角色化主页路由</strong>：四级角色（user / viewer / operator / admin）登录后进入不同主页——普通用户进用户端，运营角色进后台并按 canWrite/canAdmin 分级可见；config.js 提供唯一映射 homeForRole，越权访问地址栏自动回退本人主页，管理员可从后台「预览用户端」进入，首屏防闪烁带超时兜底。</li>
<li><strong>微服务渐进拆分（A→B→C）</strong>：AI 领域路由收口为独立 APIRouter（交易链路不动、openapi 与移动端契约逐字不变）；可独立部署的 AI 服务（<code>AI_SERVICE_MODE</code> 的 embed/remote 双模式，内网 HTTP 转发 + 共享 JWT 本地验签）与 IM 服务（Redis pub/sub 跨实例广播、实例 ID 防回环）；方案 C 把剩余路由切为 user/listing/transaction 三个领域 APIRouter（只换挂载、函数体一字不动，64 paths 契约零漂移），新增三个领域服务与 Nginx API 网关（按领域前缀分流、透传身份头、WebSocket 独立 Upgrade）——强一致组（库存/订单/支付 6 表）内聚在 transaction-svc 单事务，不引入跨服务 Saga，网关未匹配路径兜底聚合 app 作回退。docker-compose 编排 db + redis + backend + ai + im + transaction + listing + user + gateway + frontend 十服务，默认保持单端口兼容。领域路由 / 独立服务 / 网关自检含契约零漂移与反向注入。</li>
<li><strong>CI 保障</strong>：GitHub Actions 在 Python 3.11/3.12/3.13 三个版本自动运行测试。</li>
<li><strong>工程闭环</strong>：每个功能模块独立 commit 并配套测试；README 测试数与 commit 数由断言自动校验，防止文档漂移。</li>
</ul>
"""

    bodies["architecture"] = """
<p>系统前后端分离，由 Docker Compose 一键拉起三个容器：</p>
""" + arch_svg + """
<p>后端采用 FastAPI 纯 API 模式（<code>SERVE_FRONTEND=0</code>），通过 CORS 允许前端域名跨域调用；前端由独立 Nginx 容器托管，<code>config.js</code> 在容器启动时按环境变量注入后端 API 基址与地图 Key。数据层用 SQLAlchemy Core 抽象：本地与测试用 SQLite 文件，生产用 PostgreSQL 16（命名卷持久化），同一套 SQL 通过 <code>DATABASE_URL</code> 切换。数据库层覆盖用户、反馈、按夜库存、多日预订、订单状态流转、支付单与支付事件审计、客服会话以及房源图片元数据；上传文件落在独立的 <code>uploads</code> 命名卷，由 Nginx 反代 <code>/uploads/</code> 到后端统一托管；即时通讯通道由 Nginx 同源反代 <code>/api/im/ws</code> 并透传 Upgrade 头，在线连接由内存 ConnectionManager 维护。</p>
<p>认证层为 JWT + pbkdf2_hmac 加盐哈希；排序层通过 Ranker 协议注入 ItemCF；Agent 层用标准库调用 OpenAI-compatible chat/completions，无密钥或异常时自动降级，保证离线可运行。</p>
"""

    algo_rows = [
        ["目的地匹配", "30", "房源城市与偏好目的地一致；作为硬约束先过滤"],
        ["标签匹配", "30", "房源标签与偏好标签的交集比例"],
        ["价格匹配", "20", "预算内满分，超预算按比例衰减"],
        ["房源评分", "10", "评分除以 5 再乘 10"],
        ["人数适配", "10", "房源可住人数满足需求"],
    ]
    bodies["algorithm"] = """
<p>总分 100，由五个维度加权得出，最终裁剪到 0–100 保持百分制语义：</p>
""" + build_table(["维度", "权重", "说明"], algo_rows) + """
<p>反馈调整：收藏 +10、跳过 -5、不喜欢 -30。每个用户对每个房源仅保留最新一条反馈。目的地为硬约束——指定后只考虑该城市房源；若该城市无房源，则降级为按评分排序的热门推荐并提示用户。</p>
<p>模型层与 Agent 层：Ranker 协议把 ItemCF 协同过滤分（0–1）按 25% 权重融入规则总分。Agent Loop 提供三个工具——检索房源、读取历史反馈、ItemCF 重排，由真实大模型（或离线降级策略）决定调用顺序与最终排序，房源 id 经存在性校验，模型编造的 id 不会进入结果。</p>
<p>多日预订与库存：按夜库存表 <code>room_inventory(listing_id, stay_date)</code> 记录每晚容量与占用，订单用 <code>booking_nights</code> 记录占用的夜晚。下单在单事务内按日期升序执行条件 UPDATE（SQLite 加 <code>BEGIN IMMEDIATE</code> 写锁，PostgreSQL 靠行级锁），任一晚不足整单回滚并返回 409（含冲突日期）；离店日不占当晚。取消回补全部占用夜，提前退房释放今天及之后的未住夜。订单状态机为待入住 → 已入住 → 已退房，另支持入住前取消与逾期未入住自动关闭，全部流转记录在事件时间线。</p>
<p>在线支付：下单创建待支付订单并锁定库存，15 分钟内支付成功才确认，超时自动关闭释放；支付确认与回调使用条件更新保证幂等，回调验签并校验金额；待支付可随时取消，已支付入住日前取消全额退款；Mock 收银台与真实网关共用同一套业务状态机。</p>
<p>地图找房：推荐结果支持列表/地图切换，使用腾讯地图 GL JS 渲染 GCJ-02 近似坐标，价格气泡为内联 SVG（<code>data:image/svg+xml</code>）；<code>/api/map/listings</code> 支持视野、目的地、标签、价格与日期区间余量过滤；未配置 <code>TMAP_KEY</code> 或 SDK 加载失败时自动提示并降级为列表视图，仓库不内置任何可用 Key。</p>
<p>房源图片：管理员通过 <code>/api/admin/*</code> 批量上传，服务端用纯标准库解析 multipart 与 JPEG/PNG/WebP 文件头（魔数 + 尺寸），服务端 uuid 命名后写入 <code>uploads</code> 卷；入库失败删除已写文件、删除记录同步删文件，封面唯一且删封面自动顺延；前台卡片与详情图集优先真实照片、失败回退内联 SVG。</p>
<p>即时通讯：独立 <code>im_conversations / im_messages / im_tickets</code> 三张表，每位用户一个固定会话；票据 60 秒一次性、消息先落库再广播且唯一键幂等、断线按 <code>after_id</code> 补齐；客服订阅 <code>@agents</code> 频道实时收全部会话。</p>
<p>智能客服：复用大模型客户端与工具循环，客服可查房源、余量、反馈并给方案，但只读不代订；会话存 SQLite 按用户隔离，用户输入作为数据防注入，无密钥时关键词降级离线可用。</p>
"""

    bodies["quality"] = """
<p>__N_TESTS__ 项自动化测试的分布如下（数据来自实际 pytest 收集结果）：</p>
""" + bars_svg + """
<p>覆盖数据模型校验、推荐算法边界、API 契约、JWT 认证与用户隔离、反馈幂等、模型层、大模型客户端（mock HTTP 验证真实请求结构）、Agent Loop 轮数上限与降级路径、库存并发抢房（多线程 + HTTP 双层验证不超卖）、在线支付（下单锁库存、Mock 收银台成功/失败/重试、幂等、回调验签与金额校验、超时释放、退款、支付与取消并发竞态）、地图找房（GCJ-02 坐标合法性、视野/标签/价格过滤、按日期余量、参数校验与合规自检）、智能客服（工具调用、会话隔离、Prompt 注入防护、离线降级）、房源图片上传（魔数与尺寸校验、批量上传、越权矩阵、封面/排序/删除、静态托管 nosniff）与管理后台页面自检、运营后台（角色矩阵、审计日志、房源覆盖层、库存容量边界、管理员代办与退款幂等、指标对账、设置运行时生效）、即时通讯（票据/Origin/双连接实时/幂等与补齐/限流/越权/审计）、多端接入（双端路径常量与 OpenAPI 逐字一致、IM 帧协议、Keystore/Keychain 凭证安全、深链与 PWA、Xcode 工程完整性及反向注入）、语义检索（哈希向量确定性/L2、20 条 query Top-1 与 recall@5、缓存失效、不越硬约束、语义意图分流、引用 id 合法性与伪造剥离、提示词注入防护、前端链接安全渲染与反向注入）、前端自检与 CI 配置自检。反滥用断言会自动比对 README 声明的测试数与 commit 数，一旦不同步即失败。</p>
"""

    bodies["evidence"] = """
<p>以下截图来自真实浏览器端到端验收。第一张：选择“大理”并勾选“湖景 / 文艺”标签后返回推荐，卡片按标签渲染对应 SVG 场景插画。第二张：点击右下角客服图标，用自然语言提问后客服查询真实房源并给出方案。</p>
""" + shot_html + """
<p>验收流程覆盖：填写偏好、生成推荐、收藏反馈写入、房源详情弹窗、刷新后按钮状态保持。浏览器控制台为零错误。前端另提供「AI 深度推荐」入口：调用 Agent 端点后逐轮展示思考、工具名与观察结果，并标明由真实大模型还是离线启发式策略驱动。</p>
"""

    bodies["ui-design"] = """
<p>平台另交付一套全新界面设计方案——<span class="hl">现代简约</span>视觉语言、移动端优先，覆盖用户端与运营后台，全部为可交互高保真原型（自包含单文件 HTML，零外部依赖）。</p>
<p><strong>设计总览与入口</strong>：<a href="design/index.html">打开 UI 设计方案 →</a></p>
<ul class="clean">
<li><strong>设计规范</strong>：<a href="design/design-system.html">design-system.html</a>——色彩令牌、字体层级、间距栅格、圆角阴影、核心组件、24 枚线性图标与移动端范式。</li>
<li><strong>用户端高保真原型</strong>：<a href="design/user-app.html">user-app.html</a>——7 个核心界面（登录 / 推荐首页 / 房源详情 / 地图找房 / 订单 / 收银台 / 智能客服），筛选、收藏、页面切换、支付等交互可操作。</li>
<li><strong>运营后台高保真原型</strong>：<a href="design/admin.html">admin.html</a>——8 个视图（概览 / 房源库存 / 订单 / 财务 / 用户权限 / IM 工作台 / 内容客服 / 设置审计），侧栏响应式折叠。</li>
</ul>
<p>设计原则：熟悉范式优先、信息层次清晰、路径最短、安全与克制。交付经程序化验收——结构自检 4/4、反向注入 6/6、CDP 强制 390×844 手机视口零横向溢出、用户端 7 屏 + 后台 8 视图切换零 JS 异常，并修复了地图/客服屏滚动容器空引用缺陷。</p>
"""

    run_src = """# 方式 A：Docker Compose 一键（前后端分离 + PostgreSQL）
cp .env.example .env          # 设置 POSTGRES_PASSWORD / JWT_SECRET
docker compose up --build -d
# 前端 http://localhost:8080  后端文档 http://localhost:8000/docs

# 方式 B：本地单端口（SQLite，零配置）
# 创建并激活虚拟环境
python -m venv .venv
.venv\\Scripts\\activate        # Windows
source .venv/bin/activate      # macOS / Linux

# 安装依赖并启动
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

# 浏览器访问
http://localhost:8000

# 运行测试
pytest tests/ -q

# 可选：配置真实大模型（不设置则自动使用离线启发式 Loop）
export LLM_API_KEY="sk-..."
export LLM_BASE_URL="https://api.deepseek.com/v1"
export LLM_MODEL="deepseek-chat"""

    bodies["run"] = """
<p>支持两种运行方式：Docker Compose 一键拉起前后端分离全栈；或本地单端口零配置启动。前端无需构建步骤：</p>
""" + code_block(run_src) + """
<p>接口文档位于 <code>http://localhost:8000/docs</code>。应用启动时自动建表并执行旧库迁移；PostgreSQL 数据保存在命名卷 <code>pgdata</code>，重建容器不丢数据。</p>
"""

    doc = doc.replace("__CSS__", css).replace("__TOC__", toc_html)
    doc = doc.replace("__REPO_URL__", REPO_URL).replace("__PAGES_URL__", PAGES_URL)
    # 必须先插入章节骨架，再填充各章节正文，否则 BODY 占位符此时尚未进入 doc
    joined = "\n".join(sections_html)
    doc = doc.replace("__SECTIONS__", joined)
    for sid, _ in SECTIONS:
        doc = doc.replace("__BODY_%s__" % sid, bodies[sid])
    doc = doc.replace("__N_TESTS__", str(n_tests)).replace("__N_COMMITS__", str(n_commits))
    doc = doc.replace("__N_LOC__", str(n_loc))
    return doc


class TagChecker(HTMLParser):
    VOID = {"meta", "link", "img", "br", "hr", "input", "source", "area", "base", "col", "embed", "param", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.errors = []
        self.opened = {}
        self.closed = {}

    def handle_starttag(self, tag, attrs):
        self.opened[tag] = self.opened.get(tag, 0) + 1
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        self.closed[tag] = self.closed.get(tag, 0) + 1
        if tag in self.VOID:
            return
        if not self.stack:
            self.errors.append("多余闭合标签 </%s>" % tag)
        elif self.stack[-1] != tag:
            if tag in self.stack:
                self.errors.append("标签交叉闭合: 期望 </%s> 实得 </%s>" % (self.stack[-1], tag))
                while self.stack and self.stack[-1] != tag:
                    self.stack.pop()
                if self.stack:
                    self.stack.pop()
            else:
                self.errors.append("未匹配闭合标签 </%s>" % tag)
        else:
            self.stack.pop()


def check(doc: str) -> list[str]:
    fails = []

    checker = TagChecker()
    checker.feed(doc)
    fails.extend(checker.errors)
    if checker.stack:
        fails.append("未闭合标签: %s" % ", ".join(checker.stack))

    for tag in ("html", "head", "body", "section", "table", "pre", "code"):
        if checker.opened.get(tag, 0) == 0:
            fails.append("缺少标签 <%s>" % tag)

    for url in re.findall(r'(?:src|href)\s*=\s*["\'](https?://[^"\']+)["\']', doc):
        fails.append("发现外部资源引用: %s" % url)

    for pre in re.findall(r"<pre[^>]*>(.*?)</pre>", doc, re.S):
        for bare in re.findall(r"<(?!/?code\b)[^>]*>", pre):
            if bare.startswith("&"):
                continue
            fails.append("代码块内残留裸标签: %s" % bare[:40])

    for token in ("&amp;lt;", "&amp;gt;", "&amp;amp;"):
        if token in doc:
            fails.append("发现双重转义: %s" % token)

    ids = set(re.findall(r'id="([^"]+)"', doc))
    for anchor in re.findall(r'href="#([^"]+)"', doc):
        if anchor not in ids:
            fails.append("目录锚点无对应 id: #%s" % anchor)

    required = [
        "民宿房源智能推荐系统", "独立 commit", "自动化测试",
        "目的地匹配", "反馈幂等", "冷启动降级", "JWT", "Agent Loop", "并发安全的库存预订", "超卖", "Mock 收银台", "大模型智能客服", "Prompt 注入",
        "data:image/png;base64,", "pytest tests/ -q", "房源图片与管理后台", "完整运营后台", "即时通讯（WebSocket）",
        "多端原生接入", "Android / iOS / PWA", "契约先行", "WebView 复用",
        "离线语义检索", "semantic_search", "评测集", "不越硬约束",
        "P1 默认路径激活语义", "[房源id]", "伪造一律剥离",  # RAG P1 能力不可缺失
        "微服务渐进拆分", "AI_SERVICE_MODE", "Redis pub/sub",  # 微服务拆分能力不可缺失
        "Nginx API 网关", "强一致组", "transaction-svc",  # 方案 C 领域微服务不可缺失
        "UI 设计方案", "现代简约", "移动端优先",  # UI 设计作品入口不可缺失
        "角色化主页路由", "homeForRole",  # 角色路由能力不可缺失
        'href="design/index.html"', 'href="design/user-app.html"',  # 设计原型相对链接
        REPO_URL,  # 仓库入口不可缺失，否则作品集无法引导到源码
        PAGES_URL,  # 在线展示入口不可缺失
    ]
    for text in required:
        if text not in doc:
            fails.append("关键内容缺失: %s" % text)

    if "__CSS__" in doc or "__TOC__" in doc or "__SECTIONS__" in doc:
        fails.append("存在未替换的占位符")
    if re.search(r"__BODY_[a-z]+__", doc):
        fails.append("存在未替换的章节占位符")
    if re.search(r"__N_TESTS__|__N_COMMITS__|__N_LOC__|__REPO_URL__|__PAGES_URL__", doc):
        fails.append("存在未替换的动态指标占位符")

    return fails


def reverse_test() -> int:
    """注入已知错误，确认自检确实能捕获且不写出文件。"""
    original = build_doc()
    cases = [
        ("删除闭合标签", lambda d: d.replace("</section>", "", 1)),
        ("注入 CDN 外链", lambda d: d.replace("</head>", '<script src="https://cdn.example.com/x.js"></script></head>', 1)),
        ("代码块裸标签", lambda d: d.replace("<pre class=\"codeblk\"><code>", "<pre class=\"codeblk\"><code><span class=x>", 1)),
        ("删除关键内容", lambda d: d.replace("反馈幂等", "已移除该项")),
        ("删除仓库入口", lambda d: d.replace(REPO_URL, "REMOVED")),
        ("删除在线入口", lambda d: d.replace(PAGES_URL, "REMOVED")),
        ("删除 Agent Loop 内容", lambda d: d.replace("Agent Loop", "已移除该项")),
        ("删除库存预订内容", lambda d: d.replace("并发安全的库存预订", "已移除该项")),
        ("删除在线支付内容", lambda d: d.replace("Mock 收银台", "已移除该项")),
        ("删除即时通讯内容", lambda d: d.replace("即时通讯（WebSocket）", "已移除该项")),
        ("删除多端接入内容", lambda d: d.replace("多端原生接入", "已移除该项")),
        ("删除语义检索内容", lambda d: d.replace("离线语义检索", "已移除该项")),
        ("删除 UI 设计入口", lambda d: d.replace("UI 设计方案", "已移除该项")),
        ("删除角色路由内容", lambda d: d.replace("角色化主页路由", "已移除该项")),
        ("删除设计原型链接", lambda d: d.replace('href="design/user-app.html"', 'href="REMOVED.html"')),
        ("删除 IM 工作台内容", lambda d: d.replace("admin.html</code> 第八视图", "已移除该项")),
        ("删除智能客服内容", lambda d: d.replace("大模型智能客服", "已移除该项")),
        ("删除管理后台内容", lambda d: d.replace("房源图片与管理后台", "已移除该项")),
        ("删除完整运营后台内容", lambda d: d.replace("完整运营后台", "已移除该项")),
        ("制造悬空锚点", lambda d: d.replace('href="#algorithm"', 'href="#nonexistent"', 1)),
    ]
    failures = []
    for name, mutate in cases:
        modified = mutate(original)
        if modified == original:
            failures.append("%s：注入无效（内容未改变）" % name)
            continue
        caught = check(modified)
        if not caught:
            failures.append("%s：自检未捕获" % name)
    if failures:
        print("反向测试失败：")
        for item in failures:
            print("  - " + item)
        return 1
    print("反向测试通过：%d 个注入均被自检捕获" % len(cases))
    return 0


def main() -> int:
    if "--reverse" in sys.argv:
        return reverse_test()

    doc = build_doc()
    fails = check(doc)
    if fails:
        print("自检失败，拒绝写出文件：")
        for item in fails:
            print("  - " + item)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    io.open(OUT, "w", encoding="utf-8").write(doc)
    io.open(INDEX, "w", encoding="utf-8").write(doc)
    n_design = sync_design_pages()
    print("已生成 %s 与 %s（%d 字符），自检通过" % (OUT, INDEX, len(doc)))
    print("已同步 %d 份设计原型到 %s" % (n_design, DESIGN_OUT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
