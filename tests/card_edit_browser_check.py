"""Two actual Edge tabs reconcile a changed answer without discarding either draft."""
import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright,expect
from browser_check import app,serve
from support import write_bundle


async def verify(url,capture):
    async with async_playwright() as runtime:
        browser=await runtime.chromium.launch(channel="msedge",headless=True)
        try:
            context=await browser.new_context(viewport={"width":320,"height":780})
            first,second=await context.new_page(),await context.new_page()
            async def editor(page):
                await page.goto(url+"/#review")
                await page.wait_for_function("window.studyReady")
                await page.locator(".managed-card summary").click()
                return page.locator(".card-edit-form")
            a,b=await asyncio.gather(editor(first),editor(second))
            aq,aa=a.locator("[name=question]"),a.locator("[name=answer]")
            await aq.fill("草稿题面：什么是参照完整性？")
            await aa.fill("草稿答案：约束引用关系。")
            await b.locator("[name=question]").fill("另一页已保存的题面")
            await b.locator("[name=answer]").fill("另一页已保存的答案。")
            await b.get_by_role("button",name="保存",exact=True).click()
            await expect(second.locator(".managed-card summary")).to_contain_text("另一页已保存的题面")
            # A background re-render must keep the original edit baselines.
            await first.evaluate("window.usability.loadCards()")
            await a.get_by_role("button",name="保存",exact=True).click()
            panel=a.locator("[data-edit-conflict]")
            await expect(panel).to_be_visible()
            await expect(a.get_by_role("button",name="保存",exact=True)).to_be_disabled()
            await expect(aq).to_have_value("草稿题面：什么是参照完整性？")
            await expect(aa).to_have_value("草稿答案：约束引用关系。")
            await expect(panel).to_contain_text("另一页已保存的答案。")
            assert await panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            if capture:
                capture.mkdir(parents=True,exist_ok=True)
                await first.set_viewport_size({"width":1440,"height":960})
                await panel.scroll_into_view_if_needed()
                await first.screenshot(path=str(capture/"06-card-edit-conflict.png"),animations="disabled")
                await first.set_viewport_size({"width":320,"height":780})
            await panel.locator("div").filter(has_text="问题 · 已保存的版本").get_by_role("button",name="使用已保存的内容").press("Enter")
            await expect(aq).to_have_value("另一页已保存的题面")
            await panel.get_by_role("button",name="保留我的修改").press("Enter")
            save=a.get_by_role("button",name="保存",exact=True)
            await expect(save).to_be_focused()
            await save.press("Enter")
            await expect(first.locator(".managed-card")).not_to_have_attribute("open","")
            rows=await (await first.request.get(url+"/api/reviews/cards")).json()
            assert [(r["question"],r["answer"]) for r in rows["items"]]==[("另一页已保存的题面","草稿答案：约束引用关系。")]
            print("PASS: two Edge tabs, two field conflicts, background refresh, independent choices, focus, 320px")
        finally:
            await browser.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="studyvault-card-edit-") as folder:
        tmp=Path(folder)
        with patch.object(app,"DB_PATH",tmp/"demo.db"):
            app.restore_bundled(*write_bundle(tmp,1))
            with app.connect() as db:
                db.execute("""INSERT INTO review_card(owner_id,message_id,question,answer,due_at)
                              VALUES(1,1,'参照完整性如何检查？','检查主外键。','2099-01-01')""")
        with serve(tmp/"demo.db") as url:
            asyncio.run(verify(url,args.capture))
