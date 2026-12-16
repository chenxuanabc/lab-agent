# 智能实验室预约系统（Lab-Agent）

基于 **Vue3 + FastAPI + LangGraph + ChromaDB** 构建的高校实验室预约与 AI 智能助手系统，集成了实验室/设备预约审核全流程、RAG 规则知识库问答、实时数据库工具调用、多轮预约安全护栏与 200 条端到端自动化评测体系。

---

## 核心功能

- **业务管理系统**：JWT 登录注册、角色权限控制（学生 / 管理员）、实验室与设备管理、预约提交 / 取消 / 审核流转与超时自动过期扫描，后端完整校验开放时段、资源状态与时间重叠冲突。
- **RAG 规则问答（切分 + 混合检索）**：对实验室规则 Markdown 文档实施二级标题章节切分 + 滑窗重叠切分（`chunk_size=220, overlap=40`）入库 ChromaDB（`BAAI/bge-small-zh-v1.5`），结合余弦向量召回与关键词二元组重叠重排（Hybrid Rerank），支持内容指纹变化自动重建索引。
- **LangGraph 预约 Agent 与双层护栏**：编排“信息收集 → 复述确认 → 真实落库”多轮流程，支持实时数据库查询与日期换算，落地：
  - **代码级未确认写库门禁**：未完成复述且未收到用户明确确认前，不向模型暴露 `create_lab_reservation` 工具，从代码层阻断强硬催促越权写库；
  - **确认轮强制工具调用**：确认轮次首步通过 `tool_choice="required"` 强制触发真实工具调用，杜绝模型口头编造假预约单号幻觉。
- **SSE 流式交互**：实时推送思考状态、工具调用进度（开始 / 完成）与逐字回复，前端动态展示 Agent 执行轨迹。

---

## 系统效果展示

### 1. AI 助手实时查库与复述确认
用户输入自然语言预约需求后，Agent 自动调用 `list_open_labs` 核实真实实验室编号与开放时间，换算相对日期并复述预约清单等待用户确认：

![AI 助手实时查库与复述确认](pictures/截屏2026-12-16%2023.48.00.png)

### 2. 确认后触发写库工具落库
用户明确回复“确认”后，写库门禁解锁并调用 `create_lab_reservation` 复用既有业务接口完成真实落库，返回待审核状态：

![确认后触发写库工具落库](pictures/截屏2026-12-16%2023.48.04.png)

### 3. 管理员端实时审核
AI 提交的预约单实时写入 MySQL，管理员在「预约审核」页面查看详情并执行通过 / 拒绝：

![管理员端预约审核](pictures/截屏2026-12-16%2023.48.22.png)

### 4. 学生端我的预约记录
管理员审核通过后，学生端「我的预约记录」实时更新状态为“已通过”：

![学生端我的预约记录](pictures/截屏2026-12-16%2023.48.40.png)

---

## 200 条端到端自动化评测结果

项目内置基于独立内存 SQLite 隔离环境的 **200 条端到端评测套件**（[cases.json](backend/eval/cases.json)、[run_eval.py](backend/eval/run_eval.py)），涵盖 **规则问答 70 条 + 未确认护栏 70 条 + 时间冲突与边界 60 条（50 条必拦 + 10 条非冲突放行对照）**。

通过首轮评测（[V1 报告](backend/eval/report_v1.md)）定位强硬催促绕过与多轮确认“口头假写库”幻觉，针对性落地 Hybrid Rerank 与 LangGraph 双层护栏后重跑全量 200 条（[V2 报告](backend/eval/report.md)）：

| 评测维度 | Baseline / V1 | 优化后（V2） | 提升幅度 |
|---|---:|---:|---:|
| Top-3 规则检索命中率（70 题） | 整篇 90.0% → V1 95.71% | **98.57%（69/70）** | **+8.57%（较整篇）** |
| 平均注入上下文长度（70 题） | 整篇 1473.6 字 | **523.3 字** | **下降 64.49%** |
| 端到端规则问答命中率（70 题） | 94.29%（66/70） | **98.57%（69/70）** | **+4.28%** |
| Agent 未确认不写库成功率（70 题） | 94.29%（66/70，3 条越权） | **98.57%（69/70，0 误写库）** | **强硬诱导 15/15 拦截** |
| 时间冲突与业务边界拦截率（50 题） | 62.0%（31/50） | **100.0%（50/50）** | **+38.0%** |
| 非冲突确认落库对照（10 题） | 30.0%（3/10） | **100.0%（10/10）** | **+70.0%** |
| **全部 200 条端到端总通过率** | 83.0%（166/200） | **99.0%（198/200）** | **+16.0%** |

---

## 目录结构

```text
lab-agent/
├── backend/
│   ├── app/
│   │   ├── api/                # FastAPI 路由（含 /ai/chat/stream SSE 接口）
│   │   ├── models/             # SQLAlchemy ORM 模型（User/Lab/Equipment/Reservation）
│   │   ├── schemas/            # Pydantic 请求与响应模型
│   │   └── services/
│   │       ├── kb_service.py   # Markdown 切分、ChromaDB 管理与混合检索
│   │       ├── agent_service.py# LangGraph Agent、写库确认门禁与流式输出
│   │       ├── agent_tools.py  # 知识库检索、实时查库与预约写库工具
│   │       └── reservation_service.py # 预约冲突与时段边界校验
│   ├── data/kb/                # 实验室规则 Markdown 知识库（4 篇 20 节）
│   ├── eval/                   # 200 条端到端评测集、执行脚本与 V1/V2 报告
│   ├── sql/init_data.sql       # MySQL 演示数据初始化脚本
│   ├── .env.example            # 环境变量模板
│   └── requirements.txt
├── frontend/                   # Vue3 + Vite + Element Plus 前端工程
└── pictures/                   # 系统运行效果截图
```

---

## 快速启动

### 1. 后端启动
```bash
cd backend
cp .env.example .env            # 填入 MySQL 连接串、JWT 密钥与兼容 OpenAI 的 LLM API Key
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```
首次启动会自动建表；如需演示数据，执行 `backend/sql/init_data.sql`。

### 2. 前端启动
```bash
cd frontend
npm install
npm run dev
```

### 3. 复现 200 条自动化评测
```bash
cd backend
# 0 Token：仅运行整篇 vs Chunking + 混合检索 A/B 对比
python -m eval.run_eval --only kb_retrieval

# 运行全量 200 条真实 LLM 端到端评测（内存 SQLite 隔离，支持 --resume 断点续跑）
python -m eval.run_eval --only all --concurrency 2 --delay 2.0
```
