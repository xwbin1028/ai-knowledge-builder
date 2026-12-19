"""
同步黄金考卷与 Bad Cases 至 Langfuse Datasets (批次三 3-D1).

运行示例:
    .venv\\Scripts\\python.exe -m eval.sync_langfuse_dataset --dataset-name kb-golden-v1
    .venv\\Scripts\\python.exe -m eval.sync_langfuse_dataset --dataset-name kb-golden-v1 --bad-cases-csv eval/results/bad_cases_baseline-v1a.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.shared.runtime.logger import logger
from app.shared.runtime.observability import (
    check_langfuse_auth,
    flush_langfuse,
    get_langfuse_client,
)
from eval.common import DEFAULT_QA_CSV, load_qa_dataset


def sync_golden_dataset(
    *,
    dataset_name: str,
    csv_path: Path,
    dataset_version: str = "qa-v1",
    bad_cases_csv: Path | None = None,
    bad_cases_dataset: str | None = None,
) -> dict[str, int]:
    """幂等创建 Langfuse Dataset 并同步全部黄金考卷 (及可选 Bad Cases)."""
    if not check_langfuse_auth():
        raise RuntimeError("Langfuse 未启用或鉴权失败, 无法同步 Dataset")

    client = get_langfuse_client()
    if client is None:
        raise RuntimeError("无法获取 Langfuse 客户端实例")

    qa_items = load_qa_dataset(csv_path=csv_path)
    if not qa_items:
        raise ValueError(f"考卷为空: {csv_path}")

    # 1. 幂等创建/更新黄金数据集
    client.create_dataset(
        name=dataset_name,
        description=(
            f"AI Knowledge Builder 固定黄金评测集 ({dataset_version}, "
            f"{len(qa_items)} 题, 覆盖 Brother HAK 180烫金机 与 华为显示器 B3-243H)"
        ),
        metadata={
            "dataset_version": dataset_version,
            "source_csv": str(csv_path.relative_to(PROJECT_ROOT)),
            "sample_count": len(qa_items),
        },
    )

    # 2. 使用确定性 item id 幂等写入每道题
    synced_golden = 0
    for item in qa_items:
        item_id = f"{dataset_name}-{item['id'].lower()}"
        client.create_dataset_item(
            id=item_id,
            dataset_name=dataset_name,
            input={"question": item["question"]},
            expected_output={"ground_truth": item["ground_truth"]},
            metadata={
                "sample_id": item["id"],
                "source": item["source"],
                "category": item["category"],
                "is_unanswerable": item["is_unanswerable"],
                "dataset_version": dataset_version,
            },
        )
        synced_golden += 1

    # 3. 可选: 将筛选出的 Bad Cases 同步至独立坏例回归集 (保持黄金集不被篡改!)
    synced_bad = 0
    if bad_cases_csv is not None and bad_cases_csv.is_file():
        target_bad_ds = bad_cases_dataset or f"{dataset_name}-badcases"
        with bad_cases_csv.open("r", encoding="utf-8-sig", newline="") as fp:
            bad_rows = list(csv.DictReader(fp))
        if bad_rows:
            client.create_dataset(
                name=target_bad_ds,
                description=f"从 {bad_cases_csv.name} 沉淀的坏例专项回归集",
                metadata={"origin_file": bad_cases_csv.name, "count": len(bad_rows)},
            )
            for idx, row in enumerate(bad_rows, start=1):
                sid = str(row.get("sample_id") or f"B{idx:02d}").lower()
                client.create_dataset_item(
                    id=f"{target_bad_ds}-{sid}",
                    dataset_name=target_bad_ds,
                    input={"question": row.get("user_input", "")},
                    expected_output={"ground_truth": row.get("reference", "")},
                    metadata={
                        "sample_id": row.get("sample_id", ""),
                        "source": row.get("source", ""),
                        "category": row.get("category", "bad_case"),
                        "is_unanswerable": str(row.get("is_unanswerable", "")).lower() == "true",
                        "bad_reasons": row.get("bad_reasons", ""),
                    },
                )
                synced_bad += 1

    flush_langfuse()

    # 4. 回读校验条目数
    ds = client.get_dataset(dataset_name)
    verified_count = len(ds.items)
    print("=" * 78)
    print(f"Langfuse Dataset 同步完成 | dataset={dataset_name}")
    print(f"  - 黄金考卷写入: {synced_golden} 条 | 服务端回读核验: {verified_count} 条")
    if bad_cases_csv is not None:
        print(
            f"  - 坏例回归集写入: {synced_bad} 条 "
            f"(dataset={bad_cases_dataset or f'{dataset_name}-badcases'})"
        )
    print("=" * 78)
    return {"golden_synced": synced_golden, "golden_verified": verified_count, "bad_synced": synced_bad}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="同步黄金考卷与坏例至 Langfuse Datasets")
    parser.add_argument("--dataset-name", type=str, default="kb-golden-v1")
    parser.add_argument("--csv", type=Path, default=DEFAULT_QA_CSV)
    parser.add_argument("--version", type=str, default="qa-v1")
    parser.add_argument("--bad-cases-csv", type=Path, default=None)
    parser.add_argument("--bad-cases-dataset", type=str, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        sync_golden_dataset(
            dataset_name=args.dataset_name,
            csv_path=args.csv,
            dataset_version=args.version,
            bad_cases_csv=args.bad_cases_csv,
            bad_cases_dataset=args.bad_cases_dataset,
        )
        return 0
    except Exception as exc:
        logger.exception(f"[错误] 同步 Langfuse Dataset 失败: {exc}")
        flush_langfuse()
        return 1


if __name__ == "__main__":
    sys.exit(main())
