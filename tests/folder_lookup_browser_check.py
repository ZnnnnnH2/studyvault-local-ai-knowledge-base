"""Find a bundled answer beyond its 420-character preview and return from the exact message."""
import argparse
import asyncio
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Error, async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from browser_check import serve


def seed():
    app.restore_bundled()
    with app.connect() as db:
        fid=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'数据库与操作系统期末','数据库与操作系统期末')").lastrowid
        db.execute("""INSERT INTO topic_folder_message(folder_id,message_id)
            SELECT ?,m.message_id FROM message m JOIN conversation c USING(conversation_id) JOIN course co USING(course_id)
            WHERE co.course_code IN ('DB','OS') AND m.speaker='assistant'""",(fid,))
        other=db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'另一门课的样例','另一门课的样例')").lastrowid
        db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,1)",(other,))
        courses={r["course_code"]:r["course_id"] for r in db.execute("SELECT course_code,course_id FROM course")}
    return fid,courses


async def check(page, url, fid, courses, capture):
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    await page.goto(url+"#knowledge")
    await page.wait_for_function("window.studyReady===true")
    await page.locator('[data-knowledge-tab="folders"]').click()
    await page.locator(f'[data-folder="{fid}"]').click()
    panel=page.locator("[data-folder-detail]")
    query=panel.locator("[data-folder-query]")
    scope=panel.locator("[data-folder-course]")
    count=panel.locator("[data-folder-count]")
    rows=panel.locator("[data-folder-results] [data-open-mid]")
    await expect(count).to_have_text("共 178 条消息")
    await query.fill("ICP 条件下推")
    await query.press("Enter")
    await expect(count).to_have_text("1 / 178 条消息符合条件")
    await expect(rows).to_have_count(1)
    await expect(rows.locator("strong mark")).to_have_text("ICP 条件下推")
    await expect(rows).to_contain_text("看懂 EXPLAIN")
    await scope.select_option(str(courses["DB"]))
    await expect(count).to_have_text("1 / 178 条消息符合条件")
    if capture:
        await page.screenshot(path=str(capture/"folder-found-passage.png"))
    for width in (320,768,1024,1440):
        for scheme in ("light","dark"):
            await page.set_viewport_size({"width":width,"height":850})
            await page.emulate_media(color_scheme=scheme)
            assert await panel.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1"), (width,scheme,"命中片段")
    if capture:
        await page.set_viewport_size({"width":390,"height":844})
        await rows.first.evaluate("(el)=>el.scrollIntoView({block:'center'})")
        await page.screenshot(path=str(capture/"folder-found-passage-mobile.png"))
    await page.set_viewport_size({"width":1440,"height":930})
    await page.emulate_media(color_scheme="light")
    await rows.press("Enter")
    await expect(page.locator("#detail .message.search-hit")).to_have_attribute("data-message-id","165")
    marked=page.locator('#detail [data-message-id="165"] .ss-library-quote').first
    await expect(marked).to_have_text("ICP 条件下推")
    await expect(marked).to_be_focused()
    if capture:
        await page.screenshot(path=str(capture/"folder-source-passage.png"))
    await page.go_back()
    await expect(query).to_have_value("ICP 条件下推")
    await expect(scope).to_have_value(str(courses["DB"]))
    await expect(rows).to_be_focused()
    # An import/restore can replace the backing source after a result is visible.
    with app.connect() as db:
        original=db.execute("SELECT content FROM message WHERE message_id=165").fetchone()[0]
        db.execute("UPDATE message SET content=? WHERE message_id=165",("新的课程补充。"+original,))
    await rows.press("Enter")
    await expect(page.locator("#detail")).to_contain_text("这条消息在搜索后已修改")
    await expect(page.locator("#detail .ss-library-quote")).to_have_count(0)
    with app.connect() as db:
        db.execute("UPDATE message SET content=? WHERE message_id=165",(original,))
    await page.go_back()
    await expect(rows).to_be_focused()
    # Inline-code delimiters are present in the source and absent in rendered text.
    await query.fill("`type=ALL`")
    await query.press("Enter")
    code_source=panel.locator('[data-open-mid="165"]')
    await expect(code_source.locator('mark').first).to_have_text("`type=ALL`")
    await code_source.press("Enter")
    raw=page.locator('#detail [data-message-id="165"] .ss-source-context')
    await expect(raw).to_contain_text("原文 · 第 1 行")
    await expect(raw.locator("mark")).to_have_text("`type=ALL`")
    await page.go_back()
    await expect(code_source).to_be_focused()
    await query.fill("ICP 条件下推")
    await query.press("Enter")
    await expect(count).to_have_text("1 / 178 条消息符合条件")
    await scope.select_option(str(courses["OS"]))
    await expect(count).to_have_text("0 / 178 条消息符合条件")
    await expect(panel).to_contain_text("没有符合条件的消息")
    await panel.locator("[data-export-topic]").press("Enter")
    packet=page.get_by_role("dialog",name="导出学习包")
    await expect(packet.locator("#packet-counts")).to_contain_text("消息 178")
    await packet.locator("[data-close]").press("Enter")
    await panel.locator("[data-delete]").click()
    deletion=page.get_by_role("dialog",name="删除专题夹")
    await expect(deletion).to_contain_text("其中的 178 条消息")
    await deletion.press("Escape")
    await panel.locator("[data-clear-folder]").press("Enter")
    await expect(query).to_be_focused()
    await expect(count).to_have_text("共 178 条消息")
    await query.fill("索引")
    await query.press("Enter")
    await expect(count).to_have_text("21 / 178 条消息符合条件")
    await scope.select_option(str(courses["DB"]))
    await expect(count).to_have_text("18 / 178 条消息符合条件")
    await panel.locator('[data-page="1"]').press("Enter")
    await expect(panel.locator("[data-folder-page]")).to_have_text("2 / 2")
    await expect(rows).to_have_count(6)
    mids=await rows.evaluate_all("(items)=>items.map(el=>Number(el.dataset.openMid))")
    await rows.nth(2).press("Enter")
    await expect(page.locator("#detail .message.search-hit")).to_have_attribute("data-message-id",str(mids[2]))
    await page.go_back()
    await expect(panel.locator("[data-folder-page]")).to_have_text("2 / 2")
    await expect(rows.nth(2)).to_be_focused()
    await rows.nth(2).press("Enter")
    for mid in mids:
        deleted=await page.request.delete(url+f"/api/knowledge/folders/{fid}/messages/{mid}")
        assert deleted.ok
    await page.go_back()
    await expect(count).to_have_text("12 / 172 条消息符合条件")
    await expect(rows.first).to_be_focused()
    await expect(rows).to_have_count(12)

    blocked,release=asyncio.Event(),asyncio.Event()
    async def delay(route):
        if parse_qs(urlsplit(route.request.url).query).get("q")==["外键"]:
            blocked.set()
            await release.wait()
        try:
            await route.continue_()
        except Error:
            if not blocked.is_set():
                raise
    await page.route(f"**/api/knowledge/folders/{fid}?*", delay)
    await query.fill("外键")
    await query.press("Enter")
    await asyncio.wait_for(blocked.wait(),5)
    try:
        await query.fill("课程内不存在的字词")
        await query.press("Enter")
        await expect(count).to_have_text("0 / 172 条消息符合条件")
    finally:
        release.set()
    await page.unroute(f"**/api/knowledge/folders/{fid}?*",delay)
    await expect(rows).to_have_count(0)
    for width in (320,768,1024,1440):
        for scheme in ("light","dark"):
            await page.set_viewport_size({"width":width,"height":850})
            await page.emulate_media(color_scheme=scheme)
            assert await panel.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1"), (width,scheme)
    await page.locator('[data-folder]').filter(has_text="另一门课的样例").click()
    await expect(query).to_have_value("")
    await expect(count).to_have_text("共 1 条消息")
    other=int(await page.locator('[data-folder][aria-pressed="true"]').get_attribute("data-folder"))
    assert (await page.request.delete(url+f"/api/knowledge/folders/{other}")).ok
    await query.fill("外键")
    await query.press("Enter")
    await expect(panel.locator("[data-folder-error]")).to_contain_text("专题夹不存在")
    await panel.get_by_role("button",name="刷新专题夹列表").press("Enter")
    await expect(panel.locator("h2")).to_have_text("数据库与操作系统期末")
    await expect(query).to_have_value("")
    assert not errors,errors


async def main(args):
    old=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-folder-text-") as folder:
            app.DB_PATH=Path(folder)/"sample.sqlite3"
            fid,courses=seed()
            if args.capture:
                args.capture.mkdir(exist_ok=True,parents=True)
            with serve(app.DB_PATH) as url:
                async with async_playwright() as pw:
                    browser=await pw.chromium.launch(channel="msedge",headless=True)
                    try:
                        page=await browser.new_page(viewport={"width":1440,"height":930})
                        await check(page,url,fid,courses,args.capture)
                    finally:
                        await browser.close()
    finally:
        app.DB_PATH=old
    print("Folder full-text browser checks passed")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",type=Path)
    asyncio.run(main(parser.parse_args()))
