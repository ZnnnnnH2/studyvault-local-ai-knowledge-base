"""Follow a renamed vocabulary term from either library search mode in Edge."""
import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.async_api import Error, async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from browser_check import serve
from support import write_bundle


def seed(directory):
    app.restore_bundled(*write_bundle(directory, 26))
    with TestClient(app.app) as client:
        tag = client.post("/api/conversations/1/tags", json={"tag_name": "云岫札记"}).json()["tag_id"]
        for cid in range(2, 21):
            client.post(f"/api/conversations/{cid}/tags", json={"tag_id": tag}).raise_for_status()
        client.patch(f"/api/tags/{tag}", json={"tag_name": "期中自测"}).raise_for_status()
        with app.connect() as db:
            course = db.execute("SELECT course_id FROM conversation LIMIT 1").fetchone()[0]
            mids = [r[0] for r in db.execute("SELECT MIN(message_id) FROM message WHERE conversation_id IN (1,21) GROUP BY conversation_id")]
            db.executemany("INSERT OR REPLACE INTO conversation_state(owner_id,conversation_id,is_favorite) VALUES(?,?,1)",
                           [(app.DEMO_USER_ID, 1), (app.DEMO_USER_ID, 21)])
        point = client.post("/api/knowledge-points", json={"point_name": "云岫札记", "course_id": course}).json()["point_id"]
        for mid in mids:
            client.post("/api/annotations", json={"annotation_type": "QUESTION", "message_id": mid,
                        "content": "课程自测用整理记录", "point_ids": [point]}).raise_for_status()
        client.patch(f"/api/knowledge-points/{point}", json={"point_name": "关系约束练习"}).raise_for_status()
        client.post("/api/knowledge/saved-searches", json={"name": "旧词收藏", "criteria": {
            "q": "云岫札记", "search_mode": "hybrid", "favorites_only": True}}).raise_for_status()


async def check(page, url, capture):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(url + "#library")
    await page.wait_for_function("window.studyReady === true")
    query, search = page.locator("#query"), page.locator("#search-button")
    preview = page.locator("#vocabulary-association-status")
    entry = preview.locator("[data-open-associations]")
    dialog = page.get_by_role("dialog", name="关联会话", exact=True)
    results = page.locator("#conversation-list .conversation-item")
    await query.fill("云岫札记")
    await search.click()
    await expect(entry).to_contain_text("21")
    await expect(results).to_have_count(0)
    if capture:
        await page.screenshot(path=str(capture / "vocabulary-alias-entry.png"))
    await entry.press("Enter")
    await expect(dialog.locator("[data-count]")).to_contain_text("21 个会话")
    await expect(dialog.locator("[data-terms]")).to_contain_text("别名「云岫札记」")
    await dialog.locator("[data-kind]").select_option("point")
    await expect(dialog.locator("[data-count]")).to_contain_text("2 个会话")
    await dialog.locator("[data-kind]").select_option("tag")
    await expect(dialog.locator("[data-count]")).to_contain_text("20 个会话")
    await dialog.locator("[data-next]").press("Enter")
    await expect(dialog.locator("[data-count]")).to_contain_text("第 2 / 3 页")
    button = dialog.locator("[data-linked-cid]").first
    cid = await button.get_attribute("data-linked-cid")
    await button.press("Enter")
    await expect(dialog).to_have_count(0)
    await expect(page.locator("#detail .message").first).to_be_visible()
    await page.go_back()
    await expect(dialog.locator("[data-kind]")).to_have_value("tag")
    await expect(dialog.locator("[data-count]")).to_contain_text("第 2 / 3 页")
    await expect(dialog.locator(f'[data-linked-cid="{cid}"]')).to_be_focused()
    await dialog.press("Escape")
    await expect(entry).to_be_focused()
    await page.wait_for_function("!history.state?.viewContext?.association")

    await page.locator("#saved-searches-open").click()
    manager = page.get_by_role("dialog", name="保存的搜索")
    await manager.locator("[data-open]").filter(has_text="旧词收藏").click()
    await expect(manager).to_have_count(0)
    await expect(page.locator("#favorites-only")).to_be_checked()
    await expect(page.locator("#search-mode")).to_have_value("hybrid")
    await expect(entry).to_have_text("查看关联会话（2）")
    await expect(results).to_have_count(0)
    await entry.press("Enter")
    await expect(dialog.locator("[data-count]")).to_contain_text("2 个会话")
    if capture:
        await page.screenshot(path=str(capture / "vocabulary-alias-conversations.png"))
    await page.set_viewport_size({"width": 320, "height": 760})
    assert await dialog.evaluate("(el)=>el.scrollWidth <= el.clientWidth + 1")
    await dialog.press("Escape")
    await page.set_viewport_size({"width": 1440, "height": 950})
    await page.reload()
    await page.wait_for_function("window.studyReady === true")
    await expect(entry).to_have_text("查看关联会话（2）")
    await expect(dialog).to_have_count(0)
    await page.locator("#source-filter").select_option(label="Gemini CLI")
    await expect(entry).to_contain_text("0")
    await entry.click()
    await expect(dialog.locator("[data-count]")).to_contain_text("没有符合筛选条件的关联会话")
    await dialog.press("Escape")

    # Release the previous query only after the later search has finished.
    blocked, release = asyncio.Event(), asyncio.Event()
    async def delay(route):
        body = json.loads(route.request.post_data or "{}")
        if body.get("criteria", {}).get("q") == "期中自测":
            blocked.set()
            await release.wait()
        try:
            await route.continue_()
        except Error:
            if not blocked.is_set():
                raise
    await page.route("**/api/knowledge/term-associations", delay)
    await query.fill("期中自测")
    await search.click()
    await asyncio.wait_for(blocked.wait(), 5)
    try:
        await query.fill("不属于词库的查找词")
        async with page.expect_response(lambda r: r.url.endswith("/term-associations")
                and "不属于词库" in (r.request.post_data or "")):
            await search.click()
    finally:
        release.set()
    await expect(entry).to_have_count(0)
    assert not errors, errors


async def main(args):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-vocab-links-edge-") as temporary:
            root = Path(temporary)
            app.DB_PATH = root / "synthetic.sqlite3"
            seed(root)
            if args.capture:
                args.capture.mkdir(exist_ok=True, parents=True)
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="msedge", headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1440, "height": 950})
                    with serve(app.DB_PATH) as url:
                        await check(page, url, args.capture)
                finally:
                    await browser.close()
    finally:
        app.DB_PATH = original
    print("Vocabulary association browser checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    asyncio.run(main(parser.parse_args()))
