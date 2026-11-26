"""反例集合：用具体数据展示两类经典错误，并验证正确实现如何拦截。

运行：python3 scripts/demo_counterexamples.py

反例 1（跨元素误匹配）
    文档 models = [{color: black, brand: Nimbus},
                  {color: white, brand: Aurora}]
    查询 color=black AND brand=Aurora，策略 same_element。
    两个值在文档里都存在，但不在同一个元素上 —— 朴素地对两个 posting
    做文档级求交会错误命中。

反例 2（重排后留下过时索引项）
    把数组元素顺序重排后，若索引只做追加/不删除旧位置，就会同时产生
    假阳性（查到已移走的位置）和假阴性（漏掉新位置上的值）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from docstore import DocumentStore, PositionalIndex
from docstore.store import ANY_ELEMENT, SAME_ELEMENT

P2 = {
    "name": "云野平板 S2",
    "models": [
        {"color": "black", "brand": "Nimbus", "storage": 64},
        {"color": "white", "brand": "Aurora", "storage": 256},
    ],
}
P1 = {
    "name": "星环手机 X1",
    "models": [
        {"color": "black", "brand": "Aurora", "storage": 256},
        {"color": "blue", "brand": "Aurora", "storage": 512},
    ],
}
PREDS = [
    {"field": "models.color", "value": "black"},
    {"field": "models.brand", "value": "Aurora"},
]


def demo_cross_element() -> None:
    print("=" * 76)
    print("反例 1：跨元素误匹配（color=black 与 brand=Aurora 位于不同元素）")
    print("=" * 76)
    store = DocumentStore()
    store.create_index("idx", ["models.color", "models.brand"])
    store.put("p1", P1)  # 同元素真命中
    store.put("p2", P2)  # 跨元素陷阱

    # ---- 位置索引 ----
    pos = store.indices["idx"].positional
    black = pos.lookup("models.color", "black")
    aurora = pos.lookup("models.brand", "Aurora")
    print("\n[位置索引] posting 成员 = (文档id, 元素位置)")
    print(f"  models.color=black  -> {sorted(black)}")
    print(f"  models.brand=Aurora -> {sorted(aurora)}")
    naive = {d for d, _ in black} & {d for d, _ in aurora}
    print(f"  ✗ 朴素文档级求交（丢掉位置）-> {sorted(naive)}，错误包含 p2")
    same_pos = {
        d for d, p in black
        if (d, p) in aurora  # 位置必须相同：同一元素
    }
    print(f"  ✓ 带位置求交 (d,p)∈两个posting -> {sorted(same_pos)}，只剩 p1")

    # ---- 候选索引 ----
    cand = store.indices["idx"].candidate
    c_black = cand.lookup("models.color", "black")
    c_aurora = cand.lookup("models.brand", "Aurora")
    print("\n[候选索引] posting 成员 = 文档id（结构上不保留元素位置）")
    print(f"  models.color=black  -> {sorted(c_black)}")
    print(f"  models.brand=Aurora -> {sorted(c_aurora)}")
    inter = c_black & c_aurora
    print(f"  ✗ 直接把交集当结果 -> {sorted(inter)}，p2 被跨元素误匹配")
    print("  ✓ 正确做法：交集只作为候选，回读文档用 evaluate() 做同元素校验")

    # ---- 端到端核对 ----
    for route in ("positional", "candidate"):
        ex = store.query(PREDS, strategy=SAME_ELEMENT, route=route)
        ex_any = store.query(PREDS, strategy=ANY_ELEMENT, route=route)
        print(f"\n  端到端 [{route}] same_element 结果 = {ex['results']} "
              f"（真值核对 {'通过' if ex['verified'] else '失败'}）")
        print(f"  端到端 [{route}] any_element  结果 = {ex_any['results']} "
              f"（放宽语义后 p2 合法命中，核对 {'通过' if ex_any['verified'] else '失败'}）")
    assert store.query(PREDS, SAME_ELEMENT, "positional")["results"] == ["p1"]
    assert store.query(PREDS, SAME_ELEMENT, "candidate")["results"] == ["p1"]
    assert store.query(PREDS, ANY_ELEMENT, "candidate")["results"] == ["p1", "p2"]


def build_naive_stale_index() -> PositionalIndex:
    """故意构造一个 "只追加、不删除" 的索引，模拟重排后留下过时项。"""
    idx = PositionalIndex("naive", ("models.color",))
    # 第一次写入：black 在位置 0
    idx.postings.setdefault(
        ("models.color", ("str", "black")), set()
    ).add(("d", (0,)))
    idx.postings.setdefault(
        ("models.color", ("str", "white")), set()
    ).add(("d", (1,)))
    # 重排（数组倒序）后只追加新位置，不清理旧位置 —— 错误做法
    idx.postings[("models.color", ("str", "black"))].add(("d", (1,)))
    idx.postings[("models.color", ("str", "white"))].add(("d", (0,)))
    return idx


def demo_stale_entries() -> None:
    print("\n" + "=" * 76)
    print("反例 2：数组重排后留下过时索引项（只追加不删除的错误实现）")
    print("=" * 76)
    naive = build_naive_stale_index()
    print("\n  重排后真实文档：models[0].color=white, models[1].color=black")
    print(f"  朴素索引 black posting = {sorted(naive.lookup('models.color', 'black'))}")
    print(f"  朴素索引 white posting = {sorted(naive.lookup('models.color', 'white'))}")
    print("  ✗ 假阳性：black 仍声称位置 0 命中（实际已移到位置 1）")
    print("  ✗ 同一 posting 混入新旧两套位置，索引项规模虚增且无法收敛")

    # 正确实现：差量更新
    store = DocumentStore()
    store.create_index("idx", ["models.color"])
    before = {
        "models": [{"color": "black"}, {"color": "white"}],
    }
    after = {
        "models": [{"color": "white"}, {"color": "black"}],
    }
    store.put("d", before)
    pair = store.indices["idx"]
    pair.positional.reset_stats()
    pair.candidate.reset_stats()
    store.put("d", after)  # 整体替换，内部走 apply_diff

    pos = pair.positional
    print("\n[正确实现] 差量更新后的位置索引")
    print(f"  black posting = {sorted(pos.lookup('models.color', 'black'))}（只剩新位置 1）")
    print(f"  white posting = {sorted(pos.lookup('models.color', 'white'))}（只剩新位置 0）")
    print(f"  本次写入：位置索引 +{pos.member_adds}/-{pos.member_removes}，"
          f"候选索引 +{pair.candidate.member_adds}/-{pair.candidate.member_removes}")

    # 重排后查询必须与全表扫描真值一致
    for value in ("black", "white"):
        ex = store.query(
            [{"field": "models.color", "value": value}], SAME_ELEMENT, "positional"
        )
        assert ex["verified"] and ex["results"] == ["d"], (value, ex)
    print("  ✓ 重排后两次查询均与全表扫描真值一致，无过时索引项残留")

    # 孤儿成员检查：索引中不允许存在任何已不存在的 (doc, position)
    all_members = {m for bucket in pos.postings.values() for m in bucket}
    assert all_members == {("d", (0,)), ("d", (1,))}
    print("  ✓ 全索引成员集合恰好等于当前文档的真实位置，无孤儿成员")


if __name__ == "__main__":
    demo_cross_element()
    demo_stale_entries()
    print("\n全部反例验证通过 ✓")
