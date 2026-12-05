"""Check direct search, secondary evidence, pagination and browser Back in real Edge."""
import argparse
import asyncio
import re
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))
import app
from browser_check import serve
from run_knowledge_relevance_eval import index


async def check(page, url, with_vectors, capture):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(url + "#library")
    await page.wait_for_function("window.studyReady === true")
    await page.locator("#search-mode").select_option("hybrid")
    query = page.locator("#query")
    await query.fill("莫扎特长笛协奏曲第二乐章")
    await page.locator("#search-button").click()
    weak = page.locator("#knowledge-search-status [data-weak-list]")
    results = page.locator("#conversation-list .conversation-item")
    await expect(weak).to_be_visible()
    await expect(results).to_have_count(0)
    await weak.press("Enter")
    dialog = page.get_by_role("dialog", name="相关度较低的会话")
    entries = dialog.locator("[data-weak-cid]")
    await expect(entries).to_have_count(8)
    await expect(dialog.locator("[data-prev]")).to_be_disabled()
    if capture:
        await page.screenshot(path=str(capture / "search-weak-evidence.png"))
    await dialog.locator("[data-next]").press("Enter")
    await expect(dialog.locator("[data-weak-count]")).to_contain_text("第 2 / 2 页")
    await expect(dialog.locator("[data-weak-count]")).to_be_focused()
    selected = await entries.first.get_attribute("data-weak-cid")
    await entries.first.press("Enter")
    await expect(dialog).to_have_count(0)
    await expect(page).to_have_url(re.compile(r"#library/" + selected + r"(?:/|$)"))
    await expect(page.locator("#detail .message").first).to_be_visible()
    await page.go_back()
    await expect(dialog.locator("[data-weak-count]")).to_contain_text("第 2 / 2 页")
    await expect(dialog.locator(f'[data-weak-cid="{selected}"]')).to_be_focused()
    await page.set_viewport_size({"width": 320, "height": 760})
    assert await dialog.evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1"), "线索对话框横向溢出"
    await dialog.press("Escape")
    await expect(weak).to_be_focused()
    await page.wait_for_function("!history.state?.viewContext?.weak")
    await page.set_viewport_size({"width": 1440, "height": 950})
    await query.fill("两个表之间怎么防止挂空的引用" if with_vectors else "外键")
    await page.locator("#search-button").click()
    await results.filter(has_text="外键与参照完整性到底保证啥").click()
    details = page.locator(".knowledge-ranking")
    await details.locator("summary").press("Enter")
    await expect(details).to_contain_text("综合得分")
    if with_vectors:
        await expect(details).to_contain_text("含义相近的消息")
        await expect(details).to_contain_text("第 3 名")
    if capture:
        await details.scroll_into_view_if_needed()
        await page.screenshot(path=str(capture / "search-ranking-evidence.png"))
    await page.locator("#search-mode").select_option("keyword")
    await query.fill("外键")
    await page.locator("#search-button").click()
    await expect(weak).to_have_count(0)
    await expect(results.first).to_be_visible()
    assert not errors, errors


async def main(args):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-relevance-edge-") as temporary:
            app.DB_PATH = Path(temporary) / "synthetic.sqlite3"
            app.restore_bundled()
            with_vectors = bool(args.local_model or args.vector_fixture)
            if with_vectors:
                with TestClient(app.app) as client:
                    index(client, args.vector_fixture)
            if args.capture:
                args.capture.mkdir(exist_ok=True, parents=True)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="msedge", headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1440, "height": 950})
                    with serve(app.DB_PATH) as url:
                        await check(page, url, with_vectors, args.capture)
                finally:
                    await browser.close()
    finally:
        app.DB_PATH = original
    print("Knowledge relevance browser checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-model", action="store_true")
    parser.add_argument("--vector-fixture", type=Path)
    parser.add_argument("--capture", type=Path)
    asyncio.run(main(parser.parse_args()))
