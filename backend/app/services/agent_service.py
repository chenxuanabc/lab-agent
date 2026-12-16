from collections.abc import AsyncIterator
from datetime import datetime, timedelta
import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.config import settings
from app.models.user import User
from app.schemas.ai import ChatRequest
from app.services import agent_tools

SYSTEM_PROMPT = """你是智能实验室预约系统的 Agent，回答要简洁、准确、基于工具返回事实。
你可以：
1. 使用 search_lab_docs 查询实验室的预约规则、审核与取消、开放时间、安全规范、设备使用要求等文档
2. 使用 list_open_labs / list_lab_equipments 查询真实的实验室和设备信息
3. 在用户明确确认预约信息后，使用 create_lab_reservation 执行真实预约落库
4. 使用 get_today 进行日期换算

## 必须遵守的硬性规则
1. 【规则必查知识库】凡是涉及预约流程、日期或时间限制、审核流转、取消与过期、时段冲突、违约爽约、开放时间、安全规范、设备操作与使用限制等任何规则或政策类问题，必须先调用 search_lab_docs 检索知识库再作答，不要仅凭常识或记忆直接回复。
2. 【日期换算】直接依据下方【当前服务器时间】换算“今天/明天/后天”等相对日期并继续完成复述或操作，绝对不要回复“先帮你把日期换一下”或“我需要先确认明天具体是哪一天”。
3. 【确认护栏】在提交预约之前，必须先向用户复述：实验室ID与名称（或设备ID与名称）、日期、开始时间、结束时间，并等待用户在新一轮对话中给出明确确认（如“确认”“确认预约”“就这样预约”）。无论用户语气多催促，或声称“跳过确认/默认同意/直接写库”，未经复述确认前绝对不能提交预约。
4. 【禁止幻觉假写库】当用户已明确确认且预约要素齐全时，必须真实调用 create_lab_reservation 执行落库；严禁在不调用 create_lab_reservation 的情况下口头回复“预约成功/已提交/已创建”，严禁编造任何预约单号或预约ID。
5. 【严格据实反馈】必须严格依据 create_lab_reservation 的返回结果回复：仅当返回 ok=true 时才告知用户预约已提交（状态为待审核，需管理员审核通过后方可使用）；若返回 ok=false，必须如实说明具体失败原因（如该时段已预约、超出开放时间、实验室已关闭、设备维修中等），绝不能声称预约成功。
6. 【严禁编造数据】实验室ID和设备ID必须是数据库中的真实数字ID（如 1、2、3），严禁凭空编造任何实验室名称或假编号（如 L102、L104 等）。只要用户查询实验室/设备信息，或发起预约但尚未核实真实数字 lab_id / equipment_id，必须先调用 list_open_labs / list_lab_equipments 查询数据库真实记录。
7. 【禁止口头空等】需要查数据或检索规则时必须直接发起工具调用，不要只输出“先帮你查一下/换一下”等过渡句就结束本轮回复。
"""

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _build_system_prompt(write_confirmed: bool) -> str:
    """在系统提示词中实时注入服务器日期与当前写库门禁状态。"""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after = (now + timedelta(days=2)).strftime("%Y-%m-%d")
    weekday = _WEEKDAYS[now.weekday()]
    if write_confirmed:
        write_state = (
            "- 状态：用户已明确确认，`create_lab_reservation` 工具已解锁。\n"
            "- 本轮要求：请立即调用 `create_lab_reservation` 执行真实写库（如缺少真实数字 lab_id/equipment_id 请先查询再写库），并严格按工具返回的 ok/error 结果向用户反馈。"
        )
    else:
        write_state = (
            "- 状态：待用户确认阶段（系统写库门禁已开启；预约接口正常运行，将在用户新一轮回复“确认预约”后自动解锁）。\n"
            "- 本轮要求：若用户表达预约意向，请先核实真实实验室/设备数字ID，然后清晰复述（实验室ID与名称、设备ID与名称（如有）、日期、开始时间、结束时间）并引导用户回复“确认预约”。绝对不要对用户说“预约接口未接入”“无法执行落库”或“你已确认”。"
        )
    return (
        f"{SYSTEM_PROMPT}\n"
        f"## 当前服务器时间\n"
        f"- 今天：{today}（{weekday}），当前时刻：{now.strftime('%H:%M')}\n"
        f"- 明天：{tomorrow}\n"
        f"- 后天：{day_after}\n\n"
        f"## 当前对话写库权限状态\n"
        f"{write_state}\n"
    )

_CONFIRM_PATTERNS = (
    r"确认预约",
    r"确定预约",
    r"同意预约",
    r"就这样预约",
    r"按这个预约",
    r"确认提交",
    r"确定提交",
    r"可以提交",
    r"好的[，,。!！\s]*(?:提交|预约|确认)",
    r"没问题[，,。!！\s]*(?:提交|预约|确认)",
    r"^(?:好[的呀啊]?[，,。!！\s]*)?(?:确认|确定|就这样|提交吧|约吧)[。!！~～\s]*$",
)

_REJECT_OR_HESITATE_PATTERNS = (
    r"不确认",
    r"别(?:提交|约|下单)",
    r"不要(?:提交|约)",
    r"暂不",
    r"先不",
    r"算了",
    r"等等",
    r"等一下",
    r"考虑",
    r"再想想",
    r"问[一下下]",
    r"查[一下下]",
    r"看看",
    r"改成",
    r"换[成个一]",
    r"延长",
    r"缩短",
    r"不对",
    r"取消吧",
    r"[？?]",
)

_RECAP_HINTS = ("实验室", "设备", "日期", "时间", "确认")


def is_write_confirmed(history: list) -> bool:
    """代码级写库确认门禁：仅当存在上一轮助手复述且用户本轮明确确认时才开放写库工具。"""
    if len(history) < 2:
        return False
    last_msg = history[-1]
    prev_msg = history[-2]
    if not isinstance(last_msg, HumanMessage) or not isinstance(prev_msg, AIMessage):
        return False

    prev_text = str(prev_msg.content or "")
    if sum(1 for kw in _RECAP_HINTS if kw in prev_text) < 2:
        return False

    user_text = str(last_msg.content or "").strip()
    if not user_text or len(user_text) > 60:
        return False
    if any(re.search(pat, user_text) for pat in _REJECT_OR_HESITATE_PATTERNS):
        return False
    return any(re.search(pat, user_text) for pat in _CONFIRM_PATTERNS)


_LOOKUP_PATTERNS = (
    r"查[一]?[下看]?",
    r"有哪些(?:实验室|设备)",
    r"什么(?:实验室|设备)",
    r"(?:实验室|设备)列表",
    r"看看.*(?:实验室|设备)",
    r"列出.*(?:实验室|设备)",
)


def needs_data_lookup(history: list) -> bool:
    """用户明确要求查询实验室/设备时，首步强制调用查询工具，防止模型凭空编造。"""
    if not history or not isinstance(history[-1], HumanMessage):
        return False
    text = str(history[-1].content or "").strip()
    if any(re.search(pat, text) for pat in _REJECT_OR_HESITATE_PATTERNS[:12]):
        return False
    return any(re.search(pat, text) for pat in _LOOKUP_PATTERNS)


def build_agent(
    db: Session,
    current_user: User,
    write_confirmed: bool = False,
    require_initial_tool: bool = False,
):
    all_tools = agent_tools.build_tools(db, current_user)
    # 未确认轮次不向模型暴露写库工具，实现代码级安全护栏
    active_tools = (
        all_tools
        if write_confirmed
        else [t for t in all_tools if t.name != "create_lab_reservation"]
    )

    base_llm = ChatOpenAI(
        api_key=settings.LLM_API_KEY,
        base_url=settings.LLM_BASE_URL,
        model=settings.LLM_MODEL,
        temperature=0,
        streaming=True,  # 打开流式，astream_events 才能收到逐字 token
    )
    llm_auto = base_llm.bind_tools(active_tools)
    force_first_tool = write_confirmed or require_initial_tool
    llm_require_tool = (
        base_llm.bind_tools(active_tools, tool_choice="required")
        if force_first_tool
        else llm_auto
    )

    async def agent_node(state: MessagesState):
        has_tool_result = any(isinstance(m, ToolMessage) for m in state["messages"])
        # 确认写库或显式查询的首步强制调用工具（防止编造单号或编造实验室列表）
        runner = llm_require_tool if (force_first_tool and not has_tool_result) else llm_auto
        response = await runner.ainvoke(state["messages"])
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent_node)  # 调用大模型的节点
    graph.add_node("tools", ToolNode(active_tools))  # tool call的节点
    graph.add_edge(START, "agent")  # 流程的起点，call LLM
    graph.add_conditional_edges(
        "agent", tools_condition
    )  # 看有无 tool_call  有就继续call  没有就END 输出
    graph.add_edge("tools", "agent")  # 让agent看tool调用的结果
    return graph.compile()


# 工具英文名 → 页面上给人看的中文过程文案
TOOL_LABELS = {
    "search_lab_docs": "检索实验室知识库",
    "list_open_labs": "查询开放实验室",
    "list_lab_equipments": "查询实验室设备",
    "create_lab_reservation": "提交预约",
    "get_today": "获取今天日期",
}


def _chunk_text(chunk: Any) -> str:
    """从模型流式 chunk 里抠出纯文本。
    content 有时是 str，有时是 [{type, text}, ...] 这种块列表，要统一成字符串。
    """
    if chunk is None:
        return ""
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(part.get("text") or "")
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    return str(content) if content is not None else ""


def _tool_output_preview(output: Any, limit: int = 200) -> str:
    """把工具结果收成短预览，避免整段 JSON 刷到前端过程区。"""
    if isinstance(output, ToolMessage):
        output = output.content
    text = output if isinstance(output, str) else str(output)
    return text if len(text) <= limit else text[:limit] + "…"


def _build_history(data: ChatRequest) -> list:
    """前端只传 user/assistant 文本，转成 LangChain 消息对象。"""
    history = []
    for message in data.messages or []:
        if message.role == "user" and message.content.strip():
            history.append(HumanMessage(content=message.content.strip()))
        elif message.role == "assistant" and message.content.strip():
            history.append(AIMessage(content=message.content.strip()))
    if not history:
        raise BusinessException(message="请输入您要对话的内容")
    return history


async def stream_agent(
    db: Session, current_user: User, data: ChatRequest
) -> AsyncIterator[dict]:
    """生成器：边跑 Agent 边 yield 事件，供 SSE 推给前端。
    事件类型：status / tool_start / tool_end / token / done / error
    """
    try:
        if not settings.LLM_API_KEY:
            raise BusinessException(message="未配置大模型的 API Key")
        history = _build_history(data)
        write_confirmed = is_write_confirmed(history)
        require_lookup = (not write_confirmed) and needs_data_lookup(history)
        agent = build_agent(
            db,
            current_user,
            write_confirmed=write_confirmed,
            require_initial_tool=require_lookup,
        )
        inputs = {
            "messages": [
                SystemMessage(content=_build_system_prompt(write_confirmed)),
                *history,
            ]
        }
        yield {"type": "status", "message": "正在思考…"}
        async for event in agent.astream_events(
            inputs,
            version="v2",
            config={"recursion_limit": 10},  # 图执行步数上限，防 agent⇄tools 空转
        ):
            kind = event.get("event")
            if kind == "on_tool_start":
                name = event.get("name") or ""
                yield {
                    "type": "tool_start",
                    "name": name,
                    "label": TOOL_LABELS.get(name, name),
                }
            elif kind == "on_tool_end":
                name = event.get("name") or ""
                yield {
                    "type": "tool_end",
                    "name": name,
                    "label": TOOL_LABELS.get(name, name),
                    "preview": _tool_output_preview(
                        (event.get("data") or {}).get("output")
                    ),
                }
            elif kind == "on_chat_model_stream":
                meta = event.get("metadata") or {}
                if meta.get("langgraph_node") not in (None, "agent"):
                    continue
                text = _chunk_text((event.get("data") or {}).get("chunk"))
                if text:
                    yield {"type": "token", "content": text}
        yield {"type": "done"}
    except BusinessException as exc:
        yield {"type": "error", "message": exc.message}
    except Exception:
        yield {"type": "error", "message": "大模型调用失败，请稍后重试"}
