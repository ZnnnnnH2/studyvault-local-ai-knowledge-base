"""A browser Back arriving during final startup reads must restore the actual URL and citation."""
import asyncio
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
from browser_check import serve
from support import write_bundle


async def check(page,base):
    await page.goto(base+"/#ask")
    await page.wait_for_function("window.studyReady")
    await page.locator("#qa-items input").first.check()
    await page.locator("#qa-question").fill("外键如何维护参照完整性？")
    await page.locator("#qa-submit").click()
    await page.locator("#qa-response .ss-answer [data-citation]").first.click()
    await page.locator("#qa-original [data-message]").click()
    await expect(page.locator("#detail .ss-library-quote")).to_be_visible()
    blocked=asyncio.Event()
    release=asyncio.Event()

    async def hold_final_read(route):
        if await page.locator("#detail .message").count():
            blocked.set()
            await release.wait()
        await route.continue_()

    await page.route("**/api/library/recent",hold_final_read)
    try:
        await page.reload()
        await asyncio.wait_for(blocked.wait(),8)
        assert await page.evaluate("state.view==='library'")
        await page.go_back()
    finally:
        release.set()
    await page.wait_for_function("window.studyReady")
    await expect(page).to_have_url(base+"/#ask")
    await expect(page.locator("#qa-original")).to_be_visible()
    await expect(page.locator("#qa-original .ss-full mark")).to_contain_text("外键")
    assert await page.evaluate("state.view==='ask'")


async def main():
    with tempfile.TemporaryDirectory(prefix="studyvault-startup-back-") as folder:
        root=Path(folder)
        with patch.object(app,"DB_PATH",root/"personal.db"):
            app.restore_bundled(*write_bundle(root))
            with serve(app.DB_PATH) as base:
                async with async_playwright() as pw:
                    browser=await pw.chromium.launch(channel="msedge",headless=True)
                    try:
                        await check(await browser.new_page(),base)
                    finally:
                        await browser.close()
    print("PASS: browser Back during startup restores the URL, active view and saved citation.")


if __name__=="__main__":
    asyncio.run(main())
