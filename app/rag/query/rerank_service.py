"""
重排序服务.

职责: 合并 RRF 与网络搜索文档, 用 BGE Reranker 打分并动态截取 Top-K.
边界: 不负责多路召回与 RRF 融合.
"""
from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

from app.constants.prompt_constants import PROMPT_RERANK_TEXT_REFINE
from app.constants.rerank_constants import (
    RERANK_GAP_ABS,
    RERANK_GAP_RATIO,
    RERANK_MAX_INPUT_TOKENS,
    RERANK_MAX_TOP_K,
    RERANK_MIN_SUMMARY_CHARS,
    RERANK_MIN_TOP_K,
    RERANK_SUMMARY_CHAR_RATIO,
)
from app.infra.llm.providers import llm_provider
from app.process.query.agent.state import QueryGraphState
from app.shared.runtime.load_prompt import load_prompt
from app.shared.runtime.logger import function_log, logger
from app.shared.runtime.observability import observe, update_current_span


@observe(
    name="bge-rerank",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def rerank_documents(state: QueryGraphState) -> QueryGraphState:
    """
    重排检索文档.

    业务逻辑:
        1. 取问题 RRF 文档与网络文档
        2. 合并两路文档
        3. 按 token 限制压缩过长内容
        4. 用重排模型打分并排序
        5. 动态截取 Top-K 并回写 reranked_docs

    Args:
        state: 查询流程状态.

    Returns:
        QueryGraphState: 已写入 reranked_docs 的状态.
    """
    session_id: str = str(state.get("session_id", ""))
    rewritten_query: str = str(
        state.get("rewritten_query") or state.get("original_query") or ""
    )
    rrf_chunks: list[dict] = state.get("rrf_chunks", [])
    web_search_docs: list[dict] = state.get("web_search_docs", [])

    # 1. 合并两路文档
    merge_list: list[dict] = rrf_chunks + web_search_docs
    update_current_span(
        input={
            "query": rewritten_query,
            "rrf_count": len(rrf_chunks),
            "web_count": len(web_search_docs),
            "merged_count": len(merge_list),
        }
    )
    if not merge_list or not rewritten_query:
        logger.warning(
            f"[警告] session_id={session_id} | 缺少重排输入, 直接返回"
        )
        state["reranked_docs"] = merge_list
        update_current_span(
            output={
                "before_cutoff_count": len(merge_list),
                "after_cutoff_count": len(merge_list),
                "scores": [],
            }
        )
        return state

    # 2. 按 token 限制压缩过长内容
    question_answer_pair_list: list[list[str]] = create_question_answer_pairs(
        rewritten_query,
        merge_list,
    )

    # 3. 用重排模型打分并排序
    score_list: list[float] = llm_provider.reranker_compute_scores(
        question_answer_pair_list
    )
    for score, chunk in zip(score_list, merge_list):
        chunk["score"] = score
    merge_list.sort(key=lambda item: item.get("score", 0.0), reverse=True)

    # 4. 动态截取 Top-K 并回写
    reranked_docs = dynamic_top_k(merge_list)
    state["reranked_docs"] = reranked_docs
    update_current_span(
        output={
            "before_cutoff_count": len(merge_list),
            "after_cutoff_count": len(reranked_docs),
            "scores": [
                {
                    "title": chunk.get("title"),
                    "type": chunk.get("type"),
                    "score": round(float(chunk.get("score") or 0.0), 4),
                }
                for chunk in reranked_docs
            ],
        }
    )
    logger.info(
        f"[提示] session_id={session_id} | 重排完成 "
        f"| input={len(merge_list)} | output={len(reranked_docs)}"
    )
    return state


def create_question_answer_pairs(
    rewritten_query: str,
    merge_list: list[dict],
) -> list[list[str]]:
    """
    组装重排模型的问答对, 超长内容先压缩.

    Args:
        rewritten_query: 改写后的问题.
        merge_list: 合并后的文档列表.

    Returns:
        list[list[str]]: 每个元素为 [问题, 内容].
    """
    question_token_number: int = llm_provider.reranker_str_to_tokens_number(
        rewritten_query
    )
    pair_list: list[list[str]] = []

    for chunk in merge_list:
        content: str = str(chunk.get("content") or "")
        content_token_number: int = llm_provider.reranker_str_to_tokens_number(content)
        if question_token_number + content_token_number > RERANK_MAX_INPUT_TOKENS:
            content = compress_content(
                rewritten_query,
                content,
                question_token_number,
            )
        pair_list.append([rewritten_query, content])

    return pair_list


@observe(
    name="rerank-llm-compress",
    as_type="span",
    capture_input=False,
    capture_output=False,
)
def compress_content(
    rewritten_query: str,
    content: str,
    question_token_number: int,
) -> str:
    """
    用 LLM 压缩过长内容.

    Args:
        rewritten_query: 改写后的问题.
        content: 待压缩内容.
        question_token_number: 问题占用的 token 数.

    Returns:
        str: 压缩后的内容.
    """
    limit: int = max(
        RERANK_MIN_SUMMARY_CHARS,
        int(
            (RERANK_MAX_INPUT_TOKENS - question_token_number)
            / RERANK_SUMMARY_CHAR_RATIO
        ),
    )
    update_current_span(
        input={
            "query": rewritten_query,
            "question_tokens": question_token_number,
            "original_chars": len(content),
            "target_limit": limit,
        }
    )
    prompt_text: str = load_prompt(
        PROMPT_RERANK_TEXT_REFINE,
        question=rewritten_query,
        answer=content,
        limit=limit,
    )
    llm_client = llm_provider.chat()
    chain = llm_client | StrOutputParser()
    compressed: str = chain.invoke([HumanMessage(content=prompt_text)])
    update_current_span(
        output={
            "compressed_chars": len(compressed),
            "compressed_preview": compressed[:200],
        }
    )
    return compressed


def dynamic_top_k(merge_list: list[dict]) -> list[dict]:
    """
    按分数断崖动态截取 Top-K.

    分数从高到低排序后, 从最小保留数量开始比较相邻分数.
    出现明显断崖时截断, 没有断崖则保留最大数量.

    Args:
        merge_list: 已按分数倒序排列的文档.

    Returns:
        list[dict]: 截取后的文档列表.
    """
    max_top_k: int = min(len(merge_list), RERANK_MAX_TOP_K)
    top_k: int = max_top_k

    if max_top_k > RERANK_MIN_TOP_K:
        for index in range(RERANK_MIN_TOP_K - 1, max_top_k - 1):
            current_score: float = merge_list[index].get("score", 0.0)
            next_score: float = merge_list[index + 1].get("score", 0.0)
            score_gap: float = current_score - next_score
            gap_ratio: float = score_gap / (current_score + 1e-8)
            if score_gap > RERANK_GAP_ABS or gap_ratio > RERANK_GAP_RATIO:
                top_k = index + 1
                logger.info(f"[提示] 命中分数断崖 | index={index} | top_k={top_k}")
                break

    return merge_list[:top_k]
