"""基础文档库：支持嵌套数组元素二级索引的教学型文档存储。"""

from .store import DocumentStore, IndexLimitExceeded, IndexPair
from .values import NestedArrayError
from .indices import PositionalIndex, CandidateIndex

__all__ = [
    "DocumentStore",
    "IndexLimitExceeded",
    "IndexPair",
    "NestedArrayError",
    "PositionalIndex",
    "CandidateIndex",
]
