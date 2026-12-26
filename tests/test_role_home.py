"""角色化主页路由自检：映射唯一、登录按角色落地、越权回退、预览入口、防闪烁。"""

from pathlib import Path

FRONTEND = Path(__file__).parent.parent / "frontend"
INDEX = FRONTEND / "index.html"
LOGIN = FRONTEND / "login.html"
ADMIN = FRONTEND / "admin.html"
PAY = FRONTEND / "pay.html"
CONFIG = FRONTEND / "config.js"

OPS_ROLES = ("viewer", "operator", "admin")


def _cfg():
    return CONFIG.read_text(encoding="utf-8")


def _html(path):
    return path.read_text(encoding="utf-8")


def test_config_has_single_role_mapping():
    """config.js 提供唯一映射函数，供所有页面共用，避免规则漂移。"""
    cfg = _cfg()
    assert "function homeForRole(role)" in cfg, "缺少 homeForRole 映射函数"
    assert "function isOpsRole(role)" in cfg, "缺少 isOpsRole 判定函数"
    for role in OPS_ROLES:
        assert "'%s'" % role in cfg, "映射函数未覆盖角色 %s" % role
    assert "'admin.html' : 'index.html'" in cfg, "映射应区分后台与用户端"


def test_all_pages_load_config():
    """角色映射依赖 config.js，四页都必须引入。"""
    for path in (INDEX, LOGIN, PAY, ADMIN):
        assert "config.js" in _html(path), "%s 未引入 config.js，无法使用角色映射" % path.name


def test_login_lands_by_role():
    """登录成功按角色落地，且 next 只在目标与角色匹配时保留。"""
    html = _html(LOGIN)
    assert "async function goHome(token)" in html, "goHome 应为异步以查询角色"
    assert "fetch('/api/me'" in html, "登录后应查询 /api/me 获取角色"
    assert "homeForRole(role)" in html, "落地页应由角色映射决定"
    assert "isOpsRole(role) ? 'admin.html' : 'index.html'" in html, \
        "next 校验应与角色主页匹配，防伪造 next=admin.html"
    # 原契约不破坏：仍持久化 token 并清理旧客服会话
    assert "homestay_token" in html and "removeItem('homestay_chat_session')" in html


def test_index_ops_role_falls_back():
    """运营角色停留在用户端应回退后台；管理员可用 preview=1 显式预览。"""
    html = _html(INDEX)
    assert "if (!getToken()) { goLogin(); return; }" in html, "强制登录守卫不得被移除"
    assert "isOpsRole(role)" in html, "缺少运营角色判定"
    assert "window.location.replace('admin.html')" in html, "运营角色应回退后台"
    assert "get('preview') === '1'" in html, "缺少预览参数识别"
    assert "preview && role === 'admin'" in html, "仅管理员可用预览入口"


def test_admin_threshold_is_role_based():
    """后台门槛放宽到 viewer 及以上；user 回退用户端；保留 me.is_admin 兜底。"""
    html = _html(ADMIN)
    assert "me.is_admin" in html, "保留 me.is_admin 兼容断言"
    assert "不是管理员" in html and "index.html" in html, "保留回退提示与地址"
    assert "isOpsRole(meRole)" in html, "门槛应基于角色而非仅 is_admin"
    assert "me.role || (me.is_admin ? 'admin' : 'user')" in html, "老数据应能兜底推导角色"
    # 内部按钮级权限未被破坏
    assert "function canWrite()" in html and "function canAdmin()" in html


def test_admin_preview_entry():
    """后台顶栏提供管理员专属的预览用户端入口。"""
    html = _html(ADMIN)
    assert 'id="preview-home"' in html, "缺少预览入口元素"
    assert 'href="index.html?preview=1"' in html, "预览入口应带 preview=1"
    assert "document.getElementById('preview-home').hidden = meRole !== 'admin'" in html, \
        "预览入口应仅管理员可见"


def test_first_paint_anti_flash():
    """两页首屏防闪烁：初始隐藏 + 主动显示 + 超时兜底防白屏。"""
    for path in (INDEX, ADMIN):
        html = _html(path)
        assert '<body class="booting">' in html, "%s body 初始应隐藏" % path.name
        assert "body.booting" in html and "opacity: 0" in html, "%s 缺少隐藏样式" % path.name
        assert "function revealBody()" in html, "%s 缺少显示函数" % path.name
        assert "setTimeout(revealBody, 1200)" in html, "%s 缺少超时兜底" % path.name
        assert "revealBody();" in html.replace("setTimeout(revealBody, 1200)", ""), \
            "%s 判定完成后应主动显示" % path.name


def test_role_mapping_reverse():
    """反向注入：破坏任一关键判断，路由自检必须变红。"""
    cfg = _cfg()
    broken_cfg = cfg.replace("? 'admin.html' : 'index.html'", "? 'index.html' : 'admin.html'", 1)
    assert broken_cfg != cfg, "注入应改变内容"
    assert "'admin.html' : 'index.html'" not in broken_cfg, "映射被破坏后断言应失效"

    admin = _html(ADMIN)
    broken_admin = admin.replace("isOpsRole(meRole)", "true", 1)
    assert broken_admin != admin, "注入应改变内容"
    assert "isOpsRole(meRole)" not in broken_admin, "门槛被破坏后断言应失效"


def test_entrypoint_preserves_role_mapping():
    """容器 entrypoint 注入变量时不得整文件重写 config.js，否则抹掉登录跳转函数。"""
    entry = (FRONTEND / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "cat >" not in entry, "entrypoint 不得整文件重写 config.js（会抹掉 homeForRole/isOpsRole）"
    assert "while IFS= read -r line" in entry, "entrypoint 应逐行处理以保留角色映射函数"
    assert 'case "$line" in' in entry, "entrypoint 应仅替换变量行，保留其余内容"
    assert "mv " in entry, "entrypoint 应原子替换配置文件"
    for var in ("__API_BASE__", "__TMAP_KEY__", "__WS_BASE__"):
        assert var in entry, "entrypoint 未注入 %s" % var


def test_entrypoint_reverse():
    """反向注入：entrypoint 退回整文件重写时，守护断言必须变红。"""
    entry = (FRONTEND / "docker-entrypoint.sh").read_text(encoding="utf-8")
    broken = entry.replace("while IFS= read -r line", "cat > /usr/share/nginx/html/config.js <<EOF", 1)
    assert broken != entry, "注入应改变 entrypoint"
    assert "cat >" in broken and "while IFS= read -r line" not in broken
    # 守护断言在注入后的脚本上应失效
    assert not ("cat >" not in broken and "while IFS= read -r line" in broken)
