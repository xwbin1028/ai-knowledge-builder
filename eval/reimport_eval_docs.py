"""
评测文档快速重切分并覆盖入库脚本 (供批次三 3-C2 使用).

说明:
    - 直接复用本地 output/ 中已通过 MinerU 解析且含 MinIO 图片链接的 *_new.md 文件,
      按当前环境变量 (CHUNK_MAX_SIZE / CHUNK_SIZE / CHUNK_MIN / CHUNK_OVERLAP)
      重新执行 split_document -> generate_chunk_embeddings -> index_chunks,
      跳过重复 PDF 解析与 VL 图片摘要.
    - 保留 ai_kb_item_names 中已有的标准 item_name, 不触发 delete+insert 竞态,
      并在入库结束后执行 Milvus flush() 与 Strong 一致性核验.

运行示例:
    $env:CHUNK_MAX_SIZE='500'; $env:CHUNK_SIZE='400'; $env:CHUNK_MIN='100'; $env:CHUNK_OVERLAP='50'
    .venv\\Scripts\\python.exe -m eval.reimport_eval_docs
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.constants import split_constants
from app.infra.llm.providers import llm_provider
from app.infra.vectorstore.milvus_gateway import milvus_gateway
from app.process.import_.agent.state import create_default_state
from app.rag.import_.embedding_service import generate_chunk_embeddings
from app.rag.import_.index_service import index_chunks
from app.rag.import_.split_document import split_document

DEFAULT_EVAL_DOCS: list[dict[str, str]] = [
    {
        "file_title": "hak180使用说明书",
        "md_path": str(
            PROJECT_ROOT
            / "output"
            / "20261205"
            / "7303a450-167a-4e7d-8944-844c5c5b04b9"
            / "hak180使用说明书"
            / "hak180使用说明书_new.md"
        ),
    },
    {
        "file_title": "华为显示器 B3-243H 用户指南-(SSNB-24BZ,01,zh-cn)",
        "md_path": str(
            PROJECT_ROOT
            / "output"
            / "20261216"
            / "fbe42872-5b5c-4cd8-81fe-8e589ec2e78c"
            / "华为显示器 B3-243H 用户指南-(SSNB-24BZ,01,zh-cn)"
            / "华为显示器 B3-243H 用户指南-(SSNB-24BZ,01,zh-cn)_new.md"
        ),
    },
]


def _lookup_existing_item_name(file_title: str) -> str:
    """从 ai_kb_item_names 读取已入库的标准 item_name, 避免重复调用 LLM 识别造成漂移."""
    client = milvus_gateway.client
    escaped = file_title.replace("\\", "\\\\").replace("'", "\\'")
    rows = client.query(
        collection_name=milvus_gateway.item_name_collection,
        filter=f"file_title == '{escaped}'",
        output_fields=["file_title", "item_name"],
        consistency_level="Strong",
        limit=10,
    )
    if not rows:
        raise RuntimeError(
            f"ai_kb_item_names 中未找到 file_title={file_title!r}, 请先确认文档已入库"
        )
    return str(rows[0]["item_name"])


def reimport_documents(docs: list[dict[str, str]], dry_run: bool = False) -> None:
    print("=" * 80)
    print(
        "评测文档重切分入库 | "
        f"CHUNK_MAX_SIZE={split_constants.CHUNK_MAX_SIZE} | "
        f"CHUNK_SIZE={split_constants.CHUNK_SIZE} | "
        f"CHUNK_MIN={split_constants.CHUNK_MIN} | "
        f"CHUNK_OVERLAP={split_constants.CHUNK_OVERLAP} | dry_run={dry_run}"
    )
    print("=" * 80)

    client = milvus_gateway.client
    for spec in docs:
        file_title = spec["file_title"]
        md_path = Path(spec["md_path"])
        if not md_path.is_file():
            raise FileNotFoundError(f"未找到 Markdown 文件: {md_path}")

        item_name = _lookup_existing_item_name(file_title)
        t0 = time.perf_counter()

        state: dict[str, Any] = create_default_state(
            task_id=f"reimport_{int(time.time())}",
            file_title=file_title,
            md_path=str(md_path),
            item_name=item_name,
        )
        state = split_document(state)
        chunks = state["chunks"]
        for c in chunks:
            c["item_name"] = item_name

        token_counts = [
            llm_provider.reranker_str_to_tokens_number(str(c.get("content") or ""))
            for c in chunks
        ]
        over_512 = sum(1 for tk in token_counts if tk > 512)
        over_480 = sum(1 for tk in token_counts if tk > 480)
        print(
            f"[SPLIT] {file_title} (item_name={item_name!r}) | chunks={len(chunks)} "
            f"| max_chars={max(len(c['content']) for c in chunks)} "
            f"| max_tokens={max(token_counts)} | >480toks={over_480} | >512toks={over_512}"
        )
        if dry_run:
            continue

        state = generate_chunk_embeddings(state)
        state = index_chunks(state)
        elapsed = time.perf_counter() - t0
        print(f"[INDEX] {file_title} 覆盖入库完成 | chunks={len(chunks)} | elapsed={elapsed:.1f}s")

    if dry_run:
        return

    # 强制 flush 并用 Strong 一致性核验双集合行数
    client.flush(milvus_gateway.chunks_collection)
    client.flush(milvus_gateway.item_name_collection)

    item_rows = client.query(
        collection_name=milvus_gateway.item_name_collection,
        filter="pk > 0",
        output_fields=["file_title", "item_name"],
        consistency_level="Strong",
        limit=100,
    )
    print("-" * 80)
    print(f"[VERIFY] ai_kb_item_names (Strong) rows = {len(item_rows)}")
    for spec in docs:
        ft = spec["file_title"].replace("\\", "\\\\").replace("'", "\\'")
        chunk_rows = client.query(
            collection_name=milvus_gateway.chunks_collection,
            filter=f"file_title == '{ft}'",
            output_fields=["chunk_id"],
            consistency_level="Strong",
            limit=2000,
        )
        print(f"[VERIFY] ai_knowledge_builder[{spec['file_title']}] (Strong) rows = {len(chunk_rows)}")
    stats = client.get_collection_stats(milvus_gateway.chunks_collection)
    print(f"[VERIFY] ai_knowledge_builder total stats = {stats}")
    print("=" * 80)


def main() -> int:
    parser = argparse.ArgumentParser(description="按当前切分环境变量重导评测文档至 Milvus")
    parser.add_argument("--dry-run", action="store_true", help="仅测试切分与 token 分布, 不写入 Milvus")
    args = parser.parse_args()
    reimport_documents(DEFAULT_EVAL_DOCS, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
