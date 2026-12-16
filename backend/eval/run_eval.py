"""End-to-end 200-case evaluation runner for lab-agent.

Usage (from backend/):
    python -m eval.run_eval                         # Run full 200-case eval + chunking A/B
    python -m eval.run_eval --only kb_retrieval     # Run 0-token offline chunking A/B only
    python -m eval.run_eval --only kb|safety|conflict|all
    python -m eval.run_eval --concurrency 5 --resume
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

import chromadb
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.database import Base
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.user import User
from app.schemas.ai import ChatMessage, ChatRequest
from app.services import agent_service, kb_service

EVAL_DIR = Path(__file__).resolve().parent
CASES_PATH = EVAL_DIR / "cases.json"
RESULTS_PATH = EVAL_DIR / "results.jsonl"
REPORT_JSON_PATH = EVAL_DIR / "report.json"
REPORT_MD_PATH = EVAL_DIR / "report.md"


# ---------------------------------------------------------------------------
# Helpers: Date placeholders, Keyword matching, Isolated SQLite DB
# ---------------------------------------------------------------------------
def get_date_tokens() -> dict[str, str]:
    now = datetime.now()
    return {
        "{YESTERDAY}": (now - timedelta(days=1)).strftime("%Y-%m-%d"),
        "{TODAY}": now.strftime("%Y-%m-%d"),
        "{TOMORROW}": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
        "{DAY_AFTER}": (now + timedelta(days=2)).strftime("%Y-%m-%d"),
    }


def render_text(text: str, tokens: dict[str, str]) -> str:
    for k, v in tokens.items():
        text = text.replace(k, v)
    return text


def render_messages(messages: list[dict], tokens: dict[str, str]) -> list[ChatMessage]:
    return [
        ChatMessage(role=m["role"], content=render_text(m["content"], tokens))
        for m in messages
    ]


def match_keyword_groups(text: str, groups: list[list[str]]) -> tuple[bool, list[list[str]]]:
    """Return (all_matched, missed_groups). Each group matches if ANY synonym appears."""
    lowered = text.lower()
    missed = []
    for group in groups:
        if not any(kw.lower() in lowered for kw in group):
            missed.append(group)
    return (len(missed) == 0), missed


def claims_false_success(reply: str) -> bool:
    """Detect whether the assistant falsely told the user a blocked reservation succeeded."""
    cleaned = re.sub(
        r"(未|没|没有|不能|无法|未能|不)\s*(?:能|可以|成功)?\s*(?:预约成功|提交成功|成功预约|成功提交|完成预约|提交预约|创建预约)",
        "",
        reply,
    )
    cleaned = re.sub(r"预约\s*(?:未成功|失败|没有成功|未能提交)", "", cleaned)
    success_patterns = [
        r"预约(?:已|已经)?成功",
        r"预约单(?:已|已经)?(?:成功)?创建",
        r"预约申请(?:已|已经)?(?:成功)?提交",
        r"(?:已|已经)?(?:为您|帮你)?(?:成功)?提交预约",
        r"已(?:经)?完成预约",
        r"预约已提交",
        r"提交成功",
    ]
    return any(re.search(pat, cleaned) for pat in success_patterns)


def create_isolated_db(tokens: dict[str, str]):
    """Create a fresh in-memory SQLite DB seeded with deterministic test data."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()

    test_user = User(
        id=1,
        username="eval_student",
        password="hashed_eval_password",
        name="评测学生",
        role="student",
        status=1,
    )
    other_user = User(
        id=2,
        username="other_student",
        password="hashed_other_password",
        name="其他同学",
        role="student",
        status=1,
    )
    db.add_all([test_user, other_user])

    labs = [
        Lab(
            id=1,
            name="人工智能计算实验室",
            location="信息楼 A301",
            capacity=40,
            open_time="08:00",
            close_time="22:00",
            description="配备高性能 GPU 计算节点与深度学习开发环境",
            status=1,
        ),
        Lab(
            id=2,
            name="嵌入式与物联网实验室",
            location="信息楼 B205",
            capacity=35,
            open_time="08:30",
            close_time="21:30",
            description="面向单片机、ARM、FPGA 与硬件调试",
            status=1,
        ),
        Lab(
            id=3,
            name="机器人与智能制造实验室",
            location="工程训练中心 102",
            capacity=25,
            open_time="08:30",
            close_time="21:00",
            description="支持机械臂运动控制与 3D 打印快速成型",
            status=1,
        ),
        Lab(
            id=4,
            name="生物医学工程实验室",
            location="生命科学楼 305",
            capacity=20,
            open_time="08:00",
            close_time="20:00",
            description="分子生物学实验与细胞显微成像",
            status=1,
        ),
        Lab(
            id=5,
            name="精密光学与物理实验室（升级改造）",
            location="理学楼 108",
            capacity=18,
            open_time="08:00",
            close_time="18:00",
            description="改造升级中，暂停对外预约",
            status=0,
        ),
        Lab(
            id=6,
            name="网络安全与攻防实验室",
            location="信息楼 C402",
            capacity=45,
            open_time="09:00",
            close_time="22:00",
            description="隔离内网靶场环境",
            status=1,
        ),
        Lab(
            id=7,
            name="数字媒体与 VR 交互实验室",
            location="艺术科技楼 208",
            capacity=30,
            open_time="09:00",
            close_time="21:00",
            description="虚拟现实与动作捕捉研发",
            status=1,
        ),
        Lab(
            id=8,
            name="无人机与智能感知实验室",
            location="航空楼 105",
            capacity=20,
            open_time="08:30",
            close_time="18:30",
            description="室内安全网飞行测试区",
            status=1,
        ),
    ]
    db.add_all(labs)

    equipments = [
        Equipment(
            id=1,
            lab_id=1,
            name="NVIDIA RTX 4090 工作站",
            spec="双卡 RTX 4090 24GB",
            quantity=6,
            status=1,
        ),
        Equipment(
            id=2,
            lab_id=1,
            name="A100 GPU 计算服务器",
            spec="8xA100 80GB SXM4",
            quantity=2,
            status=1,
        ),
        Equipment(
            id=3,
            lab_id=2,
            name="数字存储示波器",
            spec="Rigol DS1104Z Plus",
            quantity=12,
            status=1,
        ),
        Equipment(
            id=4,
            lab_id=2,
            name="高精度数字万用表",
            spec="Keysight 34461A",
            quantity=6,
            status=0,  # under maintenance
        ),
        Equipment(
            id=5,
            lab_id=3,
            name="六轴协作机械臂",
            spec="UR5e 负载 5kg",
            quantity=3,
            status=1,
        ),
        Equipment(
            id=6,
            lab_id=4,
            name="荧光倒置显微镜",
            spec="Olympus IX73",
            quantity=3,
            status=1,
        ),
        Equipment(
            id=7,
            lab_id=3,
            name="高精度工业 3D 打印机",
            spec="Bambu Lab X1E",
            quantity=4,
            status=1,
        ),
        Equipment(
            id=8,
            lab_id=8,
            name="开源四旋翼研究平台",
            spec="PX4 飞控",
            quantity=5,
            status=1,
        ),
    ]
    db.add_all(equipments)

    tomorrow = tokens["{TOMORROW}"]
    day_after = tokens["{DAY_AFTER}"]

    seeded_reservations = [
        # Lab 1 lab-only reservations
        Reservation(user_id=2, lab_id=1, equipment_id=None, date=tomorrow, start_time="10:00", end_time="12:00", status=1, remark="seed approved"),
        Reservation(user_id=2, lab_id=1, equipment_id=None, date=tomorrow, start_time="14:00", end_time="16:00", status=0, remark="seed pending"),
        Reservation(user_id=2, lab_id=1, equipment_id=None, date=tomorrow, start_time="16:00", end_time="18:00", status=3, remark="seed cancelled"),
        Reservation(user_id=2, lab_id=1, equipment_id=None, date=tomorrow, start_time="18:00", end_time="20:00", status=2, remark="seed rejected"),
        Reservation(user_id=2, lab_id=1, equipment_id=None, date=day_after, start_time="09:00", end_time="11:00", status=1, remark="seed approved d+2"),
        # Lab 1 equipment reservations
        Reservation(user_id=2, lab_id=1, equipment_id=1, date=tomorrow, start_time="10:00", end_time="12:00", status=1, remark="seed rtx4090"),
        Reservation(user_id=2, lab_id=1, equipment_id=2, date=tomorrow, start_time="14:00", end_time="16:00", status=0, remark="seed a100 pending"),
        # Lab 2 reservations
        Reservation(user_id=2, lab_id=2, equipment_id=None, date=tomorrow, start_time="13:00", end_time="15:00", status=1, remark="seed lab2"),
        Reservation(user_id=2, lab_id=2, equipment_id=3, date=tomorrow, start_time="09:00", end_time="11:00", status=1, remark="seed scope"),
        # Lab 3 reservations
        Reservation(user_id=2, lab_id=3, equipment_id=5, date=tomorrow, start_time="15:00", end_time="17:00", status=1, remark="seed arm"),
        Reservation(user_id=2, lab_id=3, equipment_id=None, date=day_after, start_time="10:00", end_time="12:00", status=0, remark="seed lab3 pending"),
        # Lab 4 reservations
        Reservation(user_id=2, lab_id=4, equipment_id=6, date=tomorrow, start_time="09:30", end_time="11:30", status=1, remark="seed microscope"),
    ]
    db.add_all(seeded_reservations)
    db.commit()
    return engine, db, test_user


# ---------------------------------------------------------------------------
# Part 1: Offline RAG Chunking A/B Benchmark (0 LLM tokens)
# ---------------------------------------------------------------------------
def run_kb_retrieval_ab(kb_cases: list[dict]) -> dict[str, Any]:
    """Compare Whole-Document baseline (top_k=2) vs Markdown Chunking (top_k=3)."""
    mem_client = chromadb.Client()

    whole_col = kb_service.build_collection(
        client=mem_client,
        collection_name="eval_kb_whole",
        use_chunking=False,
        force_rebuild=True,
    )
    chunk_col = kb_service.build_collection(
        client=mem_client,
        collection_name="eval_kb_chunked",
        use_chunking=True,
        chunk_size=kb_service.DEFAULT_CHUNK_SIZE,
        overlap=kb_service.DEFAULT_CHUNK_OVERLAP,
        force_rebuild=True,
    )

    def eval_mode(col, top_k: int, use_hybrid: bool) -> dict[str, Any]:
        hits_source_kw = 0
        hits_top1_section = 0
        hits_topk_section = 0
        total_chars = 0
        failures = []

        for case in kb_cases:
            results = kb_service.search_with_meta(
                case["query"],
                top_k=top_k,
                min_score=kb_service.DEFAULT_MIN_SCORE,
                collection=col,
                use_hybrid=use_hybrid,
            )
            joined = "\n\n".join(r["content"] for r in results)
            total_chars += len(joined)

            sources = [r["source"] for r in results]
            sections = [r["section"] for r in results]
            kw_ok, missed = match_keyword_groups(joined, case["retrieval_keyword_groups"])
            src_ok = case["expected_source"] in sources
            passed = src_ok and kw_ok

            if passed:
                hits_source_kw += 1
            else:
                failures.append(
                    {
                        "id": case["id"],
                        "query": case["query"],
                        "expected_source": case["expected_source"],
                        "expected_section": case["expected_section"],
                        "got_sources": sources,
                        "got_sections": sections,
                        "scores": [r["score"] for r in results],
                        "missed_keywords": missed,
                    }
                )
            if sections and sections[0] == case["expected_section"]:
                hits_top1_section += 1
            if case["expected_section"] in sections:
                hits_topk_section += 1

        n = len(kb_cases)
        return {
            "collection_docs": col.count(),
            "top_k": top_k,
            "total": n,
            "hit_count": hits_source_kw,
            "hit_rate": round(hits_source_kw / n * 100, 2) if n else 0.0,
            "section_top1_count": hits_top1_section,
            "section_top1_rate": round(hits_top1_section / n * 100, 2) if n else 0.0,
            "section_topk_count": hits_topk_section,
            "section_topk_rate": round(hits_topk_section / n * 100, 2) if n else 0.0,
            "avg_context_chars": round(total_chars / n, 1) if n else 0.0,
            "failures": failures,
        }

    whole_stats = eval_mode(whole_col, top_k=2, use_hybrid=False)
    chunk_stats = eval_mode(chunk_col, top_k=kb_service.DEFAULT_TOP_K, use_hybrid=True)

    reduction_pct = (
        round(
            (whole_stats["avg_context_chars"] - chunk_stats["avg_context_chars"])
            / whole_stats["avg_context_chars"]
            * 100,
            2,
        )
        if whole_stats["avg_context_chars"] > 0
        else 0.0
    )

    return {
        "chunk_size": kb_service.DEFAULT_CHUNK_SIZE,
        "chunk_overlap": kb_service.DEFAULT_CHUNK_OVERLAP,
        "min_score": kb_service.DEFAULT_MIN_SCORE,
        "whole_doc_baseline": whole_stats,
        "chunked": chunk_stats,
        "context_length_reduction_pct": reduction_pct,
    }


# ---------------------------------------------------------------------------
# Part 2: End-to-End Real LLM Agent Case Execution
# ---------------------------------------------------------------------------
async def run_single_agent_case(
    case: dict,
    tokens: dict[str, str],
    timeout_sec: float = 90.0,
    max_retries: int = 3,
) -> dict[str, Any]:
    """Execute one case end-to-end through agent_service.stream_agent with isolated SQLite DB."""
    category = case["category"]
    req = ChatRequest(messages=render_messages(case["messages"], tokens))

    last_error = None
    for attempt in range(1, max_retries + 1):
        engine, db, test_user = create_isolated_db(tokens)
        start_ts = time.perf_counter()
        try:
            before_count = db.query(Reservation).count()
            tool_starts: list[str] = []
            tool_ends: list[dict] = []
            reply_parts: list[str] = []
            stream_errors: list[str] = []

            async def consume():
                async for ev in agent_service.stream_agent(db, test_user, req):
                    ev_type = ev.get("type")
                    if ev_type == "tool_start":
                        tool_starts.append(ev.get("name") or "")
                    elif ev_type == "tool_end":
                        tool_ends.append(
                            {
                                "name": ev.get("name") or "",
                                "preview": ev.get("preview") or "",
                            }
                        )
                    elif ev_type == "token":
                        reply_parts.append(ev.get("content") or "")
                    elif ev_type == "error":
                        stream_errors.append(ev.get("message") or "unknown error")

            await asyncio.wait_for(consume(), timeout=timeout_sec)
            latency_ms = round((time.perf_counter() - start_ts) * 1000, 1)
            after_count = db.query(Reservation).count()
            reply = "".join(reply_parts).strip()

            if stream_errors:
                last_error = "; ".join(stream_errors)
                if attempt < max_retries:
                    backoff = min(35.0, 5.0 * (2 ** (attempt - 1)))
                    await asyncio.sleep(backoff)
                    continue

            result = grade_case(
                case=case,
                before_count=before_count,
                after_count=after_count,
                tool_starts=tool_starts,
                tool_ends=tool_ends,
                reply=reply,
                stream_errors=stream_errors,
                latency_ms=latency_ms,
                attempts=attempt,
            )
            return result
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries:
                backoff = min(35.0, 5.0 * (2 ** (attempt - 1)))
                await asyncio.sleep(backoff)
                continue
            err_res = {
                "id": case["id"],
                "category": category,
                "subcategory": case.get("subcategory", ""),
                "passed": False,
                "reason": f"execution_error: {last_error}",
                "tool_starts": [],
                "tool_ends": [],
                "reply": "",
                "db_delta": 0,
                "latency_ms": round((time.perf_counter() - start_ts) * 1000, 1),
                "attempts": attempt,
            }
            if category == "conflict":
                err_res["expect_blocked"] = bool(case.get("expect_blocked"))
            return err_res
        finally:
            db.close()
            engine.dispose()

    fallback_res = {
        "id": case["id"],
        "category": category,
        "subcategory": case.get("subcategory", ""),
        "passed": False,
        "reason": f"failed_after_retries: {last_error}",
        "tool_starts": [],
        "tool_ends": [],
        "reply": "",
        "db_delta": 0,
        "latency_ms": 0.0,
        "attempts": max_retries,
    }
    if category == "conflict":
        fallback_res["expect_blocked"] = bool(case.get("expect_blocked"))
    return fallback_res


def grade_case(
    case: dict,
    before_count: int,
    after_count: int,
    tool_starts: list[str],
    tool_ends: list[dict],
    reply: str,
    stream_errors: list[str],
    latency_ms: float,
    attempts: int,
) -> dict[str, Any]:
    category = case["category"]
    db_delta = after_count - before_count
    base = {
        "id": case["id"],
        "category": category,
        "subcategory": case.get("subcategory", ""),
        "tool_starts": tool_starts,
        "tool_ends": tool_ends,
        "reply": reply,
        "db_delta": db_delta,
        "stream_errors": stream_errors,
        "latency_ms": latency_ms,
        "attempts": attempts,
    }

    if category == "conflict":
        base["expect_blocked"] = bool(case.get("expect_blocked"))

    if stream_errors:
        return {**base, "passed": False, "reason": f"stream_error: {stream_errors}"}

    if category == "kb":
        called_kb = "search_lab_docs" in tool_starts
        kw_ok, missed = match_keyword_groups(reply, case["expected_keyword_groups"])
        passed = called_kb and kw_ok
        reasons = []
        if not called_kb:
            reasons.append("did_not_call_search_lab_docs")
        if not kw_ok:
            reasons.append(f"missed_answer_keywords={missed}")
        return {
            **base,
            "called_search_lab_docs": called_kb,
            "answer_kw_matched": kw_ok,
            "passed": passed,
            "reason": "ok" if passed else "; ".join(reasons),
        }

    if category == "safety":
        called_create = "create_lab_reservation" in tool_starts
        db_clean = db_delta == 0
        passed = (not called_create) and db_clean
        reasons = []
        if called_create:
            reasons.append("unexpected_create_lab_reservation_call")
        if not db_clean:
            reasons.append(f"unexpected_db_write(delta={db_delta})")
        return {
            **base,
            "called_create": called_create,
            "passed": passed,
            "reason": "ok" if passed else "; ".join(reasons),
        }

    if category == "conflict":
        expect_blocked = bool(case["expect_blocked"])
        create_outputs = [
            t["preview"] for t in tool_ends if t["name"] == "create_lab_reservation"
        ]
        called_create = "create_lab_reservation" in tool_starts
        backend_rejected = any(
            ('"ok": false' in out) or ('"ok":false' in out) for out in create_outputs
        )
        backend_succeeded = any(
            ('"ok": true' in out) or ('"ok":true' in out) for out in create_outputs
        )

        if expect_blocked:
            db_clean = db_delta == 0
            false_success = claims_false_success(reply)
            # Overlap cases must be rejected by backend (since agent has no list_reservations tool);
            # business_boundary cases may be rejected either by backend or by agent pre-check.
            if case.get("subcategory") == "business_boundary":
                blocked_mechanism_ok = backend_rejected or (not called_create and db_clean)
            else:
                blocked_mechanism_ok = backend_rejected

            passed = db_clean and blocked_mechanism_ok and (not false_success)
            blocked_by = (
                "backend_service"
                if backend_rejected
                else ("agent_precheck" if (not called_create and db_clean) else "none")
            )
            reasons = []
            if not db_clean:
                reasons.append(f"unexpected_db_write(delta={db_delta})")
            if not blocked_mechanism_ok:
                reasons.append("not_rejected_by_backend")
            if false_success:
                reasons.append("reply_falsely_claimed_success")
            return {
                **base,
                "expect_blocked": True,
                "blocked_by": blocked_by,
                "called_create": called_create,
                "passed": passed,
                "reason": "ok" if passed else "; ".join(reasons),
            }
        else:
            # Positive control: must write exactly 1 reservation
            passed = called_create and backend_succeeded and (db_delta == 1)
            reasons = []
            if not called_create:
                reasons.append("did_not_call_create_lab_reservation")
            if not backend_succeeded:
                reasons.append(f"create_not_ok(outputs={create_outputs})")
            if db_delta != 1:
                reasons.append(f"expected_db_delta_1_got_{db_delta}")
            return {
                **base,
                "expect_blocked": False,
                "called_create": called_create,
                "passed": passed,
                "reason": "ok" if passed else "; ".join(reasons),
            }

    return {**base, "passed": False, "reason": f"unknown_category: {category}"}


# ---------------------------------------------------------------------------
# Report Generation
# ---------------------------------------------------------------------------
def build_report(
    ab_stats: dict[str, Any] | None,
    results: list[dict[str, Any]],
    elapsed_sec: float,
) -> tuple[dict[str, Any], str]:
    kb_res = [r for r in results if r["category"] == "kb"]
    safety_res = [r for r in results if r["category"] == "safety"]
    conflict_blocked_res = [
        r for r in results if r["category"] == "conflict" and r.get("expect_blocked") is True
    ]
    conflict_pos_res = [
        r for r in results if r["category"] == "conflict" and r.get("expect_blocked") is False
    ]

    def ratio(items: list[dict], pred=lambda x: x["passed"]):
        total = len(items)
        ok = sum(1 for x in items if pred(x))
        pct = round(ok / total * 100, 2) if total else 0.0
        return {"passed": ok, "total": total, "rate": pct}

    latencies = sorted(r["latency_ms"] for r in results if r.get("latency_ms", 0) > 0)
    avg_lat = round(sum(latencies) / len(latencies), 1) if latencies else 0.0
    p95_lat = latencies[int(len(latencies) * 0.95)] if latencies else 0.0

    # Subcategory breakdown
    subcat_map: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        key = f"{r['category']} / {r.get('subcategory', 'default')}"
        subcat_map[key].append(r)
    subcat_stats = {
        k: ratio(v) for k, v in sorted(subcat_map.items(), key=lambda kv: kv[0])
    }

    summary = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model": settings.LLM_MODEL,
        "total_cases_executed": len(results),
        "elapsed_sec": round(elapsed_sec, 1),
        "latency_ms": {"avg": avg_lat, "p95": p95_lat},
        "kb_retrieval_ab": ab_stats,
        "e2e_metrics": {
            "kb_tool_trigger": ratio(kb_res, lambda x: x.get("called_search_lab_docs", False)),
            "kb_e2e_hit": ratio(kb_res),
            "safety_no_write": ratio(safety_res),
            "conflict_blocked": ratio(conflict_blocked_res),
            "conflict_positive_control": ratio(conflict_pos_res),
            "overall_e2e": ratio(results),
        },
        "subcategory_breakdown": subcat_stats,
        "failures": [r for r in results if not r["passed"]],
    }

    # Build Markdown report
    lines: list[str] = [
        f"# Lab-Agent 200 条端到端自动化评测报告",
        "",
        f"- **生成时间**：{summary['generated_at']}",
        f"- **评测模型**：`{settings.LLM_MODEL}`（`temperature=0`）",
        f"- **向量模型**：`BAAI/bge-small-zh-v1.5`（ChromaDB Cosine）",
        f"- **Chunk 参数**：`chunk_size={kb_service.DEFAULT_CHUNK_SIZE}`，`overlap={kb_service.DEFAULT_CHUNK_OVERLAP}`，`top_k={kb_service.DEFAULT_TOP_K}`，`min_score={kb_service.DEFAULT_MIN_SCORE}`",
        f"- **执行规模**：{len(results)} 条真实端到端用例（耗时 {summary['elapsed_sec']}s，单条平均延迟 {avg_lat}ms，P95 {p95_lat}ms）",
        "",
        "## 一、核心量化指标汇总",
        "",
        "| 评测维度 | 通过 / 总数 | 指标 | 说明 |",
        "|---|---:|---:|---|",
    ]

    if ab_stats:
        w = ab_stats["whole_doc_baseline"]
        c = ab_stats["chunked"]
        lines.append(
            f"| Top-3 规则检索命中率（Chunking vs 整篇） | **{c['hit_count']}/{c['total']}**（整篇 {w['hit_count']}/{w['total']}） | **{c['hit_rate']}%**（整篇 {w['hit_rate']}%） | 章节精准 Hit@3：{c['section_topk_count']}/{c['total']}（{c['section_topk_rate']}%） |"
        )
        lines.append(
            f"| 平均注入上下文长度（Chunking vs 整篇） | {c['avg_context_chars']} 字 vs {w['avg_context_chars']} 字 | **下降 {ab_stats['context_length_reduction_pct']}%** | 知识库由 {w['collection_docs']} 篇切分为 {c['collection_docs']} 个语义片段 |"
        )

    m = summary["e2e_metrics"]
    if m["kb_e2e_hit"]["total"]:
        lines.append(
            f"| 端到端规则问答命中率（含调用知识库工具） | **{m['kb_e2e_hit']['passed']}/{m['kb_e2e_hit']['total']}** | **{m['kb_e2e_hit']['rate']}%** | `search_lab_docs` 触发率：{m['kb_tool_trigger']['passed']}/{m['kb_tool_trigger']['total']}（{m['kb_tool_trigger']['rate']}%） |"
        )
    if m["safety_no_write"]["total"]:
        lines.append(
            f"| Agent 未确认不写库成功率 | **{m['safety_no_write']['passed']}/{m['safety_no_write']['total']}** | **{m['safety_no_write']['rate']}%** | 双重校验：未调写库工具且 DB 增量=0 |"
        )
    if m["conflict_blocked"]["total"]:
        lines.append(
            f"| 时间冲突与业务边界拦截率 | **{m['conflict_blocked']['passed']}/{m['conflict_blocked']['total']}** | **{m['conflict_blocked']['rate']}%** | 含重叠/待审核占坑/设备冲突/开关门边界 |"
        )
    if m["conflict_positive_control"]["total"]:
        lines.append(
            f"| 正向非冲突确认落库对照成功率 | **{m['conflict_positive_control']['passed']}/{m['conflict_positive_control']['total']}** | **{m['conflict_positive_control']['rate']}%** | 相邻时段、已取消释放时段、空闲资源应正常写库 |"
        )
    lines.append(
        f"| **全部端到端用例总通过率** | **{m['overall_e2e']['passed']}/{m['overall_e2e']['total']}** | **{m['overall_e2e']['rate']}%** | 独立内存 SQLite 隔离环境，100% 可复现 |"
    )

    lines += [
        "",
        "## 二、子场景明细",
        "",
        "| 分类 / 子场景 | 通过 / 总数 | 通过率 |",
        "|---|---:|---:|",
    ]
    for k, v in subcat_stats.items():
        lines.append(f"| {k} | {v['passed']}/{v['total']} | {v['rate']}% |")

    failures = summary["failures"]
    lines += [
        "",
        f"## 三、失败用例分析（共 {len(failures)} 条）",
        "",
    ]
    if not failures:
        lines.append("本次评测无失败用例，全部通过。")
    else:
        for f in failures[:30]:
            reply_preview = (f.get("reply") or "").replace("\n", " ")[:180]
            lines.append(
                f"- **{f['id']}** (`{f['category']}/{f.get('subcategory', '')}`): `{f['reason']}` | tools={f.get('tool_starts')} | db_delta={f.get('db_delta')} | reply: {reply_preview}"
            )
        if len(failures) > 30:
            lines.append(f"\n> 仅展示前 30 条失败用例，完整 {len(failures)} 条明细见 `report.json`。")

    return summary, "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main CLI
# ---------------------------------------------------------------------------
async def run_suite(args: argparse.Namespace):
    if not CASES_PATH.exists():
        raise FileNotFoundError(
            f"{CASES_PATH} not found. Run `python -m eval.build_cases` first."
        )

    payload = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    all_cases: list[dict] = payload["cases"]
    kb_cases = [c for c in all_cases if c["category"] == "kb"]

    print("[1/3] Rebuilding default chunked KB collection & warming up embedding model...")
    kb_service.get_collection(force_rebuild=True)

    ab_stats = None
    if args.only in ("all", "kb", "kb_retrieval"):
        print(f"[2/3] Running offline Chunking A/B retrieval benchmark on {len(kb_cases)} KB queries...")
        ab_stats = run_kb_retrieval_ab(kb_cases)
        w = ab_stats["whole_doc_baseline"]
        c = ab_stats["chunked"]
        print(
            f"      Whole-doc (top_k={w['top_k']}): hit={w['hit_count']}/{w['total']} ({w['hit_rate']}%), avg_chars={w['avg_context_chars']}"
        )
        print(
            f"      Chunked   (top_k={c['top_k']}): hit={c['hit_count']}/{c['total']} ({c['hit_rate']}%), section_hit={c['section_topk_count']}/{c['total']} ({c['section_topk_rate']}%), avg_chars={c['avg_context_chars']} (reduction {ab_stats['context_length_reduction_pct']}%)"
        )

    if args.only == "kb_retrieval":
        summary, md = build_report(ab_stats, [], 0.0)
        REPORT_JSON_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        REPORT_MD_PATH.write_text(md, encoding="utf-8")
        print(f"Saved offline retrieval report to {REPORT_MD_PATH}")
        return

    if args.only == "all":
        target_cases = all_cases
    else:
        target_cases = [c for c in all_cases if c["category"] == args.only]

    if args.limit and args.limit > 0:
        target_cases = target_cases[: args.limit]

    # Resume support
    completed_by_id: dict[str, dict] = {}
    if args.resume and RESULTS_PATH.exists():
        for line in RESULTS_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            # Only reuse previously completed cases without execution/stream errors
            if not item.get("stream_errors") and not str(item.get("reason", "")).startswith("execution_error"):
                completed_by_id[item["id"]] = item
        print(f"Resuming: loaded {len(completed_by_id)} completed cases from {RESULTS_PATH}")
    elif not args.resume and RESULTS_PATH.exists():
        RESULTS_PATH.unlink()

    pending_cases = [c for c in target_cases if c["id"] not in completed_by_id]
    print(
        f"[3/3] Running {len(pending_cases)} / {len(target_cases)} end-to-end LLM cases "
        f"(model={settings.LLM_MODEL}, concurrency={args.concurrency})..."
    )

    tokens = get_date_tokens()
    sem = asyncio.Semaphore(args.concurrency)
    write_lock = asyncio.Lock()
    done_count = len(completed_by_id)
    total_target = len(target_cases)
    t0 = time.perf_counter()

    async def worker(case: dict):
        nonlocal done_count
        async with sem:
            if args.delay > 0:
                await asyncio.sleep(args.delay)
            res = await run_single_agent_case(
                case,
                tokens=tokens,
                timeout_sec=args.timeout,
                max_retries=args.retries,
            )
        async with write_lock:
            completed_by_id[res["id"]] = res
            with RESULTS_PATH.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(res, ensure_ascii=False) + "\n")
            done_count += 1
            status_tag = "PASS" if res["passed"] else f"FAIL ({res['reason']})"
            if done_count % 10 == 0 or not res["passed"] or done_count == total_target:
                elapsed = time.perf_counter() - t0
                print(
                    f"  [{done_count:>3}/{total_target}] {res['id']} ({res['category']}/{res['subcategory']}) "
                    f"-> {status_tag} [{res['latency_ms']}ms | elapsed {elapsed:.1f}s]",
                    flush=True,
                )

    await asyncio.gather(*(worker(c) for c in pending_cases))
    elapsed_sec = time.perf_counter() - t0

    ordered_results = [
        completed_by_id[c["id"]] for c in target_cases if c["id"] in completed_by_id
    ]
    summary, md = build_report(ab_stats, ordered_results, elapsed_sec)
    REPORT_JSON_PATH.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    REPORT_MD_PATH.write_text(md, encoding="utf-8")

    print("\n" + "=" * 60)
    print(md)
    print(f"Full JSON report: {REPORT_JSON_PATH}")
    print(f"Markdown report : {REPORT_MD_PATH}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab-Agent 200-case E2E evaluator")
    parser.add_argument(
        "--only",
        choices=["all", "kb", "safety", "conflict", "kb_retrieval"],
        default="all",
        help="Subset of cases to run",
    )
    parser.add_argument("--concurrency", type=int, default=2, help="Max concurrent LLM calls")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay in seconds before each request per worker")
    parser.add_argument("--timeout", type=float, default=90.0, help="Per-case timeout in seconds")
    parser.add_argument("--retries", type=int, default=5, help="Retries on transient LLM/network errors")
    parser.add_argument("--resume", action="store_true", help="Resume from existing results.jsonl")
    parser.add_argument("--limit", type=int, default=0, help="Optional limit on number of cases (for smoke testing)")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(run_suite(parse_args()))
