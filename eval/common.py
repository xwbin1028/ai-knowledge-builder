"""
离线评测公共工具模块.

职责:
    1. 统一提供项目根路径导入、UTF-8-SIG 黄金考卷与元数据加载;
    2. 封装 T1~T5 适配契约:
       - T1: 切片正文读取 content (非 text)
       - T2: 独立 eval_* session_id 并在 finally 清理 MongoDB 记录
       - T3: 剥离答案末尾 【图片】 区块
       - T4: 复用 get_llm_client(model=judge_model) 保留 enable_thinking=False
       - T5: 提供本地 BGE-M3 Embeddings 适配器供 RAGAS 复用
    3. 封装单题 RAG 推理调用与 Langfuse Trace 埋点、MongoDB 脏数据核验.
"""
from __future__ import annotations

import csv
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from langchain_core.embeddings import Embeddings
from langchain_openai import ChatOpenAI
from pymongo import MongoClient

from app.constants import rerank_constants, rrf_constants, split_constants
from app.infra.config.providers import infra_config
from app.infra.persistence.history_repository import history_repository
from app.process.query.agent.main_graph import query_graph_app
from app.process.query.agent.state import create_query_default_state
from app.rag.query import embedding_search_service
from app.shared.config.common import env_str
from app.shared.model.embedding_utils import generate_embeddings
from app.shared.runtime.logger import logger
from app.shared.runtime.observability import (
    build_langchain_callbacks,
    langfuse_trace_context,
)

DEFAULT_QA_CSV = PROJECT_ROOT / "eval" / "eval_doc" / "qa.csv"
DEFAULT_QA_META = PROJECT_ROOT / "eval" / "eval_doc" / "qa_meta.json"
DEFAULT_RESULTS_DIR = PROJECT_ROOT / "eval" / "results"

_IMAGE_BLOCK_PATTERN = re.compile(r"\n*【图片】[\s\S]*$")

REFUSAL_KEYWORDS: tuple[str, ...] = (
    "未明确说明",
    "未提及",
    "未说明",
    "没有提及",
    "没有说明",
    "未提供",
    "未包含",
    "无法确认",
    "无法从参考内容",
    "没有相关信息",
)

FALLBACK_ERROR_KEYWORDS: tuple[str, ...] = (
    "没有任何可匹配的主体名",
    "没有可用的商品信息",
    "查询失败",
)


_EMBED_LOCK = threading.Lock()


class ProjectBGEEmbeddings(Embeddings):
    """复用项目本地 BGE-M3 稠密向量作为 RAGAS Embeddings 适配器 (加锁保证多线程安全)."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        cleaned = [t if isinstance(t, str) and t.strip() else " " for t in texts]
        if not cleaned:
            return []
        with _EMBED_LOCK:
            return generate_embeddings(cleaned)["dense"]

    def embed_query(self, text: str) -> list[float]:
        cleaned = text if isinstance(text, str) and text.strip() else " "
        with _EMBED_LOCK:
            return generate_embeddings([cleaned])["dense"][0]


def strip_image_block(answer: str) -> str:
    """T3: 剥离答案末尾追加的 【图片】\\n<URL> 区块, 避免干扰 RAGAS 语义打分."""
    if not answer:
        return ""
    return _IMAGE_BLOCK_PATTERN.sub("", str(answer)).strip()


def get_eval_judge_model(override: str | None = None) -> str:
    """获取评测裁判模型名称 (优先 CLI > JUDGE_MODEL > EVAL_JUDGE_MODEL > deepseek-v4-1-flash-261214)."""
    if override and override.strip():
        return override.strip()
    return (
        env_str("JUDGE_MODEL").strip()
        or env_str("EVAL_JUDGE_MODEL").strip()
        or "deepseek-v4-1-flash-261214"
    )


def get_judge_llm_client(
    model: str | None = None,
    *,
    json_mode: bool = False,
    temperature: float = 0.0,
) -> ChatOpenAI:
    """
    创建离线评测裁判 LLM 客户端.

    优先读取 .env 中的 JUDGE_MODEL / JUDGE_MODEL_API_KEY / JUDGE_MODEL_BASE_URL,
    未单独配置密钥或地址时兜底复用 OPENAI_API_KEY / OPENAI_BASE_URL,
    并保留 extra_body={"enable_thinking": False} 防止思考链干扰 JSON 解析.
    """
    target_model = get_eval_judge_model(model)
    api_key = env_str("JUDGE_MODEL_API_KEY").strip() or env_str("OPENAI_API_KEY").strip()
    base_url = env_str("JUDGE_MODEL_BASE_URL").strip() or env_str("OPENAI_BASE_URL").strip()
    if not api_key:
        raise ValueError("缺少裁判模型 API Key (JUDGE_MODEL_API_KEY / OPENAI_API_KEY)")
    if not base_url:
        raise ValueError("缺少裁判模型 API 地址 (JUDGE_MODEL_BASE_URL / OPENAI_BASE_URL)")

    model_kwargs: dict[str, Any] = {}
    if json_mode:
        model_kwargs["response_format"] = {"type": "json_object"}

    return ChatOpenAI(
        model=target_model,
        temperature=temperature,
        api_key=api_key,
        base_url=base_url,
        extra_body={"enable_thinking": False},
        model_kwargs=model_kwargs,
    )


def load_qa_dataset(
    csv_path: Path = DEFAULT_QA_CSV,
    meta_path: Path | None = DEFAULT_QA_META,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """
    加载黄金评测集 qa.csv (UTF-8-SIG, 列名 question,ground_truth),
    若同目录存在 qa_meta.json 则按题目文本或行序补充 id/source/category/is_unanswerable.
    """
    if not csv_path.is_file():
        raise FileNotFoundError(f"评测考卷不存在: {csv_path}")

    meta_by_question: dict[str, dict[str, Any]] = {}
    meta_list: list[dict[str, Any]] = []
    resolved_meta = meta_path if meta_path is not None else csv_path.with_name("qa_meta.json")
    if resolved_meta.is_file():
        raw_meta = json.loads(resolved_meta.read_text(encoding="utf-8"))
        if isinstance(raw_meta, list):
            meta_list = raw_meta
            for item in raw_meta:
                q = str(item.get("question", "")).strip()
                if q:
                    meta_by_question[q] = item

    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fp:
        reader = csv.DictReader(fp)
        fieldnames = reader.fieldnames or []
        if "question" not in fieldnames or "ground_truth" not in fieldnames:
            raise ValueError(
                f"qa.csv 必须包含 question,ground_truth 两列, 当前表头: {fieldnames}"
            )
        for idx, row in enumerate(reader, start=1):
            question = str(row.get("question") or "").strip()
            ground_truth = str(row.get("ground_truth") or "").strip()
            if not question:
                continue
            meta = meta_by_question.get(question) or (
                meta_list[idx - 1] if idx - 1 < len(meta_list) else {}
            )
            source = str(meta.get("source") or _infer_source(question))
            category = str(meta.get("category") or "general")
            is_unanswerable = bool(
                meta.get("is_unanswerable")
                if "is_unanswerable" in meta
                else ("未明确说明" in ground_truth or "未说明" in ground_truth)
            )
            sample_id = str(meta.get("id") or f"Q{idx:02d}")
            rows.append(
                {
                    "index": idx,
                    "id": sample_id,
                    "question": question,
                    "ground_truth": ground_truth,
                    "source": source,
                    "category": category,
                    "is_unanswerable": is_unanswerable,
                }
            )

    if limit is not None and limit > 0:
        rows = rows[:limit]
    return rows


def _infer_source(question: str) -> str:
    lowered = question.lower()
    if "hak" in lowered or "烫金机" in question:
        return "hak180"
    if "b3-243h" in lowered or "显示器" in question:
        return "huawei_b3_243h"
    if "rs-12" in lowered or "万用表" in question:
        return "rs12"
    return "unknown"


def snapshot_rag_config(judge_model: str) -> dict[str, Any]:
    """记录当前评测实验的完整运行时参数快照, 保证实验可追溯可复现."""
    return {
        "llm_default_model": infra_config.llm.llm_model,
        "llm_temperature": infra_config.llm.llm_temperature,
        "judge_model": judge_model,
        "judge_base_url": env_str("JUDGE_MODEL_BASE_URL").strip() or infra_config.llm.base_url,
        "web_mcp_enable": infra_config.mcp.enable,
        "langfuse_enabled": infra_config.langfuse.enabled,
        "langfuse_release": infra_config.langfuse.release,
        "chunk_max_size": split_constants.CHUNK_MAX_SIZE,
        "chunk_size": split_constants.CHUNK_SIZE,
        "chunk_min": split_constants.CHUNK_MIN,
        "chunk_overlap": split_constants.CHUNK_OVERLAP,
        "search_candidate_limit": embedding_search_service._CANDIDATE_LIMIT,
        "search_result_limit": embedding_search_service._RESULT_LIMIT,
        "node_rrf_weight_embedding": rrf_constants.NODE_RRF_WEIGHT_EMBEDDING,
        "node_rrf_weight_hyde": rrf_constants.NODE_RRF_WEIGHT_HYDE,
        "node_rrf_k": rrf_constants.NODE_RRF_K,
        "node_rrf_top_k": rrf_constants.NODE_RRF_TOP_K,
        "rerank_max_top_k": rerank_constants.RERANK_MAX_TOP_K,
        "rerank_min_top_k": rerank_constants.RERANK_MIN_TOP_K,
        "rerank_gap_ratio": rerank_constants.RERANK_GAP_RATIO,
        "rerank_gap_abs": rerank_constants.RERANK_GAP_ABS,
    }


def make_eval_session_id(tag: str, index: int) -> str:
    """生成隔离的单题评测 session_id."""
    safe_tag = re.sub(r"[^a-zA-Z0-9_-]", "_", tag)[:24]
    return f"eval_{safe_tag}_{index:02d}_{uuid4().hex[:6]}"


def run_rag_pipeline_for_sample(
    question: str,
    *,
    tag: str,
    index: int,
    user_id: str = "ragas-eval",
    extra_tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    attach_trace_context: bool = True,
) -> dict[str, Any]:
    """
    执行单道评测题的完整 RAG 查询图并严格在 finally 清理 MongoDB 测试会话.

    Args:
        question: 用户问题.
        tag: 实验标签 (如 baseline-v1 / exp-chunk-500).
        index: 题目序号.
        user_id: Langfuse user_id.
        extra_tags: 额外 Langfuse 标签.
        metadata: 传递给 Langfuse propagate_attributes 的轻量元数据.
        attach_trace_context: True 时创建独立的 langfuse_trace_context (用于 evaluate.py);
            False 时仅透传 callbacks, 复用 Langfuse run_experiment() 外层自动 Trace.

    Returns:
        dict[str, Any]: 包含 raw_answer, response, retrieved_contexts, item_names,
            doc_types, web_count, milvus_count, latency_s, error, session_id.
    """
    sid = make_eval_session_id(tag, index)
    state = create_query_default_state(
        session_id=sid,
        original_query=question,
        is_stream=False,
    )
    callbacks = build_langchain_callbacks()
    tags = ["eval", tag] + (extra_tags or [])

    start = time.perf_counter()
    error_msg = ""
    result_state: dict[str, Any] = {}
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        error_msg = ""
        try:
            if attach_trace_context:
                with langfuse_trace_context(
                    session_id=sid,
                    user_id=user_id,
                    tags=tags,
                    metadata=metadata,
                    trace_name="rag-eval",
                ):
                    result_state = query_graph_app.invoke(
                        state,
                        config={"callbacks": callbacks},
                    )
            else:
                result_state = query_graph_app.invoke(
                    state,
                    config={"callbacks": callbacks},
                )
            break
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            is_transient = any(
                token in error_msg
                for token in ("Connection", "EOF", "Timeout", "SSL", "502", "503", "504")
            )
            try:
                history_repository.clear_session(sid)
            except Exception:
                pass
            if is_transient and attempt < max_attempts:
                logger.warning(
                    f"[警告] 评测题目遇到瞬时网络异常, 即将重试 ({attempt}/{max_attempts}) "
                    f"| sid={sid} | error={error_msg}"
                )
                time.sleep(2 * attempt)
                continue
            logger.warning(f"[警告] 评测题目执行失败 | sid={sid} | error={error_msg}")
            break
    try:
        history_repository.clear_session(sid)
    except Exception as cleanup_exc:
        logger.warning(
            f"[警告] 清理评测会话历史失败 | sid={sid} | error={cleanup_exc}"
        )

    latency_s = round(time.perf_counter() - start, 3)
    raw_answer = str(result_state.get("answer") or "")
    response = strip_image_block(raw_answer)
    reranked_docs: list[dict[str, Any]] = list(result_state.get("reranked_docs") or [])

    # T1: 严格读取 content 字段 (非 text); 若切片携带商品元数据 item_name 且正文未显式包含,
    # 则附带 [商品: item_name] 前缀, 与 answer_out.prompt 中传入的 【相关商品/实体】 保持一致,
    # 避免严格 NLI 裁判因正文表格不含型号名而误判 faithfulness=0.
    retrieved_contexts: list[str] = []
    for doc in reranked_docs:
        content = str(doc.get("content") or "").strip()
        if not content:
            continue
        doc_item = str(doc.get("item_name") or "").strip()
        if doc_item and doc_item not in content:
            retrieved_contexts.append(f"[商品: {doc_item}]\n{content}")
        else:
            retrieved_contexts.append(content)
    doc_types = [str(doc.get("type") or "milvus") for doc in reranked_docs]
    web_count = sum(1 for t in doc_types if t == "web")
    milvus_count = len(doc_types) - web_count
    item_names = list(result_state.get("item_names") or [])

    return {
        "session_id": sid,
        "raw_answer": raw_answer,
        "response": response,
        "retrieved_contexts": retrieved_contexts,
        "item_names": item_names,
        "doc_types": doc_types,
        "milvus_count": milvus_count,
        "web_count": web_count,
        "latency_s": latency_s,
        "error": error_msg,
    }


def check_or_clean_mongo_eval_residue(
    prefix: str = "eval_",
    *,
    clean: bool = False,
) -> int:
    """检查 (或清理) MongoDB chat_message 中残留的 eval_* 会话记录数."""
    mongo_url = env_str("MONGO_URL")
    db_name = env_str("MONGO_DB_NAME", "ai_kb")
    if not mongo_url:
        return -1
    client = MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
    try:
        coll = client[db_name]["chat_message"]
        query = {"session_id": {"$regex": f"^{re.escape(prefix)}"}}
        count = coll.count_documents(query)
        if clean and count > 0:
            res = coll.delete_many(query)
            logger.info(
                f"[提示] 已清理 MongoDB 残留 {prefix}* 会话记录 | deleted={res.deleted_count}"
            )
            return coll.count_documents(query)
        return count
    finally:
        client.close()
