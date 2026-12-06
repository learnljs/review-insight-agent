# 页面截图

课程报告用的当前版本界面截图，共 6 张，均为浏览器实拍（非设计稿）。

| 文件 | 内容 |
| --- | --- |
| `00-role-gate.png` | 首次进入的身份选择：三类身份、可跳过、可随时从顶栏切换 |
| `01-dashboard.png` | 首屏数据看板：身份定位条、结论摘要 + 4 个 KPI + 一级类目差评率排名 |
| `02-aspects.png` | 方面下钻：选中一级类目后 8 个方面结构表 |
| `03-evidence.png` | 评论原文：按方面检索到的差评，每条带 `source_id`、星级、类目、年份 |
| `04-insight.png` | 洞察报告的结论与决策区：编号结论卡 + 对照值 + 跳转链接 |
| `05-ask.png` | 指标问答：回答 + 证据编号 + 执行轨迹 + 数字一致性校验 |

**版本**：2026-12-06 生成，页面版本 `v20261206a`（含当日的 C3 方向、热力图着色、KPI 副标题、锚点滚动修复、身份选择入口与阅读引导层，以及当日下午的浮层可访问性、吸顶偏移与窄屏顶栏修正）。

**重新生成**：先起服务 `python scripts/app_server.py --port 8799`，再执行
`python scripts/capture_screenshots.py --base-url http://127.0.0.1:8799`
（需要 `pip install playwright && playwright install chromium`）。脚本按固定顺序操作并检查页面无 JS 报错；截完核对顶栏版本号与代码一致。截图是页面产物，不纳入 `check_page_literals.py` 的源码扫描范围。
