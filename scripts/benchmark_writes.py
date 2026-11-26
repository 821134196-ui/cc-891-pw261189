"""写入开销基准：同一工作负载下对比位置索引与候选索引。

工作负载：
1. 批量插入 N 个文档（每个含 k 个数组元素，部分值重复）；
2. 纯数组重排（只改变元素顺序，值的多重集不变）；
3. 更新一个元素的值；
4. 删除一个文档。

关键结论（脚本会打印出来验证）：

* **纯重排**时，候选索引的写计数为 0 —— 它只存 "文档是否含某值"，
  顺序与它无关；位置索引则要把位置变化体现为删除旧成员 + 写入新成员；
* **插入**时，位置索引为每个元素的每个字段写一个成员；候选索引对
  同文档同值去重，成员数不超过文档数；
* 候选索引省下的写入代价是：same_element 查询无法在索引层完成，
  必须回读文档，否则跨元素误匹配（见 demo_counterexamples.py）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docstore import DocumentStore
from docstore.indices import BaseIndex


def make_doc(doc_id: str, k: int) -> dict:
    return {
        "name": doc_id,
        "models": [
            {"color": "black" if i % 2 == 0 else "blue", "brand": "Aurora"}
            for i in range(k)
        ],
    }


def describe(index: BaseIndex) -> dict:
    return {
        "索引项数": index.entry_count,
        "posting桶": index.posting_count,
        "累计写入": index.member_adds,
        "累计删除": index.member_removes,
        "重复合并": index.duplicate_adds,
    }


def run(n_docs: int = 20, k: int = 4) -> None:
    store = DocumentStore(array_cap=k + 2)
    store.create_index("idx", ["models.color", "models.brand"])
    pair = store.indices["idx"]

    print("=" * 72)
    print(f"工作负载：{n_docs} 个文档 × 每文档 {k} 个数组元素（color 两值交替，brand 全相同）")
    print("=" * 72)

    # 阶段 1：插入
    for i in range(n_docs):
        store.put(f"d{i}", make_doc(f"d{i}", k))
    print("\n[阶段1] 批量插入后")
    print(f"  位置索引：{describe(pair.positional)}")
    print(f"  候选索引：{describe(pair.candidate)}")
    pos_per_doc = pair.positional.entry_count / n_docs
    cand_per_doc = pair.candidate.entry_count / n_docs
    print(f"  → 每文档索引项：位置 {pos_per_doc:.1f}（≈字段数×元素数），"
          f"候选 {cand_per_doc:.1f}（只按不同值计）")

    # 阶段 2：纯重排（倒序），值多重集不变
    pair.positional.reset_stats()
    pair.candidate.reset_stats()
    target_id = "d0"
    doc = store.docs[target_id]
    reordered = dict(doc)
    reordered["models"] = list(reversed(doc["models"]))
    store.put(target_id, reordered)
    print("\n[阶段2] 单文档纯数组重排（倒序，值不变）")
    print(f"  位置索引：写入 {pair.positional.member_adds}，删除 {pair.positional.member_removes}")
    print(f"  候选索引：写入 {pair.candidate.member_adds}，删除 {pair.candidate.member_removes}")
    assert pair.candidate.member_adds == 0 and pair.candidate.member_removes == 0, \
        "候选索引在纯重排时不应有任何写入"
    print("  → 候选索引零写入；位置索引按位置差量删除/重写，索引项总数不变")

    # 阶段 3：更新一个元素的值
    pair.positional.reset_stats()
    pair.candidate.reset_stats()
    doc = store.docs[target_id]
    updated = {**doc, "models": [dict(m) for m in doc["models"]]}
    updated["models"][0]["color"] = "red"
    store.put(target_id, updated)
    print("\n[阶段3] 更新单元素 color=red")
    print(f"  位置索引：写入 {pair.positional.member_adds}，删除 {pair.positional.member_removes}")
    print(f"  候选索引：写入 {pair.candidate.member_adds}，删除 {pair.candidate.member_removes}")

    # 阶段 4：删除文档
    pair.positional.reset_stats()
    pair.candidate.reset_stats()
    store.delete(target_id)
    print("\n[阶段4] 删除一个文档")
    print(f"  位置索引：删除 {pair.positional.member_removes} 个带位置成员")
    print(f"  候选索引：删除 {pair.candidate.member_removes} 个文档候选成员")

    print("\n" + "=" * 72)
    print("结论：候选索引写入更便宜（重排零成本、同值去重），但它的 posting")
    print("无法区分元素位置；位置索引写入更贵，却能在索引层直接求交判定")
    print("same_element。两条路线都必须配合回读/位置校验防止跨元素误匹配。")
    print("=" * 72)


if __name__ == "__main__":
    run()
