"""主数据路径配置。

原始数据默认位于仓库同级的 `data/yf_amazon/`，也可通过 `REVIEW_DATA_DIR`
指定数据目录。原始数据不进入版本库。
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_DATA = Path(
    os.environ.get("REVIEW_DATA_DIR") or (ROOT.parent / "data")
).resolve()


class DatasetConfig:
    """Amazon `yf_amazon` 四文件版配置。"""

    LARGE = {
        "name": "yf_amazon",
        "path": WORKSPACE_DATA / "yf_amazon",
        "format": "multi_csv",
        "files": ["ratings.csv", "products.csv", "categories.csv", "links.csv"],
        "text_col": "comment",
        "label_col": "rating",
        "category_col": "catIds",
        "has_rating": True,
    }


def get_dataset(which: str = "large") -> dict:
    """返回主数据配置的副本，避免调用方修改全局配置。"""
    if which != "large":
        raise ValueError(f"unsupported dataset: {which}")
    return DatasetConfig.LARGE.copy()
