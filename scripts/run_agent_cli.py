"""W3 Agent 命令行入口：问一句，答一句，trace 落盘。

用法：
    conda activate review-insight
    python scripts/run_agent_cli.py "手机数码的差评都在骂什么"
    python scripts/run_agent_cli.py "yf_amazon:4:790802 的原话" --show-trace
"""

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import run_agent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--show-trace", action="store_true")
    args = ap.parse_args()

    out = run_agent(args.question)
    print("=" * 60)
    print("问题：", args.question)
    print("=" * 60)
    print(out["answer"])
    print("=" * 60)
    print(f"工具调用 {len(out['trace']['tool_calls'])} 次 | "
          f"证据编号 {len(out['trace']['evidence_ids'])} 条 | "
          f"耗时 {out['trace']['elapsed']}s | "
          f"护栏拒答 {'是' if out['rejected'] else '否'}")
    if args.show_trace:
        print("\n--- trace（可回放）---")
        print(json.dumps(out["trace"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
