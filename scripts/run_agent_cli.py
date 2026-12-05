"""W3 Agent 命令行入口：问一句，答一句，trace 落盘。

用法：
    conda activate review-insight
    python scripts/run_agent_cli.py "手机数码的差评都在骂什么"
    python scripts/run_agent_cli.py "yf_amazon:4:790802 的原话" --show-trace

真实模型规划（T07）：
    set LLM_API_KEY=...            # 只从环境变量读，不要写进命令历史或代码
    python scripts/run_agent_cli.py "哪个品类差评最多" --planner llm --model gpt-4o-mini
    没有 key / 调用失败时自动回落规则版，trace 的 fallback_reason 会写原因。
"""

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import run_agent
from src.agent.llm_planner import build_planner


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--show-trace", action="store_true")
    ap.add_argument("--planner", choices=["rule", "llm"], default="rule",
                    help="rule=规则版（默认，可复现）；llm=真实模型规划，失败回落规则版")
    ap.add_argument("--model", default=None, help="模型名，如 gpt-4o-mini；缺省读 LLM_MODEL")
    ap.add_argument("--timeout", type=float, default=20, help="模型调用超时秒数")
    args = ap.parse_args()

    planner = build_planner(args.planner, model=args.model, timeout=args.timeout)
    out = run_agent(args.question, planner=planner)
    tr = out["trace"]
    print("=" * 60)
    print("问题：", args.question)
    print(f"计划器：{tr['planner']}（{tr['planner_latency_ms']} ms）"
          + (f" | 回落原因：{tr['fallback_reason']}" if tr.get("fallback_reason") else ""))
    print("=" * 60)
    print(out["answer"])
    print("=" * 60)
    print(f"工具调用 {len(tr['tool_calls'])} 次 | "
          f"证据编号 {len(tr['evidence_ids'])} 条 | "
          f"总耗时 {tr['elapsed']}s | "
          f"护栏拒答 {'是' if out['rejected'] else '否'}")
    if args.show_trace:
        print("\n--- trace（可回放）---")
        print(json.dumps(out["trace"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

