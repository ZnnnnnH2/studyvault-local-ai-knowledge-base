"""Narrow-screen, keyboard and failed-upload recovery checks against a real local server."""
import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

from browser_check import app, serve
from import_scale_check import export


async def exercise(browser, url):
    page = await browser.new_page(viewport={"width":390,"height":844})
    errors = []
    page.on("pageerror", lambda error:errors.append(str(error)))
    await page.goto(url)
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'data')
    files = [{"name":name, "mimeType":"application/json", "buffer":export(group, size, 4)}
             for group, name, size in [(0,"week-one.json",30),(1,"week-two.json",8)]]
    await page.locator("#import-files").set_input_files(files)
    await page.locator("#import-form button").click()
    choice = page.locator("#import-choice-count")
    await expect(choice).to_have_text("已选 38 个会话")
    await expect(page.locator("[data-import-index]")).to_have_count(24)
    await page.locator("#import-preview [data-page-next]").click()
    await expect(page.locator("[data-import-index]")).to_have_count(14)
    await page.locator('[data-import-index="34"]').focus()
    await page.keyboard.press("Space")
    await expect(choice).to_have_text("已选 37 个会话")
    search = page.locator('#import-page-filter input')
    await search.fill("scale-00-002")
    await search.press("Enter")
    await expect(page.locator('[data-import-index]')).to_have_count(1)
    await expect(choice).to_have_text("已选 37 个会话")
    await page.locator("#start-import").focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#transfer-title")).to_have_text("导入完成")
    await expect(page.locator("#retry-import")).to_be_visible()
    await expect(page.locator("#transfer-counts")).to_contain_text("已导入 36 · 跳过 0 · 失败 1")
    await page.locator("#transfer-files summary").click()
    await expect(page.locator("#transfer-files ul")).to_contain_text("30/30 个会话")
    await expect(page.locator("#transfer-files ul")).to_contain_text("7/7 个会话")
    await page.locator("#transfer-all summary").click()
    await page.locator('#transfer-results select').select_option("FAILED")
    await expect(page.locator("#transfer-results ul")).to_contain_text("模拟暂不可写")
    await page.reload()
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'data')
    await expect(page.locator("#retry-import")).to_be_visible()
    await page.locator("#retry-import").focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#transfer-counts")).to_contain_text("已导入 37 · 跳过 0 · 失败 0")
    await expect(page.locator("#transfer-current")).to_contain_text("已尝试 2 次")
    await expect(page.locator("#retry-import")).to_be_hidden()
    await page.locator("#history-query").fill("week-two")
    await page.locator("#history-query").press("Enter")
    await expect(page.locator("[data-history-clear]")).to_be_visible()
    await expect(page.locator("#history-query")).to_be_focused()
    await expect(page.locator("[data-history-detail]")).to_have_count(1)
    await page.locator("[data-history-detail]").focus()
    await page.keyboard.press("Enter")
    modal = page.locator(".history-dialog")
    await expect(modal.locator(".stat-strip span").first).to_have_text("消息 148")
    await modal.locator("[data-histdetail-next]").focus()
    await page.keyboard.press("Enter")
    await expect(modal).to_contain_text("21–37 / 37")
    await page.keyboard.press("Escape")
    await expect(modal).not_to_be_visible()
    await expect(page.locator("[data-history-detail]")).to_be_focused()
    for width in (360,390,768,1280):
        await page.set_viewport_size({"width":width,"height":844})
        overflow = await page.evaluate("document.documentElement.scrollWidth-document.documentElement.clientWidth")
        if overflow > 1:
            edges = await page.evaluate("""() => [...document.querySelectorAll('main *,header *')]
                .filter(e=>e.getBoundingClientRect().right>innerWidth+1 && !e.closest('.table-scroll,.topnav'))
                .map(e=>[e.tagName,e.id||e.className,Math.round(e.getBoundingClientRect().right)]).slice(0,10)""")
            raise AssertionError((width,overflow,edges))
    assert not errors, errors
    await page.close()
    return {"preview":38, "selected":37, "first_attempt_success":36, "retries":1,
            "data_widths":[360,390,768,1280], "javascript_errors":errors}


async def main():
    original = app.import_parsed
    attempts = {}
    def one_failure(parsed, platform):
        sid = parsed["source_id"]
        attempts[sid] = attempts.get(sid,0)+1
        if sid == "scale-00-005" and attempts[sid] == 1:
            raise OSError("模拟暂不可写")
        return original(parsed,platform)
    with tempfile.TemporaryDirectory(prefix="studyvault-bulk-browser-") as workspace:
        with patch.object(app,"import_parsed",one_failure), serve(Path(workspace)/"test.db") as url:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="msedge",headless=True)
                try:
                    print(json.dumps(await exercise(browser,url),ensure_ascii=False))
                finally:
                    await browser.close()
    assert len(attempts) == 37 and sum(attempts.values()) == 38, attempts


if __name__ == "__main__":
    asyncio.run(main())
