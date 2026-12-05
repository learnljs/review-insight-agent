"""trace 轮转：按「保留条数 + 保留天数」裁剪 outputs/large/logs/trace/。

为什么需要：每次问答/评测都会在 trace 目录落一个 JSON（单个约 10KB）。
T00 基线时 193 个，跑到 12-05 已 210 个，不轮转会无限增长；而 trace 属于
运行凭证，不进 git（.gitignore 已排除），只保留最近一批即可。

删除规则（两条取并集，任一命中即删）：
  1. 超出最近 N 条的（按 mtime 从新到旧，第 N+1 条及以后）；
  2. mtime 早于「今天 - days 天」的。
即：既保证总量不超过 --keep，也保证不会留着过期凭证。

安全性：
  - 默认 dry-run，只打印不删；必须显式 --apply 才真删；
  - 只处理 trace 目录下**直接子级**的 *.json 普通文件，不递归、不跟符号链接；
  - 不碰其他扩展名（目录内若有 *.log 之类一律跳过）；
  - 幂等：重复执行不会再删（第二次应输出「无需删除」）。

用法：
    python scripts/prune_traces.py                      # 演练，看会删哪些
    python scripts/prune_traces.py --apply              # 真删（默认 keep=200 / days=30）
    python scripts/prune_traces.py --keep 100 --days 7 --apply
"""

import argparse
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TRACE_DIR = REPO / "outputs" / "large" / "logs" / "trace"


def collect(trace_dir):
    """收集待评估文件：只取直接子级的 *.json 普通文件。"""
    items = []
    for p in trace_dir.iterdir():
        if not p.is_file() or p.suffix.lower() != ".json" or p.is_symlink():
            continue
        st = p.stat()
        items.append((p, st.st_mtime, st.st_size))
    items.sort(key=lambda x: x[1], reverse=True)  # 新 -> 旧
    return items


def plan(items, keep, days, now=None):
    """返回 (保留列表, 删除列表[(path, mtime, size, 原因)])。"""
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    kept, dropped = [], []
    for idx, (p, mtime, size) in enumerate(items):
        reasons = []
        if idx >= keep:
            reasons.append(f"超出最近 {keep} 条")
        if mtime < cutoff:
            reasons.append(f"早于 {days} 天")
        if reasons:
            dropped.append((p, mtime, size, "、".join(reasons)))
        else:
            kept.append((p, mtime, size))
    return kept, dropped


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


def main(argv=None):
    ap = argparse.ArgumentParser(description="裁剪 trace JSON（默认 dry-run）")
    ap.add_argument("--keep", type=int, default=200, help="保留最近多少条（默认 200）")
    ap.add_argument("--days", type=int, default=30, help="保留最近多少天（默认 30）")
    ap.add_argument("--dir", default=str(TRACE_DIR), help="trace 目录（默认 outputs/large/logs/trace）")
    ap.add_argument("--apply", action="store_true", help="真正删除；不加则只演练")
    args = ap.parse_args(argv)

    if args.keep < 1:
        print(f"参数错误：--keep 必须 >= 1，收到 {args.keep}", file=sys.stderr)
        return 2
    if args.days < 0:
        print(f"参数错误：--days 必须 >= 0，收到 {args.days}", file=sys.stderr)
        return 2

    trace_dir = Path(args.dir).resolve()
    if not trace_dir.is_dir():
        print(f"目录不存在，无需处理：{trace_dir}")
        return 0

    items = collect(trace_dir)
    kept, dropped = plan(items, args.keep, args.days)
    total_bytes = sum(s for _, _, s in items)
    free_bytes = sum(s for _, _, s, _ in dropped)

    print(f"目录：{trace_dir}")
    print(f"当前 {len(items)} 个 JSON，合计 {human(total_bytes)}")
    print(f"规则：保留最近 {args.keep} 条且不早于 {args.days} 天")
    print(f"计划保留 {len(kept)} 个，删除 {len(dropped)} 个（释放 {human(free_bytes)}）")

    if not dropped:
        print("无需删除：已在上限内，本次为幂等空跑。")
        return 0

    for p, mtime, size, reason in dropped:
        print(f"  - {p.name}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))}  "
              f"{human(size)}  [{reason}]")

    if not args.apply:
        print("\n以上为演练结果，未删除任何文件。确认无误后加 --apply 真删。")
        return 0

    failed = 0
    for p, _, _, _ in dropped:
        try:
            p.unlink()
        except OSError as exc:
            failed += 1
            print(f"  删除失败：{p.name} -> {exc}", file=sys.stderr)

    left = len(collect(trace_dir))
    print(f"\n已删除 {len(dropped) - failed} 个，失败 {failed} 个；现存 {left} 个，"
          f"释放 {human(free_bytes)}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
