"""项目配置：数据集路径、清洗规则、输出路径。

设计要点：
- 数据集路径可切换（small = 62,774 条小样本，large = yf_amazon 720 万条）
- 口径 A：以评分事务为单位，空评论不丢（标记 has_comment 供向量库双出口使用）
- 数据目录可移植：默认取仓库同级的 `data/`，也可用环境变量 `REVIEW_DATA_DIR` 指定；
  所有路径由作业入口解析，代码里不写死绝对路径
"""

import os
from pathlib import Path

# 仓库根目录（本文件在 config/ 下）
ROOT = Path(__file__).resolve().parent.parent

# 数据目录：原始数据在仓库外，避免大数据进 git。
# 默认 <仓库>/../data；换机器或把数据放别处时，设 REVIEW_DATA_DIR 指向该目录即可。
WORKSPACE_DATA = Path(os.environ.get("REVIEW_DATA_DIR") or (ROOT.parent / "data")).resolve()


class DatasetConfig:
    """数据集配置。small 用于验管线，large 用于上规模。"""

    SMALL = {
        "name": "online_shopping_10_cats",
        "path": WORKSPACE_DATA / "raw" / "online_shopping_10_cats.csv",
        "format": "csv",
        "columns": ["cat", "label", "review"],
        "text_col": "review",
        "label_col": "label",
        "category_col": "cat",
        "has_rating": False,
    }
    LARGE = {
        "name": "yf_amazon",
        # 官方 4 文件版目录，已验收后移入工作区 data/yf_amazon
        "path": WORKSPACE_DATA / "yf_amazon",
        "format": "multi_csv",
        "files": ["ratings.csv", "products.csv", "categories.csv", "links.csv"],
        "text_col": "comment",
        "label_col": "rating",
        "category_col": "catIds",
        "has_rating": True,
    }


def get_dataset(which: str = "small") -> dict:
    if which == "small":
        return DatasetConfig.SMALL.copy()
    if which == "large":
        return DatasetConfig.LARGE.copy()
    raise ValueError(f"unknown dataset: {which}")


class CleanConfig:
    """清洗规则。口径 A：空评论不丢，只标记。"""

    # 输出列：source_id 稳定可回查
    SOURCE_ID_COL = "source_id"

    # 文本规整：去首尾空白、压缩连续空白
    NORMALIZE_TEXT = True

    # 完全重复判定：按 (text, category) 去重，保留首条
    DEDUP_BY_TEXT = True

    # 异常长度：超过此值标记为异常（不丢，只标记 is_long）
    MAX_TEXT_LEN = 10000

    # 脱敏：邮箱 / 手机号 / 长数字串打码
    MASK_PII = True

    # 口径 A：空文本不丢，仅标记 has_comment=False
    KEEP_EMPTY_COMMENT = True


class PathConfig:
    """输出路径。"""

    INTERIM = ROOT / "data" / "interim"
    PROCESSED = ROOT / "data" / "processed"
    METRICS = ROOT / "outputs" / "metrics"
    REPORTS = ROOT / "outputs" / "reports"
    LOGS = ROOT / "outputs" / "logs"

    @classmethod
    def ensure_dirs(cls):
        for p in [cls.INTERIM, cls.PROCESSED, cls.METRICS, cls.REPORTS, cls.LOGS]:
            p.mkdir(parents=True, exist_ok=True)
