"""文档存储、索引对管理与查询解释。

每个逻辑索引在内部同时维护两套物理索引：

* ``positional`` —— :class:`~docstore.indices.PositionalIndex`，
  posting 成员带数组元素位置；
* ``candidate`` —— :class:`CandidateIndex`，posting 成员只有文档 id。

两套索引处理完全相同的写入序列，各自累计写入计数，因此可以直接
对比 "为每个数组元素保留位置" 与 "只存文档候选" 的写开销。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from .indices import BaseIndex, CandidateIndex, PositionalIndex
from .values import (
    NestedArrayError,
    anchor_of_doc_field,
    distinct_positions,
    format_position,
    iter_keyed_values,
)

SAME_ELEMENT = "same_element"
ANY_ELEMENT = "any_element"


class IndexLimitExceeded(Exception):
    """文档在某索引字段上的数组元素数超过 cap，写入被拒绝。"""


class DocumentValidationError(ValueError):
    """文档结构不满足索引要求（嵌套数组、复合索引锚点不一致等）。"""


# --------------------------------------------------------------------------- #
# 真值评估：全表扫描与候选回读校验共用这一份逻辑
# --------------------------------------------------------------------------- #
def evaluate(doc: dict, predicates: list[dict], strategy: str) -> tuple[bool, list[dict]]:
    """按策略评估文档是否满足全部谓词，返回 ``(是否命中, 逐谓词明细)``。

    明细包含每个谓词实际命中的数组位置，是三栏 UI 中 "过滤原因" 的数据来源。
    """
    details: list[dict] = []
    # 锚点 -> 该锚点下各谓词的“命中位置集合”
    hit_groups: dict[str, list[set]] = {}

    for pred in predicates:
        fld, want = pred["field"], pred["value"]
        hits: set = set()
        for positions, val in iter_keyed_values(doc, fld):
            if val == want:
                hits.add(positions)
        human = sorted(format_position(fld, p) for p in hits)
        details.append(
            {"field": fld, "value": want, "hit": bool(hits), "positions": human}
        )
        if not hits:
            continue
        array_hits = {p for p in hits if p}
        if array_hits:
            anchor = anchor_of_doc_field(doc, fld) or fld
            hit_groups.setdefault(anchor, []).append(array_hits)

    if strategy == ANY_ELEMENT:
        ok = all(d["hit"] for d in details)
    elif strategy == SAME_ELEMENT:
        if not all(d["hit"] for d in details):
            ok = False
        else:
            # 同一锚点上的多个谓词必须命中至少一个共同元素位置；
            # 单谓词分组天然成立，标量谓词不参与分组
            ok = all(
                len(sets) == 1 or bool(set.intersection(*sets))
                for sets in hit_groups.values()
            )
    else:
        raise ValueError(f"未知查询策略: {strategy!r}")
    return ok, details


# --------------------------------------------------------------------------- #
# 索引对
# --------------------------------------------------------------------------- #
@dataclass
class IndexPair:
    name: str
    fields: tuple[str, ...]
    positional: PositionalIndex
    candidate: CandidateIndex
    # doc_id -> 该文档在两套索引中的旧成员映射，差量更新的依据
    pos_members: dict[str, dict] = field(default_factory=dict)
    cand_members: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def create(cls, name: str, fields: list[str]) -> "IndexPair":
        return cls(
            name=name,
            fields=tuple(fields),
            positional=PositionalIndex(name, tuple(fields)),
            candidate=CandidateIndex(name, tuple(fields)),
        )

    def insert(self, doc_id: str, doc: dict) -> None:
        pos_new = self.positional.doc_members(doc_id, doc)
        cand_new = self.candidate.doc_members(doc_id, doc)
        self.positional.apply_diff(self.pos_members.get(doc_id, {}), pos_new)
        self.candidate.apply_diff(self.cand_members.get(doc_id, {}), cand_new)
        self.pos_members[doc_id] = pos_new
        self.cand_members[doc_id] = cand_new

    def erase(self, doc_id: str) -> None:
        if doc_id in self.pos_members:
            self.positional.remove_doc(doc_id, self.pos_members.pop(doc_id))
        if doc_id in self.cand_members:
            self.candidate.remove_doc(doc_id, self.cand_members.pop(doc_id))


# --------------------------------------------------------------------------- #
# 文档库
# --------------------------------------------------------------------------- #
class DocumentStore:
    def __init__(self, array_cap: int = 6):
        if array_cap < 1:
            raise ValueError("array_cap 必须 >= 1")
        self.array_cap = array_cap
        self.docs: dict[str, dict] = {}
        self.indices: dict[str, IndexPair] = {}
        self._lock = threading.RLock()
        self._doc_seq = 0

    # ---------------- 索引管理 ----------------
    def create_index(self, name: str, fields: list[str]) -> IndexPair:
        with self._lock:
            if name in self.indices:
                raise ValueError(f"索引 {name!r} 已存在")
            if not fields:
                raise ValueError("索引至少包含一个字段")
            pair = IndexPair.create(name, fields)
            # 对存量文档回填；任一文档不合法则整体失败（索引尚未挂载）
            for doc_id, doc in self.docs.items():
                self._validate_against(pair, doc)
                pair.insert(doc_id, doc)
            self.indices[name] = pair
            return pair

    def drop_index(self, name: str) -> None:
        with self._lock:
            if name not in self.indices:
                raise ValueError(f"索引 {name!r} 不存在")
            del self.indices[name]

    def set_array_cap(self, new_cap: int) -> None:
        with self._lock:
            if new_cap < 1:
                raise ValueError("array_cap 必须 >= 1")
            for doc_id, doc in self.docs.items():
                for pair in self.indices.values():
                    self._check_cap(pair, doc, new_cap)
            self.array_cap = new_cap

    # ---------------- 写入 ----------------
    def _check_cap(self, pair: IndexPair, doc: dict, cap: int) -> None:
        for fld in pair.fields:
            positions = {p for p in distinct_positions(doc, fld) if p}
            if len(positions) > cap:
                raise IndexLimitExceeded(
                    f"字段 {fld!r} 在文档中包含 {len(positions)} 个数组元素，"
                    f"超过单文档索引成员上限 cap={cap}（索引 {pair.name!r}），写入被拒绝"
                )

    def _validate_against(self, pair: IndexPair, doc: dict) -> None:
        anchors: set[str] = set()
        for fld in pair.fields:
            try:
                # 触发 NestedArrayError
                list(iter_keyed_values(doc, fld))
            except NestedArrayError as exc:
                raise DocumentValidationError(str(exc)) from exc
            anchor = anchor_of_doc_field(doc, fld)
            if anchor is not None:
                anchors.add(anchor)
            self._check_cap(pair, doc, self.array_cap)
        if len(anchors) > 1:
            raise DocumentValidationError(
                f"复合索引 {pair.name!r} 的数组字段锚点不一致: {sorted(anchors)}；"
                "同一元素（same_element）语义要求它们来自同一数组"
            )

    def put(self, doc_id: str | None, doc: dict) -> str:
        """创建或整体替换文档，返回文档 id。校验全部通过后才动索引。"""
        if not isinstance(doc, dict):
            raise DocumentValidationError("文档必须是 JSON 对象")
        with self._lock:
            if doc_id is None:
                doc_id = f"doc_{self._doc_seq + 1}"
                while doc_id in self.docs:
                    self._doc_seq += 1
                    doc_id = f"doc_{self._doc_seq + 1}"
                self._doc_seq += 1
            # 1) 先对所有索引做结构与 cap 校验
            for pair in self.indices.values():
                self._validate_against(pair, doc)
            # 2) 校验通过，逐索引差量更新（重排/替换走同一条路径）
            for pair in self.indices.values():
                pair.insert(doc_id, doc)
            self.docs[doc_id] = doc
            return doc_id

    def delete(self, doc_id: str) -> bool:
        with self._lock:
            if doc_id not in self.docs:
                return False
            for pair in self.indices.values():
                pair.erase(doc_id)
            del self.docs[doc_id]
            return True

    def reset_write_stats(self) -> None:
        """清零累计写入计数（不改变索引内容与索引项规模）。"""
        with self._lock:
            for pair in self.indices.values():
                pair.positional.reset_stats()
                pair.candidate.reset_stats()

    # ---------------- 查询 ----------------
    def _normalize(self, predicates: list[dict]) -> list[dict]:
        norm = []
        for pred in predicates:
            if pred.get("op", "eq") != "eq":
                raise ValueError("本教学库只支持等值（eq）查询")
            if not isinstance(pred.get("field"), str) or not pred["field"]:
                raise ValueError("谓词 field 必须是非空字符串")
            norm.append({"field": pred["field"], "op": "eq", "value": pred["value"]})
        return norm

    def _covering_index(self, predicates: list[dict]) -> IndexPair | None:
        wanted = {p["field"] for p in predicates}
        for pair in self.indices.values():
            if wanted.issubset(set(pair.fields)):
                return pair
        return None

    def query(self, predicates: list[dict], strategy: str = SAME_ELEMENT,
              route: str = "positional") -> dict:
        """执行查询并返回完整解释（候选、过滤原因、结果、真值核对）。"""
        with self._lock:
            predicates = self._normalize(predicates)
            if strategy not in (SAME_ELEMENT, ANY_ELEMENT):
                raise ValueError(f"未知查询策略: {strategy!r}")
            if route not in ("positional", "candidate"):
                raise ValueError("route 只能是 'positional' 或 'candidate'")

            pair = self._covering_index(predicates)
            if pair is None or not predicates:
                explanation = self._explain_scan(predicates, strategy)
            elif route == "positional":
                explanation = self._explain_positional(pair, predicates, strategy)
            else:
                explanation = self._explain_candidate(pair, predicates, strategy)

            truth = sorted(
                doc_id
                for doc_id, doc in self.docs.items()
                if evaluate(doc, predicates, strategy)[0]
            )
            explanation["ground_truth"] = truth
            explanation["verified"] = sorted(explanation["results"]) == truth
            explanation["query"] = {
                "predicates": predicates,
                "strategy": strategy,
                "route": route,
            }
            return explanation

    # ---- 路线 1：位置索引 ----
    def _explain_positional(self, pair: IndexPair, predicates: list[dict],
                            strategy: str) -> dict:
        index = pair.positional
        # field -> doc_id -> 该谓词命中的位置集合（位置相对各自字段的数组）
        hits_by_field: dict[str, dict[str, set]] = {}
        candidate_ids: set[str] = set()
        for pred in predicates:
            members = index.lookup(pred["field"], pred["value"])
            per_doc: dict[str, set] = {}
            for doc_id, positions in members:
                per_doc.setdefault(doc_id, set()).add(positions)
                candidate_ids.add(doc_id)
            hits_by_field[pred["field"]] = per_doc

        candidates, rejected, results = [], [], []
        for doc_id in sorted(candidate_ids):
            doc = self.docs[doc_id]
            sources, array_sets, missing = {}, [], []
            for pred in predicates:
                pos_set = hits_by_field[pred["field"]].get(doc_id, set())
                if not pos_set:
                    missing.append(pred)
                    continue
                sources[pred["field"]] = sorted(
                    format_position(pred["field"], p) for p in pos_set
                )
                arr = {p for p in pos_set if p}
                if arr:
                    # 位置相对该字段自身的数组锚点；同锚点的字段位置才可比较
                    array_sets.append((pred["field"], arr))
            candidate = {"id": doc_id, "doc": doc, "sources": sources}
            candidates.append(candidate)

            if missing:
                pred = missing[0]
                rejected.append({
                    "id": doc_id,
                    "stage": "索引交集",
                    "reason": f"未命中谓词 {pred['field']} = {pred['value']!r}，"
                              "该值的 posting 中没有此文档",
                })
                continue
            if strategy == ANY_ELEMENT:
                results.append(doc_id)
                continue
            # same_element：按数组锚点分组，同组谓词必须存在共同元素位置
            groups: dict[str, list[set]] = {}
            for fld, arr in array_sets:
                anchor = anchor_of_doc_field(doc, fld) or fld
                groups.setdefault(anchor, []).append(arr)
            conflict = None
            for anchor, sets in groups.items():
                if len(sets) > 1 and not set.intersection(*sets):
                    conflict = anchor
                    break
            if conflict is not None:
                detail = "；".join(
                    f"{pred['field']} 命中 {sources[pred['field']]}"
                    for pred in predicates if pred["field"] in sources
                )
                rejected.append({
                    "id": doc_id,
                    "stage": "同元素位置校验",
                    "reason": f"数组 {conflict!r} 上各谓词命中的是不同元素，"
                              "不存在共同位置（跨元素误匹配被拦截）"
                              f"：{detail}",
                })
            else:
                results.append(doc_id)

        return {
            "used_index": pair.name,
            "route": "positional",
            "candidates": candidates,
            "rejected": rejected,
            "results": results,
            "notes": ["位置索引的 posting 成员为 (文档id, 元素位置)，"
                      "same_element 由位置集合求交直接判定，无需回读文档"],
            "index_stats": self._route_stats(pair),
        }

    # ---- 路线 2：候选索引 ----
    def _explain_candidate(self, pair: IndexPair, predicates: list[dict],
                           strategy: str) -> dict:
        index = pair.candidate
        docs_by_field: dict[str, set[str]] = {}
        candidate_ids: set[str] = set()
        for pred in predicates:
            members = set(index.lookup(pred["field"], pred["value"]))
            docs_by_field[pred["field"]] = members
            candidate_ids |= members

        candidates, rejected, results = [], [], []
        for doc_id in sorted(candidate_ids):
            doc = self.docs[doc_id]
            sources = {
                pred["field"]: ["文档级候选（索引不保留元素位置）"]
                for pred in predicates
                if doc_id in docs_by_field[pred["field"]]
            }
            candidates.append({"id": doc_id, "doc": doc, "sources": sources})
            missing = [
                pred for pred in predicates
                if doc_id not in docs_by_field[pred["field"]]
            ]
            if missing:
                pred = missing[0]
                rejected.append({
                    "id": doc_id,
                    "stage": "候选交集",
                    "reason": f"未命中谓词 {pred['field']} = {pred['value']!r}，"
                              "候选集合求交时被剔除",
                })
                continue
            # 候选索引无法区分同一元素 / 不同元素，必须回读文档做真值校验
            ok, details = evaluate(doc, predicates, strategy)
            if ok:
                results.append(doc_id)
            else:
                detail = "；".join(
                    f"{d['field']} 命中 {d['positions'] or '无'}" for d in details
                )
                rejected.append({
                    "id": doc_id,
                    "stage": "回读文档校验",
                    "reason": "候选索引只记录文档级命中，两个值实际分布在不同数组元素上"
                              "（跨元素误匹配），回读校验后剔除"
                    if strategy == SAME_ELEMENT
                    else "回读校验失败",
                    "detail": detail,
                })

        return {
            "used_index": pair.name,
            "route": "candidate",
            "candidates": candidates,
            "rejected": rejected,
            "results": results,
            "notes": [
                "候选索引的 posting 成员只有文档 id，写入更便宜；",
                "但索引本身无法判定 same_element，所有交集候选都必须回读文档校验，"
                "否则会产生跨元素误匹配（见 scripts/demo_counterexamples.py）",
            ],
            "index_stats": self._route_stats(pair),
        }

    # ---- 兜底：集合扫描 ----
    def _explain_scan(self, predicates: list[dict], strategy: str) -> dict:
        candidates, rejected, results = [], [], []
        for doc_id, doc in sorted(self.docs.items()):
            ok, details = evaluate(doc, predicates, strategy)
            candidates.append({
                "id": doc_id,
                "doc": doc,
                "sources": {
                    d["field"]: d["positions"] or (["标量命中"] if d["hit"] else [])
                    for d in details
                },
            })
            if ok:
                results.append(doc_id)
            else:
                missed = [d for d in details if not d["hit"]]
                if missed:
                    d = missed[0]
                    reason = f"字段 {d['field']} 不存在等于 {d['value']!r} 的值"
                else:
                    reason = "各谓词命中不同数组元素，无共同位置（跨元素误匹配被拦截）：" + \
                             "；".join(f"{d['field']} 命中 {d['positions']}" for d in details)
                rejected.append({"id": doc_id, "stage": "集合扫描", "reason": reason})
        return {
            "used_index": None,
            "route": "collection_scan",
            "candidates": candidates,
            "rejected": rejected,
            "results": results,
            "notes": ["没有覆盖全部谓词字段的索引，退化为全表扫描（结果同时作为真值基准）"],
            "index_stats": None,
        }

    def _route_stats(self, pair: IndexPair) -> dict:
        def one(index: BaseIndex) -> dict:
            return {
                "entry_count": index.entry_count,
                "posting_count": index.posting_count,
                "member_adds": index.member_adds,
                "member_removes": index.member_removes,
                "duplicate_adds": index.duplicate_adds,
            }
        return {"positional": one(pair.positional), "candidate": one(pair.candidate)}

    def stats(self) -> dict:
        with self._lock:
            return {
                "doc_count": len(self.docs),
                "array_cap": self.array_cap,
                "indices": [
                    {
                        "name": pair.name,
                        "fields": list(pair.fields),
                        "positional": self._route_stats(pair)["positional"],
                        "candidate": self._route_stats(pair)["candidate"],
                    }
                    for pair in self.indices.values()
                ],
            }
