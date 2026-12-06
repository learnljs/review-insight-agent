# 评测题库

| 文件 | 用途 | 纪律 |
| --- | --- | --- |
| `questions.jsonl` | 50 题回归集（7 层 + 2 题工具直调），T16–T21 的修复就是对着它做的 | 可以修「题面写错的事实」，但不因分数不好删题、改期望；改了口径要在 README / 方案说明同步 |
| `questions_holdout.jsonl` | 20 题独立集（2026-12-06 新增），用来估「没调过参」的水平 | **跑完即冻结**：不拿它调规划器、不改题面、不删失败题；修完系统要另写第三套题验收 |

两套都要求 `facts` 是 `metrics.db` 实测值，字符串匹配即命中，不用 LLM 裁判。

常用命令：

```powershell
python scripts/run_eval_v2.py --planner rule                 # 回归集 → eval_v2.*
python scripts/run_eval_v2.py --planner rule --questions tests/eval/questions_holdout.jsonl --tag holdout
                                                             # 独立集 → eval_v2_holdout.*
python scripts/check_eval_facts.py --questions tests/eval/questions_holdout.jsonl
```

读法：回归集看「已知错题有没有修掉」，独立集看「换个说法还认不认」。两组必须一起报，不能只报 48/48。
