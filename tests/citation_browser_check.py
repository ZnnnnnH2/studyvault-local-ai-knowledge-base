"""Use a synthetic edited lecture to verify exact and ambiguous citations in Edge."""
import asyncio
import argparse
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
from browser_check import serve
from support import write_bundle


async def check(page, base, capture=None):
    phrase="外键保障参照完整性。"
    original="🙂课前提问只是复述："+phrase+"\r\n  "+phrase+"\n以下是课后核对。"
    with app.connect() as db:
        row=db.execute("""SELECT m.message_id,c.conversation_id,c.title FROM message m
                          JOIN conversation c USING(conversation_id) WHERE m.speaker='assistant' ORDER BY m.message_id LIMIT 1""").fetchone()
        def set_body(content):
            with app.connect() as conn:
                conn.execute("UPDATE message SET content=? WHERE message_id=?",(content,row["message_id"]))
    set_body(original)
    await page.goto(base+"/#ask")
    await page.locator("#qa-query").fill(row["title"])
    await page.locator("#qa-query").press("Enter")
    await expect(page.locator("#qa-items input")).to_have_count(1)
    await page.locator("#qa-items input").check()
    await page.locator("#qa-question").fill("外键")
    async with page.expect_response(lambda r:r.url.endswith("/api/study/ask") and r.request.method=="POST") as request:
        await page.locator("#qa-submit").click()
    answer=await(await request.value).json()
    idx=next(i for i,c in enumerate(answer["citations"]) if c["quote"]==phrase)
    ref=page.locator(f'#qa-response .ss-answer [data-citation="{idx}"]')
    dialog=page.locator("#qa-original")
    status=dialog.locator("[data-status]")
    live=dialog.locator(".ss-full mark")
    async def open_ref():
        await ref.click()
        await expect(dialog).to_be_visible()
    async def close_ref():
        await dialog.locator("[data-close]").click()
    await open_ref()
    await expect(status).to_contain_text("第 2 行")
    await expect(live).to_have_text(phrase)
    assert await live.evaluate("n=>Array.from(n.previousSibling.textContent).length")==original.rindex(phrase)
    await dialog.locator("[data-message]").click()
    full=page.locator(f'.message[data-message-id="{row["message_id"]}"] .ss-library-quote')
    await expect(full).to_have_text(phrase)
    await expect(full).to_have_attribute("data-source-start",str(original.rindex(phrase)))
    rendered_before=await full.evaluate("n=>{const r=document.createRange();r.selectNodeContents(n.closest('.message-content'));r.setEndBefore(n);return r.toString().replace(/\\s/gu,'')}")
    assert rendered_before=="".join(original[:original.rindex(phrase)].split())
    await page.go_back()
    await expect(status).to_contain_text("第 2 行")
    await close_ref()

    set_body("🙂新增一段课程说明。\n"+original)
    await open_ref()
    await expect(status).to_contain_text("资料已修改，引文现位于第 3 行")
    if capture:
        await page.set_viewport_size({"width":1180,"height":820})
        await dialog.screenshot(path=capture/"qa-citation-anchor.png",animations="disabled")
        await page.set_viewport_size({"width":390,"height":844})
    await close_ref()
    # The old sentence also appears verbatim in a different paragraph. A lightly
    # edited sentence between the saved flanks stays a candidate, never a replacement.
    altered=original[:original.rindex(phrase)] + original[original.rindex(phrase):].replace("保障","维持",1)
    set_body(altered)
    await open_ref()
    await expect(status).to_contain_text("请对照")
    await expect(dialog.locator(".ss-quote")).to_contain_text(phrase)
    await expect(live).to_have_count(0)
    edited=dialog.get_by_role("button",name="第 2 行 · 相似文字")
    await edited.click()
    await expect(live).to_have_text("外键维持参照完整性。")
    await close_ref()

    ambiguous=("🙂新讲义记录。\n"+phrase+"\n本组讨论结束。\n")*9
    set_body(ambiguous)
    await open_ref()
    await expect(status).to_contain_text("9 处")
    await expect(dialog.locator("[data-candidate]")).to_have_count(6)
    await dialog.get_by_role("button",name="下一页",exact=True).click()
    await expect(dialog.locator("[data-candidate]")).to_have_count(3)
    await dialog.locator("[data-candidate]").last.click()
    await expect(status).to_contain_text("第 26 行")
    await dialog.locator("[data-message]").click()
    await expect(full).to_have_text(phrase)
    await expect(full).to_have_attribute("data-source-start",str(ambiguous.rindex(phrase)))
    await page.reload()
    await expect(page.locator("#detail .message.assistant")).to_be_visible()
    await page.go_back()
    await expect(status).to_contain_text("第 26 行 · 相同文字")
    await expect(dialog.locator('[data-candidate][aria-pressed="true"]')).to_have_count(1)
    snapshot=await page.evaluate("JSON.stringify(history.state.viewContext)")
    assert phrase not in snapshot and "课前提问" not in snapshot
    await close_ref()
    set_body("此处已全部改为另一份课堂笔记。\r\n第一题用 SELECT。\n第二题用 select。")
    await open_ref()
    await expect(status).to_contain_text("资料中找不到这段引文")
    await expect(dialog.locator(".ss-quote")).to_contain_text("以下是课后核对")
    await expect(live).to_have_count(0)
    manual=dialog.locator("[data-manual]")
    await manual.locator("summary").click()
    text=manual.locator("input")
    await expect(text).to_be_focused()
    await text.fill("select");await text.press("Enter")
    await expect(manual.locator("[role=status]")).to_contain_text("第 1 / 2 处 · 第 2 行")
    await expect(manual.locator("mark")).to_have_text("SELECT")
    await manual.locator("[data-next]").click()
    await expect(manual.locator("[role=status]")).to_contain_text("第 2 / 2 处 · 第 3 行")
    await expect(manual.locator("mark")).to_have_text("select")
    await expect(dialog.locator(".ss-quote")).to_contain_text(phrase)
    await expect(dialog.locator("[data-message]")).to_be_hidden()
    await text.fill("不存在的术语");await text.press("Enter")
    await expect(manual.locator("[role=status]")).to_contain_text("没有找到匹配的文字")
    await expect(manual.locator("mark")).to_have_count(0)


async def check_rich_messages(browser,base):
    page=await browser.new_page(viewport={"width":1200,"height":840})
    try:
        phrase="外键维护参照完整性。"
        math_line="**函数依赖**可以写作 $X \\to Y$。"
        sql_line="SELECT id FROM student;"
        body=("# 约束复习\n\n"+math_line+"\n\n> "+phrase+"\n\n以下是课后再述。\n\n"
              +phrase+"\n\n```sql\n"+sql_line+"\n```")
        with app.connect() as db:
            mid,cid=db.execute("SELECT message_id,conversation_id FROM message WHERE speaker='assistant' LIMIT 1").fetchone()
            db.execute("UPDATE message SET content=? WHERE message_id=?",(body,mid))
        async def locate(question,quote):
            await page.goto(base+"/#ask")
            await page.wait_for_function("window.studyReady")
            response=await page.request.post(base+"/api/study/ask",data={
                "question":question,"sources":[{"kind":"conversation","id":cid}]})
            assert response.ok
            answer=await response.json()
            index=next(i for i,c in enumerate(answer["citations"]) if c["message_id"]==mid and c["quote"]==quote)
            await page.evaluate("([c,p])=>window.studyShare.openCitation(c,p)",[
                answer["citations"][index],{"index":index,"turnId":answer["turn_id"],"turnKey":answer["turn_key"]}])
            await page.locator("#qa-original [data-message]").click()
            await expect(page.locator("#detail .ss-library-quote")).to_be_visible()
            return page.locator(f'#detail .message[data-message-id="{mid}"]')
        message=await locate("外键维护参照完整性",phrase)
        mark=message.locator(".message-content .ss-library-quote")
        await expect(mark).to_have_text(phrase)
        assert await mark.evaluate("n=>!n.closest('blockquote') && n.parentElement.previousElementSibling.textContent.includes('课后再述')")
        await expect(message.locator("blockquote")).to_have_text(phrase)
        await expect(message.locator("blockquote .ss-library-quote")).to_have_count(0)
        await expect(message.locator(".katex")).to_have_count(1)
        message=await locate("SELECT id",sql_line)
        await expect(message.locator("pre code .ss-library-quote")).to_have_text(sql_line)
        await expect(message.locator(".copy-code")).to_be_visible()
        message=await locate("函数依赖",math_line)
        await expect(message.locator(".ss-source-context .ss-library-quote")).to_have_text(math_line)
        await expect(message.locator(".message-content .katex")).to_have_count(1)
        await expect(message.locator(".message-content strong")).to_have_text("函数依赖")
    finally:
        await page.close()


async def check_backup_switch(browser,base):
    page=await browser.new_page(viewport={"width":390,"height":844})
    try:
        current=await page.request.get(base+"/api/backup")
        earlier=await current.body()
        async def add(body):
            response=await page.request.post(base+"/api/study/materials",data={"title":"数据库复习讲义","content":body})
            assert response.ok
            return await response.json()
        async def restore(content):
            plan=await page.request.post(base+"/api/backup/preview",multipart={
                "file":{"name":"个人库.sqlite3","mimeType":"application/octet-stream","buffer":content}})
            assert plan.ok
            restored=await page.request.post(base+"/api/backup/restore",data={"token":(await plan.json())["token"]})
            assert restored.ok
        a=await add("甲库讲义，外键维护参照完整性。")
        await page.goto(base+"/#ask")
        await page.locator("#qa-kind").select_option("material")
        await expect(page.locator("#qa-items input")).to_have_count(1)
        await page.locator("#qa-items input").check()
        await page.locator("#qa-question").fill("这份讲义如何解释完整性")
        async with page.expect_response(lambda r:r.url.endswith("/api/study/ask")) as response:
            await page.locator("#qa-submit").click()
        turn=await(await response.value).json()
        await expect(page.locator("#qa-response")).to_contain_text("甲库讲义")
        await restore(earlier)
        b=await add("乙库讲义，主键确保实体完整性。")
        second=await page.request.post(base+"/api/study/ask",data={"sources":[b],"question":"乙库的完整性如何理解"})
        other=await second.json()
        assert a["id"]==b["id"] and turn["turn_id"]==other["turn_id"] and turn["turn_key"]!=other["turn_key"]
        await page.locator("#qa-response .ss-answer [data-citation]").first.click()
        dialog=page.locator("#qa-original")
        await expect(dialog.locator("[data-status]")).to_contain_text("个人库已更换")
        await expect(dialog.locator(".ss-quote")).to_contain_text("甲库讲义")
        await expect(dialog).not_to_contain_text("乙库讲义")
        await expect(dialog.locator(".ss-full mark")).to_have_count(0)
        await dialog.locator("[data-close]").click()
        await page.locator("#qa-submit").click()
        await expect(page.locator("#qa-response")).to_contain_text("所选资料已更换")
        await open_view(page, 'library')
        await page.go_back()
        await expect(page.locator("#qa-response")).to_contain_text("从问答历史重新打开")
        await expect(page.locator("#qa-chosen .ss-chip")).to_have_count(0)
        await page.locator("#qa-branches summary").click()
        await page.locator(f'[data-root="{other["turn_id"]}"]').click()
        await page.locator(f'[data-turn="{other["turn_id"]}"]').click()
        await expect(page.locator("[data-qa-saved]")).to_contain_text("乙库讲义")
        await page.locator("[data-qa-saved] [data-cited]").first.click()
        await expect(dialog.locator(".ss-full mark")).to_contain_text("乙库讲义")
    finally:
        await page.close()


async def main(capture=None):
    if capture:
        capture.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studyvault-citation-") as folder:
        root=Path(folder)
        with patch.object(app,"DB_PATH",root/"personal.db"):
            app.restore_bundled(*write_bundle(root))
            with serve(app.DB_PATH) as base:
                async with async_playwright() as pw:
                    browser=await pw.chromium.launch(channel="msedge",headless=True)
                    try:
                        page=await browser.new_page(viewport={"width":390,"height":844})
                        errors=[];page.on("pageerror",lambda error:errors.append(str(error)))
                        await check(page,base,capture)
                        await check_rich_messages(browser,base)
                        await check_backup_switch(browser,base)
                        assert not errors,errors
                        print("PASS: repeated Chinese quote, emoji/CRLF offsets, exact library highlight, shifted text, edited candidates, paged ambiguity, reload/back, missing source text and stale browser after a backup switch.")
                    finally:
                        await browser.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--capture",type=Path,help="保存合成讲义的引用定位截图")
    asyncio.run(main(parser.parse_args().capture))
