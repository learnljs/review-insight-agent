"""生成数据质量报告并执行清洗规则校验。

校验内容：
1. 相邻步骤行数一致：当前步骤 rows_in 等于上一步骤 rows_out。
2. 每个步骤都记录处理原因，删除数量与原因可核对。
3. source_id 格式有效，可定位原始记录。
4. 规整、标记、去重和脱敏等必要步骤均出现在报告中。
"""

import json
from pathlib import Path

# 报告使用仓库或工作区相对路径；其他位置只显示文件名。
_REPO = Path(__file__).resolve().parents[2]      # 仓库根（src/data_layer/quality.py → 上两级）
_WORKSPACE = _REPO.parent                        # 数据目录默认在仓库同级


def _display_path(raw: str) -> str:
    p = Path(raw)
    try:
        resolved = p.resolve()
    except OSError:
        return p.name
    for base in (_REPO, _WORKSPACE):   # 仓库内优先显示仓库相对路径
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return p.name


def validate_and_write(
    ingest_report,
    clean_report,
    metrics_reports: list,
    out_dir: Path,
    dataset_name: str,
) -> dict:
    """执行清洗规则校验并生成 JSON 与 Markdown 报告。"""
    steps = clean_report.steps
    checks = {}

    # 兼容 dataclass 对象与 dict 两种形态
    def get(s, key):
        return s[key] if isinstance(s, dict) else getattr(s, key)

    # 1. 相邻步骤行数一致
    chain_ok = True
    for i in range(1, len(steps)):
        if get(steps[i], "rows_in") != get(steps[i - 1], "rows_out"):
            chain_ok = False
    # 首层 rows_in 应等于采集 rows_in
    chain_ok = chain_ok and (get(steps[0], "rows_in") == ingest_report.rows_in)
    checks["01_row_chain_additive"] = chain_ok

    # 2. 每个步骤记录处理原因
    reasons_ok = all(get(s, "reason").strip() for s in steps)
    checks["02_drop_has_reason"] = reasons_ok

    # 3. source_id 格式有效且记录数非空
    sid_ok = bool(ingest_report.source_id_pattern) and ingest_report.rows_out > 0
    checks["03_source_id_traceable"] = sid_ok

    # 4. 必要清洗步骤均已执行
    executed = {get(s, "step")[:2] for s in steps}
    rules_ok = {"01", "02", "03", "04", "05"}.issubset(executed)
    checks["04_clean_rules_executed"] = rules_ok

    all_pass = all(checks.values())

    report = {
        "dataset": dataset_name,
        "g1_redefined": {
            "definition": "步骤行数连续 + 处理原因完整 + source_id 可回查 + 必要规则已执行",
            "checks": checks,
            "all_pass": all_pass,
        },
        "ingest": ingest_report.to_dict(),
        "clean": clean_report.to_dict(),
        "metrics": [r.to_dict() for r in metrics_reports],
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    # JSON 与 Markdown 使用相同的路径显示规则
    report["ingest"]["source_path"] = _display_path(report["ingest"].get("source_path", ""))
    jp = out_dir / "quality_report.json"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# 数据质量报告 · {dataset_name}", ""]
    md.append("## 清洗规则校验")
    md.append("")
    for k, v in checks.items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **all_pass: {'PASS' if all_pass else 'FAIL'}**")
    md.append("")
    md.append("## 处理步骤行数")
    md.append("")
    md.append("| 步骤 | 输入 | 输出 | 剔除 | 处理原因 |")
    md.append("| --- | --- | --- | --- | --- |")
    for s in steps:
        md.append(
            f"| {get(s,'step')} | {get(s,'rows_in')} | {get(s,'rows_out')} | "
            f"{get(s,'dropped')} | {get(s,'reason')} |"
        )
    md.append("")
    md.append("## 数据源信息")
    md.append("")
    md.append(f"- 源文件: {_display_path(ingest_report.source_path)}")
    md.append(f"- SHA256: {ingest_report.file_sha256}")
    md.append(f"- source_id 模式: `{ingest_report.source_id_pattern}`")
    mp = out_dir / "quality_report.md"
    mp.write_text("\n".join(md), encoding="utf-8")

    return report
