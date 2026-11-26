"""文档库测试：索引正确性、cap 限制、重排无过时项、反例与随机化交叉验证。"""

from __future__ import annotations

import random
import unittest

from docstore import (
    CandidateIndex,
    DocumentStore,
    IndexLimitExceeded,
    NestedArrayError,
    PositionalIndex,
)
from docstore.store import ANY_ELEMENT, SAME_ELEMENT, evaluate

COLORS = ["black", "white", "blue", "red", "silver"]
BRANDS = ["Aurora", "Nimbus", "Vega"]


def rand_doc(rng: random.Random, k: int) -> dict:
    return {
        "category": rng.choice(["phone", "tablet", "laptop"]),
        "tags": rng.sample(["5g", "wifi", "oled", "budget", "dual-sim"], rng.randint(1, 3)),
        "models": [
            {"color": rng.choice(COLORS), "brand": rng.choice(BRANDS),
             "storage": rng.choice([64, 128, 256, 512])}
            for _ in range(k)
        ],
    }


class ValueExpansionTests(unittest.TestCase):
    def test_scalar_and_array_paths(self):
        from docstore.values import iter_keyed_values
        doc = {"a": {"b": 1}, "xs": [{"y": 2}, {"y": 3}], "tags": ["t1", "t2"]}
        self.assertEqual(list(iter_keyed_values(doc, "a.b")), [((), 1)])
        self.assertEqual(
            sorted(iter_keyed_values(doc, "xs.y")),
            [((0,), 2), ((1,), 3)],
        )
        self.assertEqual(
            sorted(iter_keyed_values(doc, "tags")),
            [((0,), "t1"), ((1,), "t2")],
        )

    def test_missing_path_is_skipped(self):
        from docstore.values import iter_keyed_values
        self.assertEqual(list(iter_keyed_values({"a": 1}, "x.y")), [])

    def test_nested_array_rejected(self):
        from docstore.values import iter_keyed_values
        # 叶子数组里嵌套数组
        with self.assertRaises(NestedArrayError):
            list(iter_keyed_values({"xs": [["a"], ["b"]]}, "xs"))
        # 路径中途遇到数组且元素仍是数组
        with self.assertRaises(NestedArrayError):
            list(iter_keyed_values(
                {"xs": [{"ys": [1, 2]}]}, "xs.ys"))
        # 写入路径同样会被拦截（存储层统一包装为 DocumentValidationError）
        from docstore.store import DocumentValidationError
        store = DocumentStore()
        store.create_index("idx", ["xs"])
        with self.assertRaises(DocumentValidationError):
            store.put("d", {"xs": [["a"], ["b"]]})

    def test_compound_index_requires_shared_array_anchor(self):
        from docstore.store import DocumentValidationError
        store = DocumentStore()
        store.create_index("idx", ["models.color", "tags"])
        with self.assertRaises(DocumentValidationError):
            store.put("d", {
                "tags": ["a", "b"],
                "models": [{"color": "black"}],
            })

    def test_type_disambiguating_tokens(self):
        from docstore.values import value_token
        self.assertNotEqual(value_token(True), value_token(1))
        self.assertNotEqual(value_token(1), value_token(1.0))
        self.assertEqual(value_token("a"), value_token("a"))


class CrossElementCounterexampleTests(unittest.TestCase):
    def setUp(self):
        self.store = DocumentStore()
        self.store.create_index("idx", ["models.color", "models.brand"])
        self.store.put("p1", {"models": [
            {"color": "black", "brand": "Aurora"},
            {"color": "blue", "brand": "Aurora"},
        ]})
        self.store.put("p2", {"models": [
            {"color": "black", "brand": "Nimbus"},
            {"color": "white", "brand": "Aurora"},
        ]})
        self.preds = [
            {"field": "models.color", "value": "black"},
            {"field": "models.brand", "value": "Aurora"},
        ]

    def test_positional_index_structure_blocks_false_match(self):
        idx = self.store.indices["idx"].positional
        black = idx.lookup("models.color", "black")
        aurora = idx.lookup("models.brand", "Aurora")
        # 文档级求交会错误包含 p2
        self.assertEqual({d for d, _ in black} & {d for d, _ in aurora}, {"p1", "p2"})
        # 同锚点字段位置语义一致：按 (文档id, 位置) 求交，只剩 p1
        same_element = {
            (d, p) for (d, p) in black if (d, p) in aurora
        }
        self.assertEqual({d for d, _ in same_element}, {"p1"})
        self.assertEqual({p for _, p in same_element}, {(0,)})

    def test_both_routes_same_element_and_any_element(self):
        for route in ("positional", "candidate"):
            same = self.store.query(self.preds, SAME_ELEMENT, route)
            any_el = self.store.query(self.preds, ANY_ELEMENT, route)
            self.assertTrue(same["verified"])
            self.assertTrue(any_el["verified"])
            self.assertEqual(same["results"], ["p1"])
            self.assertEqual(any_el["results"], ["p1", "p2"])
            # 被过滤的 p2 必须给出明确的过滤阶段与原因
            self.assertEqual({r["id"] for r in same["rejected"]}, {"p2"})

    def test_candidate_route_must_read_back(self):
        idx = self.store.indices["idx"].candidate
        # 候选索引自身只能给出文档级交集（含陷阱 p2）
        inter = (idx.lookup("models.color", "black")
                 & idx.lookup("models.brand", "Aurora"))
        self.assertEqual(inter, {"p1", "p2"})
        ex = self.store.query(self.preds, SAME_ELEMENT, "candidate")
        # 回读校验阶段剔除 p2
        self.assertTrue(any(
            r["id"] == "p2" and r["stage"] == "回读文档校验"
            for r in ex["rejected"]
        ))


class ReorderStalenessTests(unittest.TestCase):
    def setUp(self):
        self.store = DocumentStore(array_cap=10)
        # 两个数组锚点不同，必须拆成两个索引（同锚点限制见 DocumentValidationError 测试）
        self.store.create_index("idx_models", ["models.color", "models.brand"])
        self.store.create_index("idx_tags", ["tags"])
        self.doc = {
            "tags": ["a", "b", "c"],
            "models": [
                {"color": "black", "brand": "Aurora"},
                {"color": "white", "brand": "Nimbus"},
                {"color": "blue", "brand": "Vega"},
                {"color": "black", "brand": "Vega"},
            ],
        }
        self.store.put("d", self.doc)
        self.pair = self.store.indices["idx_models"]
        self.tag_pair = self.store.indices["idx_tags"]

    def test_reverse_order_no_stale_members(self):
        before_entries = self.pair.positional.entry_count
        before_tag_entries = self.tag_pair.positional.entry_count
        reordered = {
            "tags": list(reversed(self.doc["tags"])),
            "models": list(reversed([dict(m) for m in self.doc["models"]])),
        }
        self.store.put("d", reordered)
        # 索引项总数不增不减（值的多重集没变）
        self.assertEqual(self.pair.positional.entry_count, before_entries)
        self.assertEqual(self.tag_pair.positional.entry_count, before_tag_entries)
        # 位置 0 上现在是原最后一个元素
        self.assertEqual(
            self.pair.positional.lookup("models.color", "black"),
            {("d", (0,)), ("d", (3,))},
        )
        self.assertEqual(
            self.pair.positional.lookup("models.color", "white"),
            {("d", (2,))},
        )
        # 无孤儿：全部成员都对应当前文档真实 (字段, 位置, 值)
        for pair in (self.pair, self.tag_pair):
            truth = set()
            for fld in pair.fields:
                from docstore.values import iter_keyed_values, value_token
                for positions, val in iter_keyed_values(reordered, fld):
                    truth.add((fld, value_token(val), ("d", positions)))
            got = {
                (fld, token, member)
                for (fld, token), members in pair.positional.postings.items()
                for member in members
            }
            self.assertEqual(got, truth)

    def test_candidate_index_zero_writes_on_pure_reorder(self):
        reordered = {
            "tags": list(reversed(self.doc["tags"])),
            "models": list(reversed([dict(m) for m in self.doc["models"]])),
        }
        self.pair.candidate.reset_stats()
        self.pair.positional.reset_stats()
        self.store.put("d", reordered)
        self.assertEqual(self.pair.candidate.member_adds, 0)
        self.assertEqual(self.pair.candidate.member_removes, 0)
        self.assertGreater(
            self.pair.positional.member_adds + self.pair.positional.member_removes, 0
        )

    def test_queries_still_correct_after_many_reorders(self):
        rng = random.Random(7)
        doc = self.doc
        for _ in range(20):
            doc = {
                "tags": doc["tags"][:],
                "models": [dict(m) for m in doc["models"]],
            }
            rng.shuffle(doc["models"])
            rng.shuffle(doc["tags"])
            self.store.put("d", doc)
            for value in ["black", "white", "blue"]:
                ex = self.store.query(
                    [{"field": "models.color", "value": value}],
                    SAME_ELEMENT, "positional",
                )
                self.assertTrue(ex["verified"])
                self.assertEqual(ex["results"], ["d"])
            # 与真值评估直接对照每个字段的每个值
            for fld in ["models.color", "models.brand", "tags"]:
                vals = {v for _, v in self._walk(doc, fld)}
                for v in vals:
                    ex = self.store.query([{"field": fld, "value": v}],
                                          ANY_ELEMENT, "positional")
                    self.assertTrue(ex["verified"])
            # 不存在的值必须返回空且与真值一致
            ex = self.store.query(
                [{"field": "models.color", "value": "不存在的颜色"}],
                ANY_ELEMENT, "positional")
            self.assertTrue(ex["verified"])
            self.assertEqual(ex["results"], [])

    @staticmethod
    def _walk(doc, path):
        from docstore.values import iter_keyed_values
        return list(iter_keyed_values(doc, path))


class CapTests(unittest.TestCase):
    def test_put_over_cap_rejected_and_index_untouched(self):
        store = DocumentStore(array_cap=3)
        store.create_index("idx", ["models.color"])
        store.put("ok", {"models": [{"color": "a"}, {"color": "b"}]})
        before = store.indices["idx"].positional.entry_count
        with self.assertRaises(IndexLimitExceeded):
            store.put("big", {"models": [{"color": str(i)} for i in range(4)]})
        self.assertNotIn("big", store.docs)
        # 拒绝写入不能污染索引
        self.assertEqual(store.indices["idx"].positional.entry_count, before)

    def test_cap_checked_against_all_indices(self):
        store = DocumentStore(array_cap=2)
        store.create_index("i1", ["models.color"])
        store.create_index("i2", ["tags"])
        with self.assertRaises(IndexLimitExceeded):
            store.put("x", {"tags": ["a", "b", "c"],
                            "models": [{"color": "z"}]})

    def test_raise_cap_then_insert_succeeds(self):
        store = DocumentStore(array_cap=2)
        store.create_index("idx", ["models.color"])
        with self.assertRaises(IndexLimitExceeded):
            store.put("x", {"models": [{"color": str(i)} for i in range(3)]})
        store.set_array_cap(3)
        store.put("x", {"models": [{"color": str(i)} for i in range(3)]})
        self.assertIn("x", store.docs)

    def test_lower_cap_blocked_when_existing_docs_exceed(self):
        store = DocumentStore(array_cap=5)
        store.create_index("idx", ["models.color"])
        store.put("x", {"models": [{"color": str(i)} for i in range(4)]})
        with self.assertRaises(IndexLimitExceeded):
            store.set_array_cap(2)
        self.assertEqual(store.array_cap, 5)


class WriteCostTests(unittest.TestCase):
    def test_candidate_dedupes_repeated_values(self):
        store = DocumentStore(array_cap=8)
        store.create_index("idx", ["models.brand"])
        store.put("d", {"models": [{"brand": "Aurora"}] * 6})
        pair = store.indices["idx"]
        # 位置索引：6 个带位置成员；候选索引：同文档同值只保留 1 个
        self.assertEqual(pair.positional.entry_count, 6)
        self.assertEqual(pair.candidate.entry_count, 1)

    def test_delete_removes_all_members(self):
        store = DocumentStore(array_cap=8)
        store.create_index("idx", ["models.color", "models.brand"])
        store.put("d", {"models": [
            {"color": "black", "brand": "Aurora"},
            {"color": "blue", "brand": "Vega"},
        ]})
        self.assertGreater(store.indices["idx"].positional.entry_count, 0)
        self.assertTrue(store.delete("d"))
        self.assertEqual(store.indices["idx"].positional.entry_count, 0)
        self.assertEqual(store.indices["idx"].candidate.entry_count, 0)
        self.assertFalse(store.delete("d"))


class QueryPlannerTests(unittest.TestCase):
    def setUp(self):
        self.store = DocumentStore()
        self.store.create_index("idx", ["models.color", "category"])
        self.store.put("d1", {"category": "phone", "models": [{"color": "black"}]})
        self.store.put("d2", {"category": "tablet", "models": [{"color": "red"}]})

    def test_uncovered_query_falls_back_to_scan(self):
        ex = self.store.query([{"field": "name", "value": "x"}],
                              SAME_ELEMENT, "positional")
        self.assertIsNone(ex["used_index"])
        self.assertEqual(ex["route"], "collection_scan")
        self.assertTrue(ex["verified"])

    def test_unsupported_op_rejected(self):
        with self.assertRaises(ValueError):
            self.store.query([{"field": "category", "op": "gt", "value": 1}])

    def test_rejected_candidates_carry_reasons(self):
        # 两个谓词在任一文档中都无法同时满足：候选交集为空 -> 集合扫描给出原因
        ex = self.store.query(
            [{"field": "models.color", "value": "black"},
             {"field": "models.color", "value": "red"}],
            SAME_ELEMENT, "candidate",
        )
        self.assertTrue(ex["verified"])
        self.assertEqual(ex["results"], [])
        self.assertTrue(ex["rejected"])
        self.assertTrue(all(r["reason"] for r in ex["rejected"]))

        # 候选交集非空但回读校验失败的场景（跨元素陷阱）
        trap = DocumentStore()
        trap.create_index("idx", ["models.color", "models.brand"])
        trap.put("p2", {"models": [
            {"color": "black", "brand": "Nimbus"},
            {"color": "white", "brand": "Aurora"},
        ]})
        ex2 = trap.query(
            [{"field": "models.color", "value": "black"},
             {"field": "models.brand", "value": "Aurora"}],
            SAME_ELEMENT, "candidate",
        )
        self.assertEqual(ex2["results"], [])
        self.assertTrue(any(
            r["stage"] == "回读文档校验" for r in ex2["rejected"]
        ))


class FuzzCrossValidationTests(unittest.TestCase):
    """随机工作负载下，两条路线 × 两种语义必须始终与 evaluate 真值一致。"""

    def test_randomized_workload(self):
        rng = random.Random(42)
        store = DocumentStore(array_cap=8)
        store.create_index("idx", ["models.color", "models.brand", "category"])
        ids = [f"d{i}" for i in range(12)]
        for doc_id in ids:
            store.put(doc_id, rand_doc(rng, rng.randint(1, 6)))

        fields_values = [
            ("models.color", COLORS),
            ("models.brand", BRANDS),
            ("category", ["phone", "tablet", "laptop"]),
        ]
        for _ in range(300):
            n_pred = rng.randint(1, 3)
            preds = []
            for fld, domain in rng.sample(fields_values, n_pred):
                preds.append({"field": fld, "value": rng.choice(domain)})
            strategy = rng.choice([SAME_ELEMENT, ANY_ELEMENT])
            for route in ("positional", "candidate"):
                ex = store.query(preds, strategy, route)
                self.assertTrue(
                    ex["verified"],
                    msg=f"route={route} preds={preds} strategy={strategy}",
                )
                truth = sorted(
                    doc_id for doc_id, doc in store.docs.items()
                    if evaluate(doc, preds, strategy)[0]
                )
                self.assertEqual(ex["results"], truth)

            # 随机替换一个文档（含重排效果），索引必须持续正确
            if rng.random() < 0.3:
                doc_id = rng.choice(ids)
                new_doc = rand_doc(rng, rng.randint(1, 6))
                models = new_doc["models"]
                rng.shuffle(models)
                store.put(doc_id, new_doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
