# 评测题库

| 文件 | 用途 | 纪律 |
| --- | --- | --- |
| `questions.jsonl` | 50 题回归集：48 道分层问句 + 2 题非法参数工具直调，检查已知业务问法与系统约束是否退化 | 只订正题面中可由指标库复核的事实错误；不因分数不好删题或改期望，口径变化须同步 README 与方案说明 |
| `questions_holdout.jsonl` | 20 题独立集：检查未参与规划器规则修订的问法，重点观察口语表达 | 跑完后不再用于调参，不改题面、不删失败题；系统修改后另写新题集验收 |

两套都要求 `facts` 是 `metrics.db` 实测值，字符串匹配即命中，不用 LLM 裁判。

常用命令：

```powershell
python scripts/run_eval_v2.py --planner rule                 # 回归集 → eval_v2.*
python scripts/run_eval_v2.py --planner rule --questions tests/eval/questions_holdout.jsonl --tag holdout
                                                             # 独立集 → eval_v2_holdout.*
python scripts/check_eval_facts.py --questions tests/eval/questions_holdout.jsonl
```

读法：回归集看「已知错题有没有修掉」，独立集看「换个说法还认不认」。两组必须一起报，不能只报 48/48。
