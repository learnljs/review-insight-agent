"""重拍 docs/screenshots 里的六张界面截图（浏览器实拍，非设计稿）。

前置：
  pip install playwright
  playwright install chromium
  python scripts/app_server.py --port 8799   # 另一个终端

运行：
  python scripts/capture_screenshots.py --base-url http://127.0.0.1:8799

脚本只做「打开页面、点几下、截图」，不写任何业务数字；版本号由页面自己渲染。
若页面顶栏版本与 docs/screenshots/README.md 不一致，先重建页面再拍。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "screenshots"

# 截图统一 1440×1000（报告正文按 16:10 排版，缩到半栏仍能看清表头）
VIEWPORT = {"width": 1440, "height": 1000}


async def capture(base_url: str, out_dir: Path) -> list[str]:
    from playwright.async_api import async_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    written: list[str] = []

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        context = await browser.new_context(viewport=VIEWPORT, device_scale_factor=1,
                                            locale="zh-CN")
        page = await context.new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        await page.goto(base_url, wait_until="networkidle")
        await page.wait_for_selector("#roleGate", state="visible", timeout=15000)
        await page.wait_for_timeout(600)
        await page.screenshot(path=str(out_dir / "00-role-gate.png"))
        written.append("00-role-gate.png")

        # 从「先不选择」进入看板：这是大多数读者第一次看到的页面
        await page.click(".gate-skip")
        await page.wait_for_timeout(900)
        await page.evaluate("window.scrollTo(0, 0)")
        await page.screenshot(path=str(out_dir / "01-dashboard.png"))
        written.append("01-dashboard.png")

        # 品类 → 方面：点表格首行（服饰服装，差评率最高）
        await page.click("#catTable tr[data-cat]")
        await page.wait_for_timeout(1200)
        await page.evaluate("""() => {
            const el = document.querySelector('.module');
            const top = el.getBoundingClientRect().top + window.scrollY - 78;
            window.scrollTo(0, top);
        }""")
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(out_dir / "02-aspects.png"))
        written.append("02-aspects.png")

        # 方面 → 原文：点第一行，右侧出现该方面的差评原话
        await page.click("#aspectTable tbody tr[data-aspect] td")
        await page.wait_for_timeout(1800)
        await page.evaluate("""() => {
            const el = document.querySelector('.module');
            const top = el.getBoundingClientRect().top + window.scrollY - 78;
            window.scrollTo(0, top);
        }""")
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(out_dir / "03-evidence.png"))
        written.append("03-evidence.png")

        # 指标问答：回答、证据编号、执行轨迹、数字一致性校验都要在同一屏；
        # 问题与左侧当前筛选（服饰服装）保持一致，避免截图里两个类目打架
        await page.fill("#question", "服饰服装的差评集中在哪些方面")
        await page.click("#askBtn")
        await page.wait_for_selector(".msg.agent", timeout=90000)
        await page.wait_for_timeout(800)
        await page.evaluate("window.scrollTo(0, 0)")
        # 回答区自己有滚动条：回到顶部，标题、读法条和下一步按钮才能同屏
        await page.evaluate("document.getElementById('chat').scrollTop = 0")
        await page.wait_for_timeout(300)
        await page.screenshot(path=str(out_dir / "05-ask.png"))
        written.append("05-ask.png")

        # 洞察报告：吸顶导航 + 结论卡 + 决策区
        await page.click("#tabBtn-insight")
        await page.wait_for_timeout(2500)
        await page.evaluate("""() => {
            const el = document.querySelector('.concl-list');
            const top = el.getBoundingClientRect().top + window.scrollY - 122;
            window.scrollTo(0, top);
        }""")
        await page.wait_for_timeout(600)
        await page.screenshot(path=str(out_dir / "04-insight.png"))
        written.append("04-insight.png")

        # 数据概览：「这批数据是什么」卡——读者看不到原始文件，这张卡交代来源与规模
        await page.evaluate("""() => {
            const el = document.getElementById('overviewHost');
            const top = el.getBoundingClientRect().top + window.scrollY - 76;
            window.scrollTo(0, top);
        }""")
        await page.wait_for_timeout(600)
        await page.screenshot(path=str(out_dir / "06-data-note.png"))
        written.append("06-data-note.png")

        await browser.close()

    if errors:
        print("页面报错：")
        for e in errors[:10]:
            print(" -", e)
        raise SystemExit(1)
    return written


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-url", default="http://127.0.0.1:8799")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    try:
        written = asyncio.run(capture(args.base_url.rstrip("/") + "/", Path(args.out)))
    except ImportError:
        print("缺少 playwright：pip install playwright && playwright install chromium")
        return 2
    print(f"已生成 {len(written)} 张：{'、'.join(written)}")
    print(f"目录：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
