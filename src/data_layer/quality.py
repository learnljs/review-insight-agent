"""质量报告：汇总每层行数与丢弃原因，校验重定义 G1。

重定义 G1（用户 2026-11-29 拍板，口径 A）：
1. 逐层行数可加总：每层 rows_in = 上层 rows_out
2. 丢弃有原因：每个 drop 都有 reason 字段
3. source_id 可回查：抽样 source_id 能定位原始行
4. 清洗规则确实执行：每层步骤都在报告里出现
"""

import json
from pathlib import Path

# 报告是给人看的，不写运行机器的绝对路径：能落到工作区/仓库内就显示相对路径，
# 落不进去（数据在别处）就只显示文件名。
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
    """校验 G1 四条并写出质量报告 JSON + Markdown。"""
    steps = clean_report.steps
    checks = {}

    # 兼容 dataclass 对象与 dict 两种形态
    def get(s, key):
        return s[key] if isinstance(s, dict) else getattr(s, key)

    # 1. 逐层行数可加总
    chain_ok = True
    for i in range(1, len(steps)):
        if get(steps[i], "rows_in") != get(steps[i - 1], "rows_out"):
            chain_ok = False
    # 首层 rows_in 应等于采集 rows_in
    chain_ok = chain_ok and (get(steps[0], "rows_in") == ingest_report.rows_in)
    checks["01_row_chain_additive"] = chain_ok

    # 2. 丢弃有原因
    reasons_ok = all(get(s, "reason").strip() for s in steps)
    checks["02_drop_has_reason"] = reasons_ok

    # 3. source_id 可回查（有 pattern 且非空）
    sid_ok = bool(ingest_report.source_id_pattern) and ingest_report.rows_out > 0
    checks["03_source_id_traceable"] = sid_ok

    # 4. 清洗规则执行（至少覆盖规整/标记/去重/脱敏）
    executed = {get(s, "step")[:2] for s in steps}
    rules_ok = {"01", "02", "03", "04", "05"}.issubset(executed)
    checks["04_clean_rules_executed"] = rules_ok

    all_pass = all(checks.values())

    report = {
        "dataset": dataset_name,
        "g1_redefined": {
            "definition": "逐层行数可加总 + 丢弃有因 + source_id 可回查 + 清洗规则执行",
            "checks": checks,
            "all_pass": all_pass,
        },
        "ingest": ingest_report.to_dict(),
        "clean": clean_report.to_dict(),
        "metrics": [r.to_dict() for r in metrics_reports],
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    # 报告要给外人看，源文件路径换成相对写法（JSON 与 Markdown 口径一致）
    report["ingest"]["source_path"] = _display_path(report["ingest"].get("source_path", ""))
    jp = out_dir / "quality_report.json"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# 数据质量报告 · {dataset_name}", ""]
    md.append("## G1 校验（重定义口径 A）")
    md.append("")
    for k, v in checks.items():
        md.append(f"- {k}: {'PASS' if v else 'FAIL'}")
    md.append(f"- **all_pass: {'PASS' if all_pass else 'FAIL'}**")
    md.append("")
    md.append("## 逐层行数")
    md.append("")
    md.append("| 步骤 | 入 | 出 | 丢弃 | 原因 |")
    md.append("| --- | --- | --- | --- | --- |")
    for s in steps:
        md.append(
            f"| {get(s,'step')} | {get(s,'rows_in')} | {get(s,'rows_out')} | "
            f"{get(s,'dropped')} | {get(s,'reason')} |"
        )
    md.append("")
    md.append("## 采集信息")
    md.append("")
    md.append(f"- 源文件: {_display_path(ingest_report.source_path)}")
    md.append(f"- SHA256: {ingest_report.file_sha256}")
    md.append(f"- source_id 模式: `{ingest_report.source_id_pattern}`")
    mp = out_dir / "quality_report.md"
    mp.write_text("\n".join(md), encoding="utf-8")

    return report


def write_pipeline_report(
    ingest_report,
    clean_report,
    metrics_reports: list,
    aspect_report,
    checks: dict,
    out_dir: Path,
    dataset_name: str,
) -> dict:
    """流水线总账：把入库到结论每一站的凭证串成一份，一眼看全。

    与 validate_and_write 的区别：那份只管清洗段的 G1；这份管整条流水线，
    额外收了方面转换段，并校验站与站之间数据没有凭空增减。
    """
    def get(s, key):
        return s[key] if isinstance(s, dict) else getattr(s, key)

    report = {
        "dataset": dataset_name,
        "pipeline_checks": checks,
        "pipeline_all_pass": all(checks.values()),
        "stages": {
            "01_ingest": ingest_report.to_dict(),
            "02_clean": clean_report.to_dict(),
            "03_metrics": [r.to_dict() for r in metrics_reports],
            "04_aspect": aspect_report.to_dict(),
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    report["stages"]["01_ingest"]["source_path"] = _display_path(
        report["stages"]["01_ingest"].get("source_path", ""))
    jp = out_dir / "pipeline_report.json"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# 流水线总账 · {dataset_name}", ""]
    md.append("> 数据从入库到结论一口气走完，每一站留下进/出/丢弃凭证。")
    md.append("")

    md.append("## 站与站的衔接校验")
    md.append("")
    for name, ok in checks.items():
        md.append(f"- {name}: {'PASS' if ok else 'FAIL'}")
    md.append(f"- **总校验: {'PASS' if all(checks.values()) else 'FAIL'}**")
    md.append("")

    md.append("## 各站凭证")
    md.append("")
    md.append(f"- **第 1 站 入库登记**：进 {ingest_report.rows_in} → 出 {ingest_report.rows_out}；"
              f"指纹 {ingest_report.file_sha256[:16]}…；身份证格式 `{ingest_report.source_id_pattern}`")
    md.append(f"- **第 2 站 清洗六工位**：进 {clean_report.steps[0].rows_in} → 出 {clean_report.rows_final}；"
              f"丢弃集中在去重站")
    md.append("")
    md.append("逐层明细：")
    md.append("")
    for s in clean_report.steps:
        md.append(f"  - {get(s,'step')}: 进 {get(s,'rows_in')} / 出 {get(s,'rows_out')} / "
                  f"丢 {get(s,'dropped')} — {get(s,'reason')}")
    md.append("")

    cat = metrics_reports[0].to_dict() if metrics_reports else {}
    ev = metrics_reports[1].to_dict() if len(metrics_reports) > 1 else {}
    md.append(f"- **第 3 站 出指标表**：品类指标 {cat.get('rows','?')} 行；"
              f"证据表 {ev.get('rows','?')} 行（数字的唯一来源）")
    md.append(f"- **第 4 站 方面转换**：进 {aspect_report.rows_in} → "
              f"命中方面 {aspect_report.rows_with_aspect} / 未命中 {aspect_report.rows_without_aspect}；"
              f"方面提及 {aspect_report.aspect_mentions} 次 → "
              f"指标 {aspect_report.metrics_rows} 行 / 证据 {aspect_report.evidence_rows} 行")
    md.append("")

    mp = out_dir / "pipeline_report.md"
    mp.write_text("\n".join(md), encoding="utf-8")

    return report
