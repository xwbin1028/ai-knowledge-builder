"""
Langfuse Datasets 实验与发版回归门禁脚本 (批次三 3-D2).

使用 Langfuse SDK v5 的 `dataset.run_experiment(...)` 在固定数据集 `kb-golden-v1` 上执行实验,
产出 Item 级规则门禁 + 裁判模型双指标 (faithfulness / correctness) 与 Run 级汇总门禁,
并在 Langfuse UI `Datasets -> kb-golden-v1 -> Experiments` 中可直接对比新旧版本分数与成本.

运行示例:
    # 运行基线门禁存档
    $env:WEB_MCP_ENABLE='0'; .venv\\Scripts\\python.exe -m eval.run_langfuse_experiment `
        --dataset-name kb-golden-v1 --run-name gate-baseline-v1

    # 对比基线执行发版门禁 (分数低于基线容差时返回退出码 1 阻断发版)
    $env:WEB_MCP_ENABLE='0'; .venv\\Scripts\\python.exe -m eval.run_langfuse_experiment `
        --dataset-name kb-golden-v1 --run-name gate-optimized-v2 `
        --baseline-json eval/results/langfuse_exp_gate-baseline-v1.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from langchain_core.messages import HumanMessage
from langfuse import Evaluation

from app.shared.runtime.logger import logger
from app.shared.runtime.observability import (
    check_langfuse_auth,
    flush_langfuse,
    get_langfuse_client,
)
from eval.common import (
    DEFAULT_RESULTS_DIR,
    FALLBACK_ERROR_KEYWORDS,
    REFUSAL_KEYWORDS,
    check_or_clean_mongo_eval_residue,
    get_eval_judge_model,
    get_judge_llm_client,
    run_rag_pipeline_for_sample,
    snapshot_rag_config,
)

_INTERNAL_REF_LEAK_RE = re.compile(r"参考内容\s*第?\s*[0-9一二三四五六七八九十]+\s*条")

_JUDGE_PROMPT_TEMPLATE = """你是严格、客观的 RAG 系统评测裁判，请根据以下信息给出 faithfulness（忠实度）和 correctness（正确性）评分。

评分标准（0.0 到 1.0 之间的小数）：
1. faithfulness（忠实度）：
   - 衡量【系统回答】中的事实陈述是否全部能在【检索上下文】中找到依据，且无编造/脑补。
   - 若题目属于“超纲拒答题”（参考答案表示参考内容未说明），只要系统正确拒答且未编造参数，faithfulness 应给 1.0；若系统编造了不存在的参数，则给 0.0~0.2。
2. correctness（正确性）：
   - 衡量【系统回答】与【参考答案】在核心事实、数值、条件和要点覆盖上的一致程度。
   - 完全准确且覆盖全部关键要点给 0.9~1.0；遗漏部分要点给 0.5~0.8；核心事实错误或该拒答却胡答给 0.0~0.3。

【用户问题】
{question}

【是否超纲拒答题】
{is_unanswerable}

【检索上下文】
{contexts}

【参考答案】
{ground_truth}

【系统回答】
{answer}

请严格只输出一个合法 JSON 对象，不要包含 Markdown 代码块或其他文字，格式如下：
{{"faithfulness": 0.95, "correctness": 0.90, "faithfulness_reason": "简短理由", "correctness_reason": "简短理由"}}"""


def _extract_question(item: Any) -> str:
    inp = item["input"] if isinstance(item, dict) else getattr(item, "input", None)
    if isinstance(inp, dict):
        return str(inp.get("question") or "")
    return str(inp or "")


def _extract_ground_truth(expected_output: Any) -> str:
    if isinstance(expected_output, dict):
        return str(expected_output.get("ground_truth") or "")
    return str(expected_output or "")


def _clamp_score(val: Any) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, min(1.0, num)), 4)


def _extract_score_value(parsed: dict[str, Any], prefix: str) -> float:
    """从裁判 JSON 中提取分数字段, 兼容拼写变体, 缺失或非数值时抛出异常触发重试."""
    if prefix in parsed and isinstance(parsed[prefix], (int, float, str)):
        return _clamp_score(parsed[prefix])
    for k, v in parsed.items():
        lk = str(k).lower()
        if lk.startswith(prefix[:5]) and "reason" not in lk and isinstance(v, (int, float, str)):
            logger.warning(f"[警告] 裁判 JSON 字段名漂移 | expected={prefix} | actual={k} | val={v}")
            return _clamp_score(v)
    raise ValueError(f"裁判 JSON 缺少数值字段 {prefix}, keys={list(parsed.keys())}")


def _parse_judge_json(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if match:
            return json.loads(match.group(0))
        raise


def build_rule_evaluator():
    """规则门禁评估器: 非空/无兜底错误/拒答题关键词/无内部引用泄露."""

    def rule_gate_evaluator(
        *,
        input: Any,
        output: Any,
        expected_output: Any,
        metadata: dict[str, Any] | None,
        **kwargs: Any,
    ) -> list[Evaluation]:
        out = output if isinstance(output, dict) else {"response": str(output or "")}
        answer = str(out.get("response") or "").strip()
        err = str(out.get("error") or "").strip()
        is_unanswerable = bool((metadata or {}).get("is_unanswerable"))

        has_fallback = any(kw in answer for kw in FALLBACK_ERROR_KEYWORDS)
        non_empty_ok = bool(answer) and not err and not has_fallback
        no_leak_ok = not bool(_INTERNAL_REF_LEAK_RE.search(answer))

        evals: list[Evaluation] = [
            Evaluation(
                name="rule_non_empty",
                value=1.0 if non_empty_ok else 0.0,
                comment="OK" if non_empty_ok else f"empty/error/fallback (err={err!r})",
            ),
            Evaluation(
                name="rule_no_ref_leak",
                value=1.0 if no_leak_ok else 0.0,
                comment="OK" if no_leak_ok else "泄露了“参考内容第N条”措辞",
            ),
        ]

        if is_unanswerable:
            refusal_ok = any(kw in answer for kw in REFUSAL_KEYWORDS)
            evals.append(
                Evaluation(
                    name="rule_refusal_pass",
                    value=1.0 if refusal_ok else 0.0,
                    comment="正确拒答" if refusal_ok else "未命中拒答关键词",
                )
            )
        return evals

    return rule_gate_evaluator


def build_llm_judge_evaluator(judge_model: str):
    """LLM 裁判评估器: 使用 JUDGE_MODEL 独立裁判客户端 (json_mode=True) 评忠实度与正确性."""
    judge_llm = get_judge_llm_client(model=judge_model, json_mode=True)

    def llm_judge_evaluator(
        *,
        input: Any,
        output: Any,
        expected_output: Any,
        metadata: dict[str, Any] | None,
        **kwargs: Any,
    ) -> list[Evaluation]:
        question = (
            str(input.get("question") or "")
            if isinstance(input, dict)
            else str(input or "")
        )
        ground_truth = _extract_ground_truth(expected_output)
        out = output if isinstance(output, dict) else {"response": str(output or "")}
        answer = str(out.get("response") or "").strip()
        contexts: list[str] = list(out.get("retrieved_contexts") or [])
        is_unanswerable = bool((metadata or {}).get("is_unanswerable"))

        if not answer:
            return [
                Evaluation(name="faithfulness", value=0.0, comment="空回答"),
                Evaluation(name="correctness", value=0.0, comment="空回答"),
            ]

        ctx_text = "\n\n".join(
            f"[片段{i}] {c[:900]}" for i, c in enumerate(contexts[:10], start=1)
        ) or "（无检索上下文）"

        prompt = _JUDGE_PROMPT_TEMPLATE.format(
            question=question,
            is_unanswerable="是" if is_unanswerable else "否",
            contexts=ctx_text,
            ground_truth=ground_truth,
            answer=answer,
        )

        last_err = ""
        for attempt in range(3):
            try:
                resp = judge_llm.invoke([HumanMessage(content=prompt)])
                raw = getattr(resp, "content", str(resp))
                parsed = _parse_judge_json(str(raw))
                faith = _extract_score_value(parsed, "faithfulness")
                corr = _extract_score_value(parsed, "correctness")
                faith_reason = str(parsed.get("faithfulness_reason") or "")
                # 极端护栏: 裁判偶尔把 1.0 误写为 0.0 却在理由中明确写了“无编造”且 correctness>=0.9, 重试一次核验
                if faith == 0.0 and corr >= 0.9 and "无编造" in faith_reason and attempt < 2:
                    logger.warning(
                        f"[警告] 检测到裁判分数与理由自相矛盾 (faith=0.0 但理由含'无编造'), 重试核验"
                    )
                    continue
                return [
                    Evaluation(
                        name="faithfulness",
                        value=faith,
                        comment=faith_reason[:200],
                        metadata={"judge_model": judge_model},
                    ),
                    Evaluation(
                        name="correctness",
                        value=corr,
                        comment=str(parsed.get("correctness_reason") or "")[:200],
                        metadata={"judge_model": judge_model},
                    ),
                ]
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    f"[警告] Langfuse 裁判打分重试 ({attempt + 1}/3) | error={last_err}"
                )

        return [
            Evaluation(name="faithfulness", value=0.0, comment=f"judge_error: {last_err[:120]}"),
            Evaluation(name="correctness", value=0.0, comment=f"judge_error: {last_err[:120]}"),
        ]

    return llm_judge_evaluator


def build_run_evaluator():
    """实验级汇总评估器: 计算平均忠实度、正确性、规则通过率与平均延迟."""

    def aggregate_run_evaluator(*, item_results: list[Any], **kwargs: Any) -> list[Evaluation]:
        if not item_results:
            return []
        metric_buckets: dict[str, list[float]] = {
            "faithfulness": [],
            "correctness": [],
            "rule_non_empty": [],
            "rule_no_ref_leak": [],
            "rule_refusal_pass": [],
        }
        latencies: list[float] = []

        for item_res in item_results:
            out = getattr(item_res, "output", None)
            if isinstance(out, dict) and isinstance(out.get("latency_s"), (int, float)):
                latencies.append(float(out["latency_s"]))
            for ev in getattr(item_res, "evaluations", None) or []:
                ev_name = getattr(ev, "name", None)
                ev_val = getattr(ev, "value", None)
                if ev_name in metric_buckets and isinstance(ev_val, (int, float)):
                    metric_buckets[ev_name].append(float(ev_val))

        summary_evals: list[Evaluation] = []
        for m_name, vals in metric_buckets.items():
            if vals:
                avg = round(sum(vals) / len(vals), 4)
                summary_evals.append(
                    Evaluation(
                        name=f"avg_{m_name}",
                        value=avg,
                        comment=f"n={len(vals)}",
                    )
                )
        if latencies:
            summary_evals.append(
                Evaluation(
                    name="avg_latency_s",
                    value=round(sum(latencies) / len(latencies), 3),
                    comment=f"n={len(latencies)}",
                )
            )
        return summary_evals

    return aggregate_run_evaluator


def run_langfuse_experiment_gate(
    *,
    dataset_name: str,
    run_name: str,
    description: str,
    judge_model: str,
    max_concurrency: int,
    baseline_json: Path | None,
    min_score_delta: float,
    max_latency_ratio: float,
    output_dir: Path,
) -> tuple[int, dict[str, Any]]:
    """执行 Langfuse Dataset 实验并校验发版门禁."""
    if not check_langfuse_auth():
        raise RuntimeError("Langfuse 未启用或鉴权失败, 无法运行实验")

    client = get_langfuse_client()
    if client is None:
        raise RuntimeError("无法获取 Langfuse 客户端实例")

    dataset = client.get_dataset(dataset_name)
    if not dataset.items:
        raise RuntimeError(f"Langfuse Dataset {dataset_name!r} 为空, 请先运行 sync_langfuse_dataset.py")

    cfg_snapshot = snapshot_rag_config(judge_model)
    counter = {"idx": 0}

    def rag_task(*, item: Any, **kwargs: Any) -> dict[str, Any]:
        counter["idx"] += 1
        idx = counter["idx"]
        question = _extract_question(item)
        meta = item["metadata"] if isinstance(item, dict) else getattr(item, "metadata", None)
        sample_id = (meta or {}).get("sample_id", f"Q{idx:02d}")
        print(
            f"[EXP {idx:02d}/{len(dataset.items):02d}] ({sample_id}) {question[:50]}...",
            flush=True,
        )
        # run_experiment() 内部已建立顶层 Trace 并关联 dataset item, 这里仅透传 callbacks
        result = run_rag_pipeline_for_sample(
            question,
            tag=run_name,
            index=idx,
            user_id="langfuse-exp",
            attach_trace_context=False,
        )
        print(
            f"           -> latency={result['latency_s']:.2f}s | ctx={len(result['retrieved_contexts'])} "
            f"| ans_len={len(result['response'])}",
            flush=True,
        )
        return {
            "response": result["response"],
            "retrieved_contexts": result["retrieved_contexts"],
            "item_names": result["item_names"],
            "milvus_count": result["milvus_count"],
            "web_count": result["web_count"],
            "latency_s": result["latency_s"],
            "error": result["error"],
        }

    print("=" * 84)
    print(
        f"Langfuse Experiment 启动 | dataset={dataset_name} ({len(dataset.items)}题) "
        f"| run_name={run_name} | judge={judge_model} | concurrency={max_concurrency}"
    )
    print("=" * 84)

    exp_result = dataset.run_experiment(
        name=run_name,
        run_name=run_name,
        description=description or f"Release gate run ({run_name}) with judge={judge_model}",
        task=rag_task,
        evaluators=[build_rule_evaluator(), build_llm_judge_evaluator(judge_model)],
        run_evaluators=[build_run_evaluator()],
        max_concurrency=max_concurrency,
        metadata={
            "dataset_name": dataset_name,
            "judge_model": judge_model,
            "release": cfg_snapshot["langfuse_release"],
            "web_mcp_enable": cfg_snapshot["web_mcp_enable"],
            "chunk_max_size": cfg_snapshot["chunk_max_size"],
            "node_rrf_top_k": cfg_snapshot["node_rrf_top_k"],
            "rerank_min_top_k": cfg_snapshot["rerank_min_top_k"],
        },
    )

    flush_langfuse()
    residue = check_or_clean_mongo_eval_residue(prefix="eval_", clean=False)

    # 提取 Run 级汇总指标
    run_metrics: dict[str, float] = {}
    for ev in getattr(exp_result, "run_evaluations", None) or []:
        ev_name = getattr(ev, "name", None)
        ev_val = getattr(ev, "value", None)
        if ev_name and isinstance(ev_val, (int, float)):
            run_metrics[ev_name] = float(ev_val)

    # 发版硬门禁判定 (对比基线 JSON)
    gate_passed = True
    gate_checks: list[str] = []
    if baseline_json is not None:
        if not baseline_json.is_file():
            raise FileNotFoundError(f"基线实验存档不存在: {baseline_json}")
        base_data = json.loads(baseline_json.read_text(encoding="utf-8"))

        # 门禁 1 & 2: 同数据集 + 同裁判模型
        if base_data.get("dataset_name") != dataset_name:
            gate_passed = False
            gate_checks.append(
                f"FAIL dataset 不一致: base={base_data.get('dataset_name')} vs cur={dataset_name}"
            )
        if base_data.get("judge_model") != judge_model:
            gate_passed = False
            gate_checks.append(
                f"FAIL judge_model 不一致: base={base_data.get('judge_model')} vs cur={judge_model}"
            )

        base_metrics = base_data.get("run_metrics") or {}
        for m in ("avg_faithfulness", "avg_correctness", "avg_rule_non_empty"):
            if m in base_metrics and m in run_metrics:
                diff = round(run_metrics[m] - base_metrics[m], 4)
                ok = diff >= min_score_delta
                if not ok:
                    gate_passed = False
                gate_checks.append(
                    f"{'PASS' if ok else 'FAIL'} {m}: cur={run_metrics[m]:.4f} "
                    f"vs base={base_metrics[m]:.4f} (delta={diff:+.4f}, min={min_score_delta:+.4f})"
                )

        if "avg_latency_s" in base_metrics and "avg_latency_s" in run_metrics:
            ratio = run_metrics["avg_latency_s"] / max(base_metrics["avg_latency_s"], 1e-6)
            ok = ratio <= max_latency_ratio
            if not ok:
                gate_passed = False
            gate_checks.append(
                f"{'PASS' if ok else 'FAIL'} avg_latency_s: cur={run_metrics['avg_latency_s']:.2f}s "
                f"vs base={base_metrics['avg_latency_s']:.2f}s (ratio={ratio:.2f}x, max={max_latency_ratio:.2f}x)"
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    summary_payload: dict[str, Any] = {
        "dataset_name": dataset_name,
        "run_name": run_name,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "judge_model": judge_model,
        "item_count": len(dataset.items),
        "dataset_run_id": getattr(exp_result, "experiment_id", None) or getattr(exp_result, "dataset_run_id", None),
        "dataset_run_url": getattr(exp_result, "experiment_url", None) or getattr(exp_result, "dataset_run_url", None),
        "run_metrics": run_metrics,
        "gate_passed": gate_passed,
        "gate_checks": gate_checks,
        "mongo_eval_residue": residue,
        "config": cfg_snapshot,
    }
    out_file = output_dir / f"langfuse_exp_{run_name}.json"
    out_file.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("=" * 84)
    print(f"Langfuse Experiment 完成 | run_name={run_name}")
    print(f"  - Run Metrics:        {run_metrics}")
    print(f"  - Dataset Run URL:    {summary_payload['dataset_run_url']}")
    print(f"  - MongoDB eval_* 残留: {residue}")
    if gate_checks:
        print("  - 发版门禁判定:")
        for line in gate_checks:
            print(f"      * {line}")
        print(f"  - 最终放行结论:       {'PASS (允许发版)' if gate_passed else 'BLOCK (拦截发版)'}")
    print(f"  - 本地存档:           {out_file}")
    print("=" * 84)
    return (0 if gate_passed else 1), summary_payload


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Langfuse Datasets 实验运行与发版回归门禁")
    parser.add_argument("--dataset-name", type=str, default="kb-golden-v1")
    parser.add_argument("--run-name", type=str, required=True, help="实验运行名称 (如 gate-baseline-v1)")
    parser.add_argument("--description", type=str, default="", help="实验说明")
    parser.add_argument("--judge-model", type=str, default=None, help="裁判模型名 (默认读 JUDGE_MODEL)")
    parser.add_argument("--max-concurrency", type=int, default=1, help="并发执行数 (本地 CPU 模型建议 1)")
    parser.add_argument("--baseline-json", type=Path, default=None, help="基线实验 JSON 路径, 传入时启用门禁比对")
    parser.add_argument("--min-score-delta", type=float, default=-0.02, help="允许的质量分最大容忍波动 (默认 -0.02)")
    parser.add_argument("--max-latency-ratio", type=float, default=1.20, help="允许的平均延迟最大增幅倍率 (默认 1.20)")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    judge_model = get_eval_judge_model(args.judge_model)
    try:
        code, _ = run_langfuse_experiment_gate(
            dataset_name=args.dataset_name,
            run_name=args.run_name,
            description=args.description,
            judge_model=judge_model,
            max_concurrency=args.max_concurrency,
            baseline_json=args.baseline_json,
            min_score_delta=args.min_score_delta,
            max_latency_ratio=args.max_latency_ratio,
            output_dir=args.output_dir,
        )
        return code
    except Exception as exc:
        logger.exception(f"[错误] Langfuse 实验执行失败: {exc}")
        flush_langfuse()
        return 1


if __name__ == "__main__":
    sys.exit(main())
