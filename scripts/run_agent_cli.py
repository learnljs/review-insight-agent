"""W3 Agent 命令行入口：问一句，答一句，trace 落盘。

用法：
    conda activate review-insight
    python scripts/run_agent_cli.py "手机数码的差评都在骂什么"
    python scripts/run_agent_cli.py "yf_amazon:4:790802 的原话" --show-trace

真实模型规划（T07）：
    set LLM_API_KEY=...            # 只从环境变量读，不要写进命令历史或代码
    python scripts/run_agent_cli.py "哪个品类差评最多" --planner llm --model gpt-4o-mini
    没有 key / 调用失败时自动回落规则版，trace 的 fallback_reason 会写原因。

真实模型作答（T23）：与网页共用同一份配置（页面「模型设置」保存的，或环境变量）：
    python scripts/run_agent_cli.py "手机数码的差评都在骂什么"          # 默认 auto
    python scripts/run_agent_cli.py "手机数码的差评都在骂什么" --answerer template  # 只看模板
    校验不过 / 调用失败时自动回落模板版，trace 的 answerer_fallback_reason 会写原因；
    trace 的 answerer_cache 记录这次是命中本机缓存还是重新生成。
"""

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.agent.run_agent import run_agent
from src.agent.llm_planner import build_planner
from src.agent import model_config
from src.agent.answer_cache import DEFAULT_CACHE as ANSWER_CACHE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--show-trace", action="store_true")
    ap.add_argument("--planner", choices=["rule", "llm"], default="rule",
                    help="rule=规则版（默认，可复现）；llm=真实模型规划，失败回落规则版")
    ap.add_argument("--answerer", choices=["auto", "llm", "template"], default="auto",
                    help="auto=按页面配置/环境变量用模型写解读（默认，失败回落模板）；"
                         "template=只用模板，用于离线对比")
    ap.add_argument("--model", default=None, help="模型名，如 gpt-4o-mini；缺省读页面配置或 LLM_MODEL")
    ap.add_argument("--timeout", type=float, default=20, help="模型调用超时秒数")
    args = ap.parse_args()

    planner = build_planner(args.planner, model=args.model, timeout=args.timeout)
    # 与网页共用同一份配置：页面上配好的模型，命令行直接可用
    answerer = model_config.runtime_answerer(args.answerer, timeout=args.timeout)
    if answerer is not None and args.model:
        answerer.model = args.model
    out = run_agent(args.question, planner=planner, answerer=answerer,
                    answer_cache=ANSWER_CACHE if answerer is not None else None)
    tr = out["trace"]
    print("=" * 60)
    print("问题：", args.question)
    print(f"计划器：{tr['planner']}（{tr['planner_latency_ms']} ms）"
          + (f" | 回落原因：{tr['fallback_reason']}" if tr.get("fallback_reason") else ""))
    if tr.get("answerer"):
        cache = tr.get("answerer_cache")
        cache_txt = {"hit": " | 命中本机缓存", "expired": " | 旧缓存失配已重建"}.get(cache, "")
        print(f"作答器：{tr['answerer']}（{tr['answerer_latency_ms']} ms）"
              + (f" | 回落模板：{tr['answerer_fallback_reason']}"
                 if tr.get("answerer_fallback_reason") else " | 解读由模型撰写")
              + cache_txt)
    else:
        print(f"作答器：模板版（{model_config.public_view()['state']}）")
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

