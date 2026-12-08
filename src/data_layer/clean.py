"""主数据清洗的公共记录结构与脱敏函数。"""

from dataclasses import dataclass, field, asdict

from pyspark.sql import functions as F


@dataclass
class LayerStep:
    step: str
    rows_in: int
    rows_out: int
    dropped: int
    reason: str


@dataclass
class CleanReport:
    dataset: str
    steps: list = field(default_factory=list)
    rows_final: int = 0

    def add(self, step, rows_in, rows_out, reason):
        self.steps.append(LayerStep(step, rows_in, rows_out, rows_in - rows_out, reason))

    def to_dict(self):
        return asdict(self)


# 使用 Spark 内置正则，在 JVM 中完成脱敏，避免启动 Python worker。
_EMAIL_PATTERN = r"[\w.+-]+@[\w-]+\.[\w.-]+"
_PHONE_PATTERN = r"(?<!\d)1[3-9]\d{9}(?!\d)"
_LONGNUM_PATTERN = r"(?<!\d)\d{12,}(?!\d)"


def mask_pii_columns(col):
    """依次对邮箱、手机号和长数字串打码。"""
    c = F.regexp_replace(col, _EMAIL_PATTERN, "<EMAIL>")
    c = F.regexp_replace(c, _PHONE_PATTERN, "<PHONE>")
    c = F.regexp_replace(c, _LONGNUM_PATTERN, "<NUM>")
    return c
