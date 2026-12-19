"""
RAGAS 离线评测主程序 (批次三 3-B1).

运行示例:
    # 3 题冒烟验证 (固定关闭联网搜索)
    $env:WEB_MCP_ENABLE='0'; .venv\\Scripts\\python.exe -m eval.evaluate --tag smoke --limit 3

    # 全量跑 baseline-v1
    $env:WEB_MCP_ENABLE='0'; .venv\\Scripts\\python.exe -m eval.evaluate --tag baseline-v1a

输出文件:
    - eval/results/eval_results_{tag}.csv  (UTF-8-SIG, 含 5 项指标、均值行与有效样本数行)
    - eval/results/bad_cases_{tag}.csv     (UTF-8-SIG, 命中异常门限或 NaN 的 Bad Cases 与原因)
    - eval/results/eval_summary_{tag}.json (完整参数快照、全量/可回答/拒答题统计、耗时汇总)
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

# RAGAS 0.4.x 中 evaluate() 使用经典 Metric 类与 LangchainLLMWrapper 兼容最佳, 屏蔽过渡期弃用噪音
warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"ragas(\..*)?")

from ragas import EvaluationDataset, SingleTurnSample, evaluate
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms import LangchainLLMWrapper
from ragas.metrics import (
    AnswerCorrectness,
    Faithfulness,
    LLMContextPrecisionWithReference,
    LLMContextRecall,
    ResponseRelevancy,
)
from ragas.run_config import RunConfig

from app.shared.runtime.logger import logger
from app.shared.runtime.observability import flush_langfuse
from eval.common import (
    DEFAULT_QA_CSV,
    DEFAULT_RESULTS_DIR,
    FALLBACK_ERROR_KEYWORDS,
    REFUSAL_KEYWORDS,
    ProjectBGEEmbeddings,
    check_or_clean_mongo_eval_residue,
    get_eval_judge_model,
    get_judge_llm_client,
    load_qa_dataset,
    run_rag_pipeline_for_sample,
    snapshot_rag_config,
)

# 统一 5 指标对外列名 (兼容 RAGAS 0.2~0.4 返回列名)
METRIC_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "faithfulness": ("faithfulness",),
    "answer_relevancy": ("answer_relevancy", "response_relevancy"),
    "context_precision": (
        "llm_context_precision_with_reference",
        "context_precision",
    ),
    "context_recall": ("context_recall", "llm_context_recall"),
    "answer_correctness": ("answer_correctness",),
}
CANONICAL_METRICS: tuple[str, ...] = tuple(METRIC_COLUMN_ALIASES.keys())


def _resolve_metric_column(df: pd.DataFrame, canonical: str) -> str | None:
    for cand in METRIC_COLUMN_ALIASES[canonical]:
        if cand in df.columns:
            return cand
    return None


def _is_nan(val: Any) -> bool:
    if val is None:
        return True
    try:
        return math.isnan(float(val))
    except (TypeError, ValueError):
        return True


def _detect_bad_case_reasons(row: dict[str, Any]) -> list[str]:
    """按 3-B1 规则判定 Bad Case 并给出明确归因标签."""
    reasons: list[str] = []
    if row.get("error"):
        reasons.append(f"pipeline_error({row['error'][:60]})")

    response = str(row.get("response") or "")
    if not response.strip():
        reasons.append("empty_response")
    for kw in FALLBACK_ERROR_KEYWORDS:
        if kw in response:
            reasons.append(f"fallback_error({kw})")

    is_unanswerable = bool(row.get("is_unanswerable"))
    if is_unanswerable:
        if not any(kw in response for kw in REFUSAL_KEYWORDS):
            reasons.append("failed_refusal")

    for m in CANONICAL_METRICS:
        if _is_nan(row.get(m)):
            reasons.append(f"{m}=NaN")

    ac = row.get("answer_correctness")
    fa = row.get("faithfulness")
    cr = row.get("context_recall")
    if not _is_nan(ac) and float(ac) < 0.5:
        reasons.append(f"answer_correctness<0.5({float(ac):.3f})")
    if not _is_nan(fa) and float(fa) < 0.7:
        reasons.append(f"faithfulness<0.7({float(fa):.3f})")
    if not is_unanswerable and not _is_nan(cr) and float(cr) < 0.7:
        reasons.append(f"context_recall<0.7({float(cr):.3f})")
    elif is_unanswerable and not _is_nan(cr) and float(cr) < 0.7:
        # 超纲拒答题的参考答案是“参考内容未明确说明”, context_recall 本质上无对应正文切片, 单独标记供审阅
        pass

    return reasons


def build_ragas_metrics(judge_model: str) -> list[Any]:
    """构建 T4/T5 适配后的 5 项 RAGAS 指标 (使用 JUDGE_MODEL 独立裁判客户端, bypass_n=True 兼容仅支持 n=1 的端点)."""
    evaluator_llm = LangchainLLMWrapper(
        get_judge_llm_client(model=judge_model),
        bypass_n=True,
    )
    evaluator_embeddings = LangchainEmbeddingsWrapper(ProjectBGEEmbeddings())
    return [
        Faithfulness(llm=evaluator_llm),
        ResponseRelevancy(
            llm=evaluator_llm,
            embeddings=evaluator_embeddings,
            strictness=1,
        ),
        LLMContextPrecisionWithReference(llm=evaluator_llm),
        LLMContextRecall(llm=evaluator_llm),
        AnswerCorrectness(llm=evaluator_llm, embeddings=evaluator_embeddings),
    ]


def run_evaluation(
    *,
    csv_path: Path,
    tag: str,
    limit: int | None,
    judge_model: str,
    max_workers: int,
    timeout: int,
    max_retries: int,
    output_dir: Path,
) -> dict[str, Any]:
    """执行完整 6 步 RAGAS 评测流水线并导出 CSV / Bad Cases / JSON 摘要."""
    output_dir.mkdir(parents=True, exist_ok=True)
    qa_items = load_qa_dataset(csv_path=csv_path, limit=limit)
    if not qa_items:
        raise ValueError(f"考卷为空: {csv_path}")

    config_snapshot = snapshot_rag_config(judge_model)
    print("=" * 84)
    print(f"RAGAS 离线评测开始 | tag={tag} | samples={len(qa_items)} | judge={judge_model}")
    print(
        f"参数快照: WEB_MCP={config_snapshot['web_mcp_enable']} | "
        f"CHUNK={config_snapshot['chunk_max_size']}/{config_snapshot['chunk_size']}/"
        f"{config_snapshot['chunk_min']}/{config_snapshot['chunk_overlap']} | "
        f"SEARCH={config_snapshot['search_candidate_limit']}/{config_snapshot['search_result_limit']} | "
        f"RRF_TOP_K={config_snapshot['node_rrf_top_k']} | "
        f"RERANK={config_snapshot['rerank_min_top_k']}..{config_snapshot['rerank_max_top_k']} "
        f"(ratio={config_snapshot['rerank_gap_ratio']}, abs={config_snapshot['rerank_gap_abs']})"
    )
    print("=" * 84)

    # Step 1~3: 逐题执行被测 RAG Pipeline (独立 session + Langfuse Trace + MongoDB 清理)
    pipeline_records: list[dict[str, Any]] = []
    ragas_samples: list[SingleTurnSample] = []

    t_pipeline_start = time.perf_counter()
    for pos, item in enumerate(qa_items, start=1):
        print(
            f"[{pos:02d}/{len(qa_items):02d}] ({item['id']}/{item['source']}/{item['category']}) "
            f"{item['question'][:52]}...",
            flush=True,
        )
        run_info = run_rag_pipeline_for_sample(
            item["question"],
            tag=tag,
            index=item["index"],
            user_id="ragas-eval",
            metadata={
                "sample_id": item["id"],
                "source": item["source"],
                "category": item["category"],
                "eval_tag": tag,
            },
            attach_trace_context=True,
        )
        print(
            f"        -> latency={run_info['latency_s']:.2f}s | items={run_info['item_names']} "
            f"| ctx={len(run_info['retrieved_contexts'])} (milvus={run_info['milvus_count']}, web={run_info['web_count']}) "
            f"| ans_len={len(run_info['response'])}",
            flush=True,
        )
        if run_info["error"]:
            print(f"        !! ERROR: {run_info['error']}", flush=True)

        merged = {**item, **run_info}
        pipeline_records.append(merged)
        ragas_samples.append(
            SingleTurnSample(
                user_input=item["question"],
                retrieved_contexts=run_info["retrieved_contexts"],
                response=run_info["response"],
                reference=item["ground_truth"],
            )
        )
    pipeline_total_s = round(time.perf_counter() - t_pipeline_start, 2)

    # Step 4~5: 组装 EvaluationDataset 并以 RunConfig 执行 RAGAS 5 指标评测
    print("-" * 84)
    print(
        f"RAG 推理完成 ({pipeline_total_s:.1f}s), 开始 RAGAS 五指标打分 "
        f"(max_workers={max_workers}, timeout={timeout}s, max_retries={max_retries})...",
        flush=True,
    )
    t_ragas_start = time.perf_counter()
    metrics = build_ragas_metrics(judge_model)
    eval_dataset = EvaluationDataset(samples=ragas_samples)
    eval_result = evaluate(
        dataset=eval_dataset,
        metrics=metrics,
        run_config=RunConfig(
            max_workers=max_workers,
            timeout=timeout,
            max_retries=max_retries,
        ),
        raise_exceptions=False,
        show_progress=True,
    )
    ragas_total_s = round(time.perf_counter() - t_ragas_start, 2)
    scores_df = eval_result.to_pandas()

    # Step 6: 合并逐题明细、计算均值/有效样本数、筛选 Bad Cases 并导出
    rows_out: list[dict[str, Any]] = []
    bad_rows: list[dict[str, Any]] = []

    for idx, rec in enumerate(pipeline_records):
        score_row = scores_df.iloc[idx] if idx < len(scores_df) else {}
        out: dict[str, Any] = {
            "sample_id": rec["id"],
            "source": rec["source"],
            "category": rec["category"],
            "is_unanswerable": rec["is_unanswerable"],
            "item_names": "|".join(rec["item_names"]),
            "contexts_count": len(rec["retrieved_contexts"]),
            "milvus_count": rec["milvus_count"],
            "web_count": rec["web_count"],
            "latency_s": rec["latency_s"],
            "user_input": rec["question"],
            "response": rec["response"],
            "reference": rec["ground_truth"],
        }
        for canonical in CANONICAL_METRICS:
            src_col = _resolve_metric_column(scores_df, canonical)
            raw_val = score_row[src_col] if src_col and src_col in score_row else float("nan")
            out[canonical] = round(float(raw_val), 4) if not _is_nan(raw_val) else float("nan")

        out["error"] = rec["error"]
        out["retrieved_contexts_preview"] = " || ".join(
            ctx.replace("\n", " ")[:180] for ctx in rec["retrieved_contexts"]
        )
        reasons = _detect_bad_case_reasons(out)
        out["bad_reasons"] = "; ".join(reasons)
        rows_out.append(out)
        if reasons:
            bad_rows.append(out)

    detail_df = pd.DataFrame(rows_out)

    # 计算全量均值、有效样本数、以及可回答题子集均值与超纲拒答准确率
    overall_means: dict[str, float | None] = {}
    valid_counts: dict[str, int] = {}
    answerable_df = detail_df[~detail_df["is_unanswerable"]]
    answerable_means: dict[str, float | None] = {}

    for m in CANONICAL_METRICS:
        series = pd.to_numeric(detail_df[m], errors="coerce")
        valid_counts[m] = int(series.notna().sum())
        overall_means[m] = round(float(series.mean()), 4) if series.notna().any() else None

        ans_series = pd.to_numeric(answerable_df[m], errors="coerce")
        answerable_means[m] = (
            round(float(ans_series.mean()), 4) if ans_series.notna().any() else None
        )

    unanswerable_df = detail_df[detail_df["is_unanswerable"]]
    refusal_total = len(unanswerable_df)
    refusal_passed = sum(
        1
        for _, r in unanswerable_df.iterrows()
        if any(kw in str(r["response"]) for kw in REFUSAL_KEYWORDS)
    )

    # 追加汇总行 (MEAN 与 VALID_COUNT) 后写入 eval_results_{tag}.csv
    mean_row: dict[str, Any] = {col: "" for col in detail_df.columns}
    mean_row["sample_id"] = "MEAN"
    mean_row["latency_s"] = round(float(detail_df["latency_s"].mean()), 3)
    mean_row["contexts_count"] = round(float(detail_df["contexts_count"].mean()), 2)
    for m in CANONICAL_METRICS:
        mean_row[m] = overall_means[m]

    valid_row: dict[str, Any] = {col: "" for col in detail_df.columns}
    valid_row["sample_id"] = "VALID_COUNT"
    valid_row["user_input"] = f"total={len(detail_df)}, bad_cases={len(bad_rows)}"
    for m in CANONICAL_METRICS:
        valid_row[m] = valid_counts[m]

    export_df = pd.concat(
        [detail_df, pd.DataFrame([mean_row, valid_row])],
        ignore_index=True,
    )
    results_csv = output_dir / f"eval_results_{tag}.csv"
    export_df.to_csv(results_csv, index=False, encoding="utf-8-sig")

    bad_csv = output_dir / f"bad_cases_{tag}.csv"
    bad_df = pd.DataFrame(bad_rows, columns=list(detail_df.columns))
    bad_df.to_csv(bad_csv, index=False, encoding="utf-8-sig")

    latencies = sorted(float(r["latency_s"]) for r in rows_out)
    p95_idx = min(len(latencies) - 1, max(0, math.ceil(len(latencies) * 0.95) - 1))
    summary: dict[str, Any] = {
        "tag": tag,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "csv_path": str(csv_path),
        "sample_count": len(rows_out),
        "answerable_count": len(answerable_df),
        "unanswerable_count": refusal_total,
        "refusal_passed": refusal_passed,
        "refusal_rate": round(refusal_passed / refusal_total, 4) if refusal_total else None,
        "bad_case_count": len(bad_rows),
        "bad_case_ids": [r["sample_id"] for r in bad_rows],
        "overall_means": overall_means,
        "answerable_means": answerable_means,
        "valid_counts": valid_counts,
        "latency_avg_s": round(sum(latencies) / len(latencies), 3),
        "latency_p95_s": round(latencies[p95_idx], 3),
        "pipeline_total_s": pipeline_total_s,
        "ragas_total_s": ragas_total_s,
        "config": config_snapshot,
        "results_csv": str(results_csv),
        "bad_cases_csv": str(bad_csv),
    }

    # 按分类统计指标均值 (便于 Bad Case 归因)
    by_category: dict[str, dict[str, float | None]] = {}
    for cat, grp in detail_df.groupby("category"):
        by_category[str(cat)] = {
            m: (
                round(float(pd.to_numeric(grp[m], errors="coerce").mean()), 4)
                if pd.to_numeric(grp[m], errors="coerce").notna().any()
                else None
            )
            for m in CANONICAL_METRICS
        }
    summary["by_category"] = by_category

    summary_json = output_dir / f"eval_summary_{tag}.json"
    summary_json.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    flush_langfuse()
    residue = check_or_clean_mongo_eval_residue(prefix="eval_", clean=False)

    print("=" * 84)
    print(f"评测完成 | tag={tag} | pipeline={pipeline_total_s}s | ragas={ragas_total_s}s")
    print(f"全量均值 ({len(rows_out)}题):     {overall_means}")
    print(f"可回答均值 ({len(answerable_df)}题):   {answerable_means}")
    print(f"有效样本数:           {valid_counts}")
    print(
        f"拒答准确率:           {refusal_passed}/{refusal_total} | "
        f"Bad Cases: {len(bad_rows)} ({summary['bad_case_ids']})"
    )
    print(
        f"单题耗时:             avg={summary['latency_avg_s']}s | p95={summary['latency_p95_s']}s"
    )
    print(f"MongoDB eval_* 残留:  {residue}")
    print(f"结果存档:             {results_csv}")
    print(f"坏例存档:             {bad_csv}")
    print(f"汇总存档:             {summary_json}")
    print("=" * 84)
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RAGAS 离线五指标评测主程序")
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_QA_CSV,
        help="黄金评测集 CSV 路径 (默认 eval/eval_doc/qa.csv)",
    )
    parser.add_argument(
        "--tag",
        type=str,
        default="baseline-v1",
        help="本次实验标识 (如 baseline-v1a / exp-chunk-500 / exp-prompt-v2)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="仅评测前 N 条样本 (冒烟验证时可用 --limit 3)",
    )
    parser.add_argument(
        "--judge-model",
        type=str,
        default=None,
        help="覆盖裁判模型名称 (默认读取 JUDGE_MODEL)",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=2,
        help="RAGAS 并发度 (默认 2, 防止 API 限流与本地 BGE CPU 抖动)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="RAGAS 单任务超时秒数 (默认 120)",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="RAGAS 失败重试次数 (默认 3)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="评测结果输出目录 (默认 eval/results)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    judge_model = get_eval_judge_model(args.judge_model)
    try:
        run_evaluation(
            csv_path=args.csv,
            tag=args.tag,
            limit=args.limit,
            judge_model=judge_model,
            max_workers=args.max_workers,
            timeout=args.timeout,
            max_retries=args.max_retries,
            output_dir=args.output_dir,
        )
        return 0
    except Exception as exc:
        logger.exception(f"[错误] 评测运行异常: {exc}")
        flush_langfuse()
        return 1


if __name__ == "__main__":
    sys.exit(main())
