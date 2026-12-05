"""文档与代码里不许出现运行机器的绝对路径。

起因（2026-12-05）：README 曾把原始数据的位置写成作者本机的某个盘符目录，这行只对作者
那台机器成立，克隆到别人电脑上等于废话；仓库又是公开的，等于把本机目录结构连同用户名
一起贴出去。

本脚本只查**文档、配置与源码**（`.md` / `.py` / `.bat` / 页面源文件），不查：
- `outputs/` 下的跑批日志与报告：那是运行记录，由生成脚本写，不是给人读的说明书；
- `web/vendor/`：第三方压缩库；
- `.hadoop/`：二进制。

命中即退出码 1 并打印文件:行号。文档里要举例子，用 `<仓库>/data`、`/path/to/data`
这类占位写法，不要用真实盘符。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SUFFIXES = {".md", ".py", ".bat", ".js", ".html", ".yml", ".yaml", ".txt"}
SKIP_DIRS = {"outputs", "vendor", ".git", ".hadoop", "__pycache__", ".pytest_cache", "_archive"}

# 本机痕迹：盘符 + 常见个人目录名；以及用户名本身
PATTERNS = [
    ("本机盘符路径", re.compile(r"[A-Za-z]:[\\/]{1,2}(?:Users|code|someSoftware|ProgramData|Program Files)", re.I)),
    ("用户名", re.compile(r"\bHUAWEI\b", re.I)),
]

# 允许出现在文档里的占位写法（示例用），命中这些不算
ALLOW_TOKENS = ("<workspace>", "<repo>", "/path/to/", "C:\\\\path", "D:\\\\data")


def iter_files():
    for p in ROOT.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in SUFFIXES:
            continue
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        yield p


def main() -> int:
    hits = 0
    for path in sorted(iter_files()):
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for no, line in enumerate(lines, 1):
            if any(tok in line for tok in ALLOW_TOKENS):
                continue
            for name, pat in PATTERNS:
                m = pat.search(line)
                if m:
                    hits += 1
                    print(f"{path.relative_to(ROOT).as_posix()}:{no}: [{name}] {m.group(0)}")
                    print(f"    {line.strip()[:140]}")
                    break
    if hits:
        print(f"\n共 {hits} 处本机路径。文档请改用相对路径或 <workspace>/data 这类占位写法。")
        return 1
    print("干净：文档与代码里没有本机绝对路径。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
