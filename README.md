# 民宿房源智能推荐系统（MVP）

一个可运行的民宿推荐 MVP：用户填写偏好 → 系统给出带理由的推荐 → 用户反馈沉淀到数据库。

## 功能

- **偏好问卷**：目的地、预算区间、入住人数、风格标签
- **智能推荐**：基于内容匹配 + 规则加权（标签、目的地、价格、评分、人数），输出可解释的推荐理由
- **房源浏览**：卡片列表、房源详情
- **反馈闭环**：收藏 / 跳过 / 不喜欢写入 SQLite，仅影响当前用户的推荐排序
- **用户隔离**：前端生成持久用户标识，反馈按用户存储，不同用户互不干扰
- **种子数据**：40 条房源，覆盖 10 个目的地、20 个风格标签

## 技术栈

- 后端：Python 3.13 + FastAPI + SQLite
- 前端：原生 HTML/CSS/JS 单页（零构建、零外部依赖）
- 测试：pytest + FastAPI TestClient

## 启动

```bash
# 1. 安装依赖（使用隔离 venv）
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt

# 2. 启动服务
uvicorn app.main:app --reload --port 8000

# 3. 浏览器打开
http://localhost:8000
```

接口文档：http://localhost:8000/docs

## 测试

```bash
pytest tests/ -q
```

当前共 42 项测试，覆盖数据模型、推荐算法、API 接口、用户隔离、前端自检。

## API 一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查 |
| GET | `/api/listings` | 房源列表（支持 `destination`、`tag` 筛选） |
| GET | `/api/listings/{id}` | 房源详情 |
| GET | `/api/tags` | 标签词表 |
| GET | `/api/destinations` | 目的地列表 |
| POST | `/api/recommend` | 获取推荐 |
| POST | `/api/feedback` | 记录反馈 |
| GET | `/api/feedback` | 查看反馈（调试） |

## 推荐算法

总分 100，由五个维度加权组成：

| 维度 | 权重 | 说明 |
|------|------|------|
| 目的地匹配 | 30 | 房源所在城市与偏好目的地一致 |
| 标签匹配 | 30 | 房源标签与偏好标签的交集比例 |
| 价格匹配 | 20 | 预算内满分，超预算按比例衰减 |
| 评分 | 10 | 房源评分 / 5 × 10 |
| 人数适配 | 10 | 房源可住人数满足需求 |

反馈调整：收藏 +10、跳过 -5、不喜欢 -30。

## MVP 范围之外

预订与支付、即时通讯、地图找房、深度学习模型、多端 App、用户注册登录（当前为游客模式）。

## 提交历史

每个功能模块独立 commit，且配套测试。详见 `git log`。
