"""JSON 值规范化与点路径多键（multikey）展开。

设计约束（与 MongoDB 多键索引的限制类似，便于解释）：

* 一条索引路径上至多穿过 *一个* 数组，遇到数组嵌套数组抛
  :class:`NestedArrayError`；
* 复合索引中所有穿过数组的字段必须共享同一个数组锚点（例如
  ``models.color`` 与 ``models.storage`` 共享 ``models``），否则
  "同一元素" 语义没有定义，在写入时校验失败；
* 位置用元组表示：标量字段位置为 ``()``，数组元素位置为 ``(i,)``。
"""

from __future__ import annotations

import json
from typing import Any, Iterator, Tuple

Position = Tuple[int, ...]


class NestedArrayError(ValueError):
    """索引路径穿过了嵌套数组（数组里还是数组），本实现不支持。"""


def value_token(value: Any) -> tuple[str, Any]:
    """把 JSON 值变成可哈希、且带类型标签的索引键。

    类型标签是必要的：Python 里 ``True == 1``、``1 == 1.0``，
    不打标签会让不同 JSON 类型的值错误地共用同一条 posting。

    该函数是幂等的：传入已经是 token 的 ``(标签, 键)`` 元组时原样返回，
    避免索引层在 doc_members 与桶操作之间重复包装（重复包装会让删除
    路径找不到 posting 桶，从而留下过时索引项）。
    """
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
        return value
    return _make_token(value)


def _make_token(value: Any) -> tuple[str, Any]:
    if value is None:
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", value)
    if isinstance(value, str):
        return ("str", value)
    return ("json", json.dumps(value, ensure_ascii=False, sort_keys=True))


def iter_keyed_values(doc: dict, path: str) -> Iterator[tuple[Position, Any]]:
    """沿点路径展开文档，产出 ``(位置元组, 叶子值)``。

    * ``category`` 这类标量路径产出 ``[((), value)]``；
    * ``models.color`` 穿过对象数组，每个元素产出 ``((i,), value)``；
    * ``tags`` 本身是数组（叶子即数组），逐元素产出 ``((i,), item)``；
    * 路径缺失、中间节点不是对象时静默跳过（不产生 null 索引项）。
    """
    parts = path.split(".")

    def walk(node: Any, idx: int, positions: Position) -> Iterator[tuple[Position, Any]]:
        if not isinstance(node, dict):
            return
        key = parts[idx]
        if key not in node:
            return
        val = node[key]
        last = idx == len(parts) - 1
        if last:
            if isinstance(val, list):
                if positions:
                    raise NestedArrayError(
                        f"路径 {path!r} 穿过嵌套数组，单条索引路径只允许一个数组段"
                    )
                for i, item in enumerate(val):
                    if isinstance(item, list):
                        raise NestedArrayError(
                            f"路径 {path!r} 穿过嵌套数组，单条索引路径只允许一个数组段"
                        )
                    yield positions + (i,), item
            else:
                yield positions, val
        elif isinstance(val, list):
            if positions:
                raise NestedArrayError(
                    f"路径 {path!r} 穿过嵌套数组，单条索引路径只允许一个数组段"
                )
            for i, item in enumerate(val):
                if isinstance(item, list):
                    raise NestedArrayError(
                        f"路径 {path!r} 穿过嵌套数组：数组元素仍是数组"
                    )
                yield from walk(item, idx + 1, positions + (i,))
        else:
            yield from walk(val, idx + 1, positions)

    yield from walk(doc, 0, ())


def array_anchor(path: str) -> str | None:
    """静态推断字段路径的数组锚点（用于复合索引的同锚点校验提示）。"""
    parts = path.split(".")
    return ".".join(parts[:-1]) if len(parts) > 1 else None


def anchor_of_doc_field(doc: dict, path: str) -> str | None:
    """根据实际数据返回该字段穿过的数组锚点；标量字段返回 None。"""
    for positions, _ in iter_keyed_values(doc, path):
        if positions:
            return array_anchor(path) if "." in path else path
    return None


def distinct_positions(doc: dict, path: str) -> set[Position]:
    """该字段在文档内产生的所有不同位置（用于 cap 校验与计数）。"""
    return {positions for positions, _ in iter_keyed_values(doc, path)}


def format_position(path: str, positions: Position) -> str:
    """把位置元组渲染成人类可读的路径，如 models[0].color。"""
    if not positions:
        return path
    idx = positions[0]
    if "." in path:
        anchor, leaf = path.rsplit(".", 1)
        return f"{anchor}[{idx}].{leaf}"
    return f"{path}[{idx}]"
