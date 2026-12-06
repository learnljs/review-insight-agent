"""T04 防回归：页面源码里不许出现写死的业务数字。

背景：2026-12-05 之前，洞察页与数据概览页把 7 组（实为 12 组）业务数字直接写进
HTML 模板字符串，数据变了页面不变。本脚本守住这条线：以后谁再往模板里塞小数
百分比 / 小数星级 / 万位换算，CI 或提交前跑一次就会失败。

检查对象（构建产物 `web/index.html` 是生成物，不扫）：
  - scripts/build_standalone_page.py   内联 JS 模板（页面主体）
  - web/app.js                         看板与问答栏逻辑
  - web/template.html                  页面骨架

检测规则（四种"业务数字"的典型形态）：
  1. 小数百分比  36.7%          形如 小数点 + %
  2. 小数星级    4.096 星        形如 小数点 + 星
  3. 万位换算    4.34 万条       形如 数字 + 万 + 条/人/个
  4. 千分位整数  7,202,921       形如 逗号分组的四位以上整数（2026-12-06 补：
     上一版漏掉顶栏写死的 7,202,921，自检通过但页面仍不随数据变）

豁免：
  - 整行以注释符号开头（`#`、`//`、`/*`、`*`、`<!--`）——注释里的例子不算
  - 行尾标 `page-literal-ok`（并在同一行写明理由）——口径常量等显式放行
  - 图表样式里的整数百分比（如 `barWidth: '55%'`）不匹配上面的规则，不用豁免

退出码：0 = 干净；1 = 有命中；2 = 检查器自身失效（规则写坏了，视为失败）。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TARGETS = [
    ROOT / "scripts" / "build_standalone_page.py",
    ROOT / "web" / "app.js",
    ROOT / "web" / "template.html",
]

PATTERNS = [
    ("小数百分比", re.compile(r"\d+\.\d+\s*%")),
    ("小数星级", re.compile(r"\d+\.\d+\s*星")),
    ("万位换算", re.compile(r"\d+(?:\.\d+)?\s*万[条人个]")),
    ("千分位整数", re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?![\d,])")),
]

COMMENT_PREFIX = ("#", "//", "/*", "*", "<!--")
SUPPRESS_MARK = "page-literal-ok"


def _self_test() -> list[str]:
    """先证明规则本身有效：该抓的抓得到、该放的不误抓。

    规则写坏（比如正则改错）会让检查永远返回 0，这比有漏网更危险，
    所以这里用固定样例做双向断言，失败即视为检查器失效。
    """
    errors = []
    expect_hit = {"小数百分比": "36.7%", "小数星级": "4.096 星", "万位换算": "4.34 万条",
                  "千分位整数": "7,202,921"}
    expect_miss = ["100%", "barWidth: '55%'", "0.5", "3 星中性", "12 万",
                   "2000–2014", "20261205", "1 星"]
    for name, pat in PATTERNS:
        sample = expect_hit[name]
        if not pat.search(sample):
            errors.append(f"规则「{name}」抓不到样例 {sample!r}")
        for miss in expect_miss:
            if pat.search(miss):
                errors.append(f"规则「{name}」误抓 {miss!r}")
    return errors


def scan() -> int:
    hits = 0
    scanned = 0
    for path in TARGETS:
        if not path.exists():
            print(f"[跳过] 文件不存在：{path}")
            continue
        scanned += 1
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith(COMMENT_PREFIX):
                continue
            if SUPPRESS_MARK in line:
                continue
            for name, pat in PATTERNS:
                for m in pat.finditer(line):
                    hits += 1
                    rel = path.relative_to(ROOT).as_posix()
                    print(f"{rel}:{no}: [{name}] 命中 {m.group(0)!r}")
                    print(f"    {stripped[:160]}")
    print(f"\n扫描 {scanned} 个文件，命中 {hits} 处。")
    return hits


def main() -> int:
    errors = _self_test()
    if errors:
        print("检查器自检失败，规则不可信：")
        for e in errors:
            print("  -", e)
        return 2
    hits = scan()
    if hits:
        print("\n页面源码里还有写死的业务数字：改为从 INSIGHT_DATA / PROFILE_DATA 取，")
        print("确实属于口径常量的，在该行行尾加 page-literal-ok 并写明理由。")
        return 1
    print("干净：页面源码没有写死的小数百分比 / 小数星级 / 万位换算 / 千分位整数。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
