"""Import, revise, verify and undo a course placement using the real Edge UI."""
import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from browser_check import serve
from chapter_review_fixture import CHAPTERS, SOURCE, seed


async def screenshot(page, path):
    await page.mouse.move(0, 0)
    await page.wait_for_function("getComputedStyle(document.querySelector('#toast')).opacity === '0'")
    await page.screenshot(path=str(path))


async def check(page, url, course, capture):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(url + "#knowledge")
    await page.wait_for_function("window.studyReady === true")
    await page.locator("[data-course]").select_option(str(course))
    summary = page.locator(".chapter-review-line")
    await expect(summary).to_contain_text("0 / 36")
    await page.locator("[data-import]").click()
    dialog = page.get_by_role("dialog", name="导入目录", exact=True)
    textarea = dialog.locator('[name="chapters"]')
    await textarea.fill("第31章 习题课\n第31章 重复编号")
    await dialog.get_by_role("button", name="导入到当前课程").click()
    await expect(dialog.get_by_role("alert")).to_contain_text("31 章重复")
    text = "# 第31章 习题课 | 栅栏、云杉、foreign key\n# 第32章 习题课 | 飞雪、桦林、消息标记"
    await dialog.locator('input[type="file"]').set_input_files({"name": SOURCE, "mimeType": "text/markdown",
                                                               "buffer": text.encode("utf-8")})
    await expect(textarea).to_have_value(text)
    await expect(dialog.locator('[name="source"]')).to_have_value(SOURCE)
    await dialog.get_by_role("button", name="导入到当前课程").click()
    await expect(dialog).to_have_count(0)
    await expect(summary).to_contain_text("19 / 36")
    await expect(page.locator("[data-chapter]")).to_have_count(2)
    await page.locator('[data-chapter="32"]').press("Enter")
    detail = page.locator("[data-chapter-detail]")
    await expect(detail).to_contain_text(SOURCE)
    alias = detail.locator('[data-open-cid="4"]')
    await expect(alias).to_contain_text("待确认的知识点「寒树」的别名「桦林备忘」")
    assert not await alias.get_attribute("data-open-mid")
    if capture:
        await screenshot(page, capture / "chapter-metadata-evidence.png")
    await alias.press("Enter")
    await expect(page.locator("#detail .message").first).to_be_visible()
    await expect(page.locator(".message.search-hit")).to_have_count(0)
    await page.go_back()
    await expect(alias).to_be_focused()

    toggle, pending = page.locator("[data-pending-toggle]"), page.locator("[data-pending-list]")
    await toggle.press("Enter")
    await pending.locator("[data-next]").press("Enter")
    await expect(pending.locator("[data-page-count]")).to_have_text("2 / 3")
    target = pending.locator('[data-open-cid="35"]')
    await target.press("Enter")
    await expect(page.locator("#detail .message").first).to_be_visible()
    await page.go_back()
    await expect(target).to_be_focused()
    await expect(pending.locator("[data-page-count]")).to_have_text("2 / 3")
    place = pending.locator('[data-place-cid="35"]')
    await place.press("Enter")
    form = pending.locator("[data-placement-editor]")
    await form.locator("select").select_option("31")
    await expect(form.locator("[data-selected-source]")).to_contain_text(SOURCE)
    if capture:
        await form.scroll_into_view_if_needed()
        await screenshot(page, capture / "chapter-review-unassigned.png")

    # A second client renames the target while the old assignment form is open.
    renamed = dict(CHAPTERS[0], title="课堂订正版")
    reply = await page.request.post(url + "/api/knowledge/outline", data={
        "course_id": course, "source": "第七周修订讲义", "chapters": [renamed]})
    assert reply.ok
    await form.get_by_role("button", name="确认归入").press("Enter")
    await expect(form.get_by_role("alert")).to_contain_text("章名已更新")
    await form.get_by_role("button", name="刷新目录").press("Enter")
    await place.press("Enter")
    await form.locator("select").select_option("31")
    await expect(form.locator("[data-selected-source]")).to_contain_text("第七周修订讲义")
    for width in (320, 768, 1024, 1440):
        for scheme in ("light", "dark"):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.emulate_media(color_scheme=scheme)
            assert await form.evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1"), (width, scheme, "归章表单")
            assert await page.locator("#knowledge").evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1"), (width, scheme, "章节页面")
    await page.emulate_media(color_scheme="light")
    await page.set_viewport_size({"width": 1440, "height": 950})
    await form.get_by_role("button", name="确认归入").press("Enter")
    await expect(summary).to_contain_text("20 / 36")
    await expect(page.locator("[data-go-assigned]")).to_be_focused()
    await page.locator("[data-go-assigned]").press("Enter")
    assigned = detail.locator('[data-open-cid="35"]')
    await expect(assigned).to_be_focused()
    await expect(assigned).to_contain_text("手动归入")
    await expect(detail.locator(".pagination")).to_contain_text("2 / 2")
    await expect(detail).to_contain_text("第七周修订讲义")
    if capture:
        await assigned.scroll_into_view_if_needed()
        await screenshot(page, capture / "chapter-review-placement.png")
    await detail.locator('[data-unassign="35"]').press("Enter")
    await expect(summary).to_contain_text("19 / 36")
    await expect(assigned).to_have_count(0)
    await toggle.click()
    await expect(pending.locator('[data-open-cid="35"]')).to_be_visible()
    assert not errors, errors


async def capture_bundled(browser, root, capture):
    app.DB_PATH = root / "bundled.sqlite3"
    app.restore_bundled()
    page = await browser.new_page(viewport={"width": 1440, "height": 980})
    try:
        with serve(app.DB_PATH) as url:
            await page.goto(url + "#knowledge")
            await page.wait_for_function("window.studyReady === true")
            await expect(page.locator(".chapter-review-line")).to_contain_text("35 / 38")
            await page.locator("[data-pending-toggle]").click()
            pending = page.locator("[data-pending-list]")
            await expect(pending.locator("[data-open-cid]")).to_have_count(3)
            await screenshot(page, capture / "chapter-bundled-unassigned.png")
            await page.locator("[data-import]").click()
            dialog = page.get_by_role("dialog", name="导入目录", exact=True)
            await dialog.locator('[name="chapters"]').fill("第12章 并发控制补充研读 | 补充讲义阅读清单")
            await dialog.locator('[name="source"]').fill("课堂补充研读目录")
            await dialog.get_by_role("button", name="导入到当前课程").click()
            await expect(dialog).to_have_count(0)
            row = pending.locator("article").filter(has_text="死锁检测等待图到底怎么看")
            await row.locator("[data-place-cid]").click()
            form = pending.locator("[data-placement-editor]")
            await form.locator("select").select_option("12")
            await form.get_by_role("button", name="确认归入").click()
            await expect(page.locator(".chapter-review-line")).to_contain_text("36 / 38")
            await page.locator("[data-go-assigned]").click()
            await expect(page.locator("[data-chapter-detail]")).to_contain_text("课堂补充研读目录")
            await expect(page.locator("[data-chapter-detail]")).to_contain_text("手动归入")
            await screenshot(page, capture / "chapter-bundled-placement.png")
    finally:
        await page.close()


async def main(args):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-course-review-edge-") as temporary:
            root = Path(temporary)
            app.DB_PATH = root / "synthetic.sqlite3"
            course = seed(root)
            if args.capture:
                args.capture.mkdir(exist_ok=True, parents=True)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="msedge", headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1440, "height": 950})
                    with serve(app.DB_PATH) as url:
                        await check(page, url, course, args.capture)
                    if args.capture:
                        await capture_bundled(browser, root, args.capture)
                finally:
                    await browser.close()
    finally:
        app.DB_PATH = original
    print("Chapter review browser checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    asyncio.run(main(parser.parse_args()))
