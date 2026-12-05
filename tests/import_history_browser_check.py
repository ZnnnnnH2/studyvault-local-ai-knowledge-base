"""Real browser acceptance for an incremental upload, retained notes, source navigation and batch removal."""
import asyncio
import json
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

from browser_check import serve
from import_scale_check import export
from test_chatgpt_export import export_fixture, node


async def check(url):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="msedge", headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1400, "height": 910})
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            await page.goto(url)
            await page.wait_for_function("window.studyReady === true")
            await open_view(page, 'data')
            data = export_fixture()[0]

            async def upload(name, status):
                await page.locator("#import-files").set_input_files({"name": name, "mimeType": "application/json",
                    "buffer": json.dumps([data], ensure_ascii=False).encode()})
                await page.locator("#import-form button").click()
                await expect(page.locator("#import-preview")).to_contain_text(status)
                await page.locator("#start-import").click()
                await expect(page.locator("#transfer-files")).to_contain_text(name)
                await expect(page.locator("#transfer-title")).to_have_text("导入完成")
                await expect(page.locator("#import-history")).to_contain_text("文件上传")

            await upload("week-1.json", "可新增")
            await page.locator("[data-history-detail]").first.click()
            modal = page.locator(".history-dialog")
            await expect(modal).to_contain_text("week-1.json")
            await modal.locator("[data-cid]").click()
            await page.locator("[data-history-branches]").click()
            await expect(modal).to_contain_text("旧问题")
            await expect(modal).not_to_contain_text("print(1)")
            await modal.locator("[data-history-close]").click()
            detail = (await page.request.get(url + "/api/conversations/1"))
            body = await detail.json()
            mid = body["messages"][1]["message_id"]
            note = await page.request.post(url + "/api/annotations", data={"message_id": mid, "annotation_type": "QUESTION", "content": "外键的原始定义"})
            note_id = (await note.json())["annotation_id"]
            await page.request.post(f"{url}/api/mistakes/{note_id}/card", data={})
            await open_view(page, 'data')
            data["mapping"]["a2"]["children"] = ["u3"]
            data["mapping"]["u3"] = node("u3", "a2", [], "user", "续导第三问", 1757000010)
            data["current_node"] = "u3"
            await upload("week-2.json", "可续导")
            await expect(page.locator("[data-history-detail]")).to_have_count(2)
            await page.locator("#history-query").fill("week-2")
            await page.locator("#history-query").press("Enter")
            await expect(page.locator("[data-history-detail]")).to_have_count(1)
            await expect(page.locator("#history-query")).to_be_focused()
            await page.locator('[data-history-detail="2"]').click()
            await expect(modal.locator('[data-records="cards"]')).to_have_text("复习卡 1")
            await modal.locator('[data-records="cards"]').click()
            await modal.locator('[data-record]').click()
            await expect(modal).to_contain_text("week-1.json")
            await modal.locator('[data-history-back]').click()
            await expect(modal.locator('[data-record]')).to_have_count(1)
            await modal.locator('[data-history-back]').click()
            await modal.locator('[data-records="annotations"]').click()
            await expect(modal.locator('[data-record]')).to_contain_text("外键的原始定义")
            await modal.locator('[data-history-back]').click()
            await modal.locator("[data-cid]").click()
            await page.locator("#detail [data-card-trace]").click()
            await expect(modal).to_contain_text("外键的原始定义")
            await expect(modal).to_contain_text("week-2.json")
            await expect(modal).to_contain_text("week-1.json")
            await modal.locator("[data-history-close]").click()
            await open_view(page, 'data')
            await page.locator('[data-history-select="2"]').check()
            await page.locator('[data-history-action="archive"]').click()
            await expect(page.locator("#import-history tbody tr").first.locator("td").last).to_have_text("已归档")
            await page.locator('[data-history-select="2"]').check()
            await page.locator('[data-history-action="delete"]').click()
            await expect(modal).to_contain_text("其他批次也包含的 6 条消息会保留")
            await expect(modal.locator("[data-cancel]")).to_be_focused()
            fallback=modal.locator(".delta-tail summary")
            await expect(fallback).to_contain_text("1 个保留的会话将改用其他来源的分支")
            await fallback.press("Enter")
            await expect(modal.locator(".delta-tail")).to_contain_text("改用批次 #1 的 week-1.json")
            await page.keyboard.press("Escape")
            await expect(page.locator('[data-history-action="delete"]')).to_be_focused()
            await page.keyboard.press("Enter")
            await modal.locator("[data-confirm]").click()
            await expect(page.locator("#history-query")).to_be_focused()
            await expect(page.locator("#import-history")).to_contain_text("没有匹配的批次")
            await page.locator("[data-history-clear]").click()
            await expect(page.locator("[data-history-detail]")).to_have_count(1)
            await open_view(page, 'ask')
            await page.locator("#grounded-qa .ss-material summary").first.click()
            await page.locator("#qa-material-title").fill("外键讲义")
            await page.locator("#qa-material-content").fill("外键用于保证数据库的参照完整性。")
            await page.locator("#qa-material-form button").click()
            await expect(page.locator("#qa-chosen")).to_contain_text("外键讲义")
            await page.locator("#qa-question").fill("外键是什么")
            await page.locator("#qa-submit").click()
            await page.locator("[data-qa-continue]").click()
            await expect(page.locator("#qa-continuation")).to_contain_text("外键是什么")
            await page.locator("#qa-question").fill("它如何检查")
            await page.locator("#qa-submit").click()
            await expect(page.locator("[data-qa-continue]")).to_have_count(1)
            await page.reload()
            await page.wait_for_function("window.studyReady === true")
            await open_view(page, 'ask')
            await page.locator("#qa-branches > summary").click()
            await page.locator("#qa-branches [data-root]").click()
            await page.locator("#qa-branches [data-turn]").first.click()
            await expect(page.locator("[data-qa-saved]")).to_contain_text("外键讲义")
            await page.locator("[data-qa-fork]").click()
            await expect(page.locator("#qa-chosen")).to_contain_text("外键讲义")
            await page.locator("#qa-question").fill("外键和主键有什么联系")
            await page.locator("#qa-submit").click()
            await expect(page.locator("#qa-branches [data-turn]")).to_have_count(3)
            # Follow a side answer across the common ancestor's page and return to its own segment.
            data = json.loads(export(2, 1, 70))[0]
            side_text = "侧枝入口。" + "外键检查应关联同一事务的可见行。" * 9 + "这里是完整回答的结尾。"
            data["mapping"]["n40"]["children"].append("side")
            data["mapping"]["side"] = node("side", "n40", [], "assistant", side_text, 1757000011)
            await open_view(page, 'data')
            await upload("long-branches.json", "可新增")
            await page.locator("#history-query").fill("long-branches")
            await page.locator("#history-query").press("Enter")
            await expect(page.locator("[data-history-detail]")).to_have_count(1)
            await page.locator("[data-history-detail]").click()
            await expect(modal).to_contain_text("long-branches.json")
            await modal.locator("[data-cid]").click()
            await page.set_viewport_size({"width":390,"height":844})
            await page.locator("[data-history-branches]").click()
            await expect(modal.locator("[data-node]")).to_have_count(32)
            await modal.locator("[data-treepage-next]").click()
            await expect(modal).to_contain_text("33–64 / 71")
            await modal.get_by_role("searchbox").fill("侧枝入口")
            await modal.get_by_role("searchbox").press("Enter")
            await modal.locator("[data-node] summary").press("Enter")
            await expect(modal.locator("[data-node] p")).to_have_text(side_text)
            await modal.locator("[data-mid]").click()
            await expect(page.locator("#detail")).to_contain_text(side_text)
            await page.locator("#detail [data-prev]").first.click()
            await expect(page.locator("#detail")).to_contain_text("第 1–30 条")
            await expect(page.get_by_role("button",name="返回主线")).to_be_visible()
            await page.reload()
            await page.wait_for_function("window.studyReady === true")
            await page.locator("#detail [data-next]").first.click()
            await expect(page.locator("#detail")).to_contain_text(side_text)
            await page.get_by_role("button",name="返回主线").click()
            await expect(page.locator("#detail")).to_contain_text("70 条消息")
            await expect(page.get_by_role("button",name="返回主线")).to_have_count(0)
            await expect(page.locator("#app-status")).to_be_empty()
            assert not page_errors, page_errors
            print("PASS: upload, update, source branches, card lineage, archive/delete, saved Q&A follow-up and sibling fork after reload")
        finally:
            await browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="studyvault-history-browser-") as directory:
        with serve(Path(directory) / "history.sqlite3") as address:
            asyncio.run(check(address))
