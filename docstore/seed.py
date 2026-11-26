"""演示用种子数据。

关键样本：

* ``p1`` —— 同一元素内 color/brand 同时命中，same_element 查询应命中；
* ``p2`` —— 经典反例：color=black 在 models[0]、brand=Aurora 在 models[1]，
  分开看都存在，但没有任何一个元素同时满足，same_element 查询必须拒绝；
* ``p4`` —— 含 5 个数组元素，默认 cap=4 时写入应被拒绝（索引项规模限制）。
"""

from __future__ import annotations

from .store import DocumentStore

SEED_DOCS: list[dict] = [
    {
        "id": "p1",
        "doc": {
            "name": "星环手机 X1",
            "category": "phone",
            "tags": ["5g", "dual-sim"],
            "models": [
                {"color": "black", "brand": "Aurora", "storage": 256},
                {"color": "blue", "brand": "Aurora", "storage": 512},
                {"color": "black", "brand": "Nimbus", "storage": 128},
            ],
        },
    },
    {
        "id": "p2",
        "doc": {
            "name": "云野平板 S2",
            "category": "tablet",
            "tags": ["wifi"],
            "models": [
                {"color": "black", "brand": "Nimbus", "storage": 64},
                {"color": "white", "brand": "Aurora", "storage": 256},
            ],
        },
    },
    {
        "id": "p3",
        "doc": {
            "name": "穹顶笔记本 Pro",
            "category": "laptop",
            "tags": ["5g", "oled"],
            "models": [
                {"color": "silver", "brand": "Aurora", "storage": 1024},
                {"color": "black", "brand": "Aurora", "storage": 512},
                {"color": "gray", "brand": "Vega", "storage": 256},
                {"color": "black", "brand": "Vega", "storage": 256},
            ],
        },
    },
    {
        "id": "p4",
        "doc": {
            "name": "超限样本（5 个型号，默认 cap=4 应被拒绝）",
            "category": "phone",
            "tags": ["budget"],
            "models": [
                {"color": "red", "brand": "Vega", "storage": 32},
                {"color": "red", "brand": "Vega", "storage": 64},
                {"color": "red", "brand": "Vega", "storage": 128},
                {"color": "red", "brand": "Vega", "storage": 256},
                {"color": "red", "brand": "Vega", "storage": 512},
            ],
        },
    },
]

# 预置索引：数组字段必须共享锚点，因此 models.* 与 tags 拆成两个逻辑索引
SEED_INDICES = [
    {"name": "idx_models", "fields": ["models.color", "models.brand",
                                      "models.storage", "category"]},
    {"name": "idx_tags", "fields": ["tags"]},
]

# 兼容旧引用（Web 层展示用）
SEED_INDEX = SEED_INDICES[0]

SAMPLE_QUERIES: list[dict] = [
    {
        "title": "反例查询：black + Aurora（p2 两值分布在不同元素）",
        "predicates": [
            {"field": "models.color", "value": "black"},
            {"field": "models.brand", "value": "Aurora"},
        ],
        "strategy": "same_element",
    },
    {
        "title": "放宽为任意元素：same 语义失败但 any 语义成立",
        "predicates": [
            {"field": "models.color", "value": "black"},
            {"field": "models.brand", "value": "Aurora"},
        ],
        "strategy": "any_element",
    },
    {
        "title": "标量 + 数组混合：laptop 且某型号是 black/Aurora",
        "predicates": [
            {"field": "category", "value": "laptop"},
            {"field": "models.color", "value": "black"},
            {"field": "models.brand", "value": "Aurora"},
        ],
        "strategy": "same_element",
    },
    {
        "title": "叶子数组 tags 多键：5g + oled（不同元素也可，any 语义）",
        "predicates": [
            {"field": "tags", "value": "5g"},
            {"field": "tags", "value": "oled"},
        ],
        "strategy": "any_element",
    },
]


def build_seed_store(array_cap: int = 4, include_over_cap: bool = False) -> tuple[DocumentStore, dict | None]:
    """创建带种子数据的库。返回 (store, 超限文档的拒绝错误或 None)。"""
    store = DocumentStore(array_cap=array_cap)
    for spec in SEED_INDICES:
        store.create_index(spec["name"], spec["fields"])
    rejected_error = None
    for item in SEED_DOCS:
        try:
            store.put(item["id"], item["doc"])
        except Exception as exc:  # noqa: BLE001 - 演示用，错误透传给 UI
            if item["id"] == "p4" and not include_over_cap:
                rejected_error = {"id": item["id"], "error": str(exc)}
            else:
                raise
    return store, rejected_error
