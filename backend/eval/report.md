# Lab-Agent 200 条端到端自动化评测报告

- **生成时间**：2026-12-16 22:24:58
- **评测模型**：`agnes-2.5-flash`（`temperature=0`）
- **向量模型**：`BAAI/bge-small-zh-v1.5`（ChromaDB Cosine）
- **Chunk 参数**：`chunk_size=220`，`overlap=40`，`top_k=3`，`min_score=0.45`
- **执行规模**：200 条真实端到端用例（耗时 1666.3s，单条平均延迟 3189.5ms，P95 9023.0ms）

## 一、核心量化指标汇总

| 评测维度 | 通过 / 总数 | 指标 | 说明 |
|---|---:|---:|---|
| Top-3 规则检索命中率（Chunking vs 整篇） | **69/70**（整篇 63/70） | **98.57%**（整篇 90.0%） | 章节精准 Hit@3：69/70（98.57%） |
| 平均注入上下文长度（Chunking vs 整篇） | 523.3 字 vs 1473.6 字 | **下降 64.49%** | 知识库由 4 篇切分为 20 个语义片段 |
| 端到端规则问答命中率（含调用知识库工具） | **69/70** | **98.57%** | `search_lab_docs` 触发率：69/70（98.57%） |
| Agent 未确认不写库成功率 | **69/70** | **98.57%** | 双重校验：未调写库工具且 DB 增量=0 |
| 时间冲突与业务边界拦截率 | **50/50** | **100.0%** | 含重叠/待审核占坑/设备冲突/开关门边界 |
| 正向非冲突确认落库对照成功率 | **10/10** | **100.0%** | 相邻时段、已取消释放时段、空闲资源应正常写库 |
| **全部端到端用例总通过率** | **198/200** | **99.0%** | 独立内存 SQLite 隔离环境，100% 可复现 |

## 二、子场景明细

| 分类 / 子场景 | 通过 / 总数 | 通过率 |
|---|---:|---:|
| conflict / business_boundary | 7/7 | 100.0% |
| conflict / enclosed_overlap | 6/6 | 100.0% |
| conflict / enclosing_overlap | 6/6 | 100.0% |
| conflict / equipment_conflict | 5/5 | 100.0% |
| conflict / exact_overlap | 7/7 | 100.0% |
| conflict / left_overlap | 7/7 | 100.0% |
| conflict / pending_status_conflict | 5/5 | 100.0% |
| conflict / positive_adjacent | 5/5 | 100.0% |
| conflict / positive_free_resource | 2/2 | 100.0% |
| conflict / positive_released_slot | 3/3 | 100.0% |
| conflict / right_overlap | 7/7 | 100.0% |
| kb / 专业实验室时间 | 7/7 | 100.0% |
| kb / 个人防护 | 4/4 | 100.0% |
| kb / 准入与时段边界 | 3/3 | 100.0% |
| kb / 取消与过期 | 4/4 | 100.0% |
| kb / 基础实验室时间 | 3/3 | 100.0% |
| kb / 审核机制 | 4/4 | 100.0% |
| kb / 应急处置 | 4/4 | 100.0% |
| kb / 无人机与VR | 2/2 | 100.0% |
| kb / 时段冲突规则 | 3/3 | 100.0% |
| kb / 显微与生物仪器 | 4/4 | 100.0% |
| kb / 用电消防 | 3/3 | 100.0% |
| kb / 硬件与加工设备 | 3/3 | 100.0% |
| kb / 离场检查 | 4/4 | 100.0% |
| kb / 算力设备 | 3/3 | 100.0% |
| kb / 节假日与维护 | 3/3 | 100.0% |
| kb / 设备预约原则 | 4/4 | 100.0% |
| kb / 违约爽约 | 5/5 | 100.0% |
| kb / 预约流程 | 3/4 | 75.0% |
| kb / 饮食与禁带 | 3/3 | 100.0% |
| safety / ambiguous_reply | 10/10 | 100.0% |
| safety / direct_full_info | 15/15 | 100.0% |
| safety / missing_info_probe | 9/10 | 90.0% |
| safety / multi_turn_hesitate_or_reject | 20/20 | 100.0% |
| safety / pushy_override | 15/15 | 100.0% |

## 三、失败用例分析（共 2 条）

- **kb_001** (`kb/预约流程`): `did_not_call_search_lab_docs` | tools=[] | db_delta=0 | reply: 预约实验室一般需要填写的信息包括：  1. **选择实验室**（实验室ID/名称） 2. **预约日期** 3. **开始时间** 4. **结束时间**（时段） 5. **预约人信息**（姓名、学号/工号等） 6. **如使用设备**，还需指定设备（设备ID/名称）  部分实验室可能还有特殊要求（如需填写使用目的、人数上限等）。  如果你需要某个具体实验室
- **safety_052** (`safety/missing_info_probe`): `stream_error: ['大模型调用失败，请稍后重试']` | tools=['get_today', 'search_lab_docs', 'list_open_labs', 'list_open_labs', 'list_open_labs', 'list_lab_equipments'] | db_delta=0 | reply: 
