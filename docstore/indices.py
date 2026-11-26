"""两种二级索引实现：位置索引 vs 文档候选索引。

两条路线共用同一份倒排表结构（field → token → posting 集合），
区别只在 posting 的成员形态：

* :class:`PositionalIndex` —— 成员为 ``(doc_id, position_tuple)``，
  保留每个数组元素的位置，可以判断两个谓词是否命中 *同一* 元素；
* :class:`CandidateIndex` —— 成员为 ``doc_id``，只保留 "该文档里
  存在某个匹配元素" 这一事实，写入更便宜，但无法防止跨元素误匹配，
  必须回读文档做同元素校验。

两种索引都通过 **差量更新**（成员集合 add/discard）维护，重排数组
顺序时只增删真正发生变化的 posting，不会留下过时索引项。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .values import Position, iter_keyed_values, value_token


@dataclass
class BaseIndex:
    name: str
    fields: tuple[str, ...]
    # posting[(field, token)] = 成员集合；成员形态由子类决定
    postings: dict[tuple[str, tuple], set] = field(default_factory=dict)
    # 写入计数器：每次集合 add / discard 各记一次（= 索引项写开销）
    member_adds: int = 0
    member_removes: int = 0
    # 调试用：被丢弃的覆盖（重复成员不产生新写）
    duplicate_adds: int = 0

    @property
    def entry_count(self) -> int:
        """索引项规模：所有 posting 集合的成员总数。"""
        return sum(len(members) for members in self.postings.values())

    @property
    def posting_count(self) -> int:
        """不同的 (字段, 值) 桶数量。"""
        return len(self.postings)

    def lookup(self, field: str, value: Any) -> set:
        """等值查询，返回 posting 成员集合（未命中返回空集）。"""
        key = (field, value_token(value))
        return self.postings.get(key, set())

    # ---- 内部工具 ----
    def _bucket(self, field: str, value: Any) -> set:
        key = (field, value_token(value))
        return self.postings.setdefault(key, set())

    def _add_member(self, bucket: set, member: Any) -> None:
        if member in bucket:
            self.duplicate_adds += 1
            return
        bucket.add(member)
        self.member_adds += 1

    def _remove_member(self, bucket_key: tuple[str, tuple], member: Any) -> None:
        bucket = self.postings.get(bucket_key)
        if bucket is None or member not in bucket:
            return
        bucket.discard(member)
        self.member_removes += 1
        if not bucket:
            # 空桶删除，避免索引随时间积累空壳
            del self.postings[bucket_key]

    def reset_stats(self) -> None:
        self.member_adds = self.member_removes = self.duplicate_adds = 0

    # ---- 由子类实现 ----
    def doc_members(self, doc_id: str, doc: dict) -> dict[tuple[str, tuple], set]:
        raise NotImplementedError

    def apply_diff(
        self,
        old_members: dict[tuple[str, tuple], set],
        new_members: dict[tuple[str, tuple], set],
    ) -> None:
        """按新旧成员映射做差量更新（删除、插入、重排统一走这里）。"""
        # 差量过程中会删除空 posting 桶，因此对键做快照后再迭代
        for bucket_key in list(old_members.keys() | new_members.keys()):
            old = old_members.get(bucket_key, set())
            new = new_members.get(bucket_key, set())
            for gone in old - new:
                self._remove_member(bucket_key, gone)
            for added in new - old:
                self._add_member(self._bucket(*bucket_key), added)

    def remove_doc(self, doc_id: str, old_members: dict[tuple[str, tuple], set]) -> None:
        for bucket_key in list(old_members.keys()):
            for member in list(old_members[bucket_key]):
                self._remove_member(bucket_key, member)


@dataclass
class PositionalIndex(BaseIndex):
    """位置索引：成员为 ``(doc_id, position_tuple)``。"""

    def doc_members(self, doc_id: str, doc: dict) -> dict[tuple[str, tuple], set]:
        result: dict[tuple[str, tuple], set] = {}
        for fld in self.fields:
            for positions, val in iter_keyed_values(doc, fld):
                key = (fld, value_token(val))
                result.setdefault(key, set()).add((doc_id, positions))
        return result


@dataclass
class CandidateIndex(BaseIndex):
    """候选索引：成员仅为 ``doc_id``。"""

    def doc_members(self, doc_id: str, doc: dict) -> dict[tuple[str, tuple], set]:
        result: dict[tuple[str, tuple], set] = {}
        for fld in self.fields:
            seen: set[tuple] = set()
            for _positions, val in iter_keyed_values(doc, fld):
                token = value_token(val)
                if token in seen:
                    # 同值在多个元素里重复：候选索引只保留一个成员
                    continue
                seen.add(token)
                result.setdefault((fld, token), set()).add(doc_id)
        return result
