"""Check keyboard collection, search explanations, and return to the exact chapter/note."""
import asyncio
import sys
import tempfile
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi import HTTPException
from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
from browser_check import serve
from support import write_bundle


def prepare(temporary):
    app.DB_PATH = temporary / "navigation.sqlite3"
    app.restore_bundled(*write_bundle(temporary / "fixtures",26))
    with app.connect() as db:
        db.executemany("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,?,?)",
                       [(f"专题 {i:02}",f"专题 {i:02}") for i in range(1,33)])
        db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content)
            SELECT message_id,1,'NOTE','导航样本 ' || message_id FROM message WHERE seq_no=1""")


async def check(page, url):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(url)
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'knowledge')
    search = page.get_by_label("筛选章节标题或匹配词")
    await search.fill("外键")
    await expect(page.locator('[data-chapter]')).to_have_count(1)
    await page.locator('[data-has-conversations]').check()
    await expect(page.locator('[data-chapter-detail] h2')).to_have_text("数据完整性")
    await page.locator('[data-chapter-detail] [data-page="1"]').click()
    await expect(page.locator('[data-chapter-detail] .pagination')).to_contain_text("2 / 3")
    picked = page.locator('[data-chapter-detail] [data-open-cid]').nth(7)
    cid,mid = await picked.get_attribute("data-open-cid"),await picked.get_attribute("data-open-mid")
    await picked.click()
    await expect(page.locator('.message.search-hit')).to_have_count(1)
    await page.go_back()
    picked = page.locator(f'[data-chapter-detail] [data-open-cid="{cid}"][data-open-mid="{mid}"]')
    await expect(picked).to_be_focused()
    await expect(search).to_have_value("外键")
    await expect(page.locator('[data-has-conversations]')).to_be_checked()
    await expect(page.locator('[data-chapter-detail] .pagination')).to_contain_text("2 / 3")
    await picked.press("Enter")
    opener=page.locator('.message.search-hit [data-topic-message]')
    async def slow_choices(route):
        await asyncio.sleep(.3)
        await route.continue_()
    await page.route("**/api/knowledge/folders?message_id=*",slow_choices)
    await opener.press("Enter")
    dialog=page.get_by_role("dialog")
    filter_field=dialog.get_by_label("查找专题夹")
    await expect(filter_field).to_be_focused()
    await filter_field.fill("专题 32")
    await filter_field.press("ArrowDown")
    last=dialog.get_by_role("checkbox",name="专题 32",exact=True)
    await expect(last).to_be_focused()
    await last.press("Space")
    await filter_field.fill("专题 01")
    await filter_field.press("ArrowDown")
    first=dialog.get_by_role("checkbox",name="专题 01",exact=True)
    await first.press("Space")
    await expect(dialog.get_by_role("status")).to_contain_text("已选 2 个")
    await first.press("Control+Enter")
    await expect(dialog).to_have_count(0)
    await expect(opener).to_be_focused()
    await opener.press("Enter")
    await expect(dialog.get_by_role("checkbox",name="专题 01",exact=True)).to_be_checked()
    await expect(dialog.get_by_role("checkbox",name="专题 32",exact=True)).to_be_checked()
    await filter_field.press("Escape")
    await expect(dialog).to_have_count(0)
    await page.locator('#search-mode').select_option("hybrid")
    await page.locator('#query').fill("孤儿记录")
    await page.locator('#query').press("Enter")
    await expect(page.locator('.conversation-item').first).to_contain_text("相关概念")
    status=page.locator('#knowledge-search-status')
    await expect(status).to_contain_text("建立本机消息索引")
    first_ids=await page.locator('.conversation-item').evaluate_all("(items) => items.map(i=>i.dataset.id)")
    await page.locator('#next-page').click()
    await expect(page.locator('.conversation-item')).to_have_count(6)
    second_ids=await page.locator('.conversation-item').evaluate_all("(items) => items.map(i=>i.dataset.id)")
    assert not set(first_ids) & set(second_ids)
    await page.locator('#previous-page').click()
    await expect(page.locator('.conversation-item')).to_have_count(20)
    assert await page.locator('.conversation-item').evaluate_all("(items) => items.map(i=>i.dataset.id)") == first_ids
    await status.get_by_role("button",name="管理语义索引").click()
    await expect(page.locator('[data-index-status]')).to_have_text('0 / 52 条消息已建立索引')
    await page.go_back()
    await expect(page.locator('#query')).to_have_value('孤儿记录')
    await expect(page.locator('.conversation-item').first).to_contain_text('相关概念')
    await page.locator('.conversation-item').first.click()
    evidence=page.locator('.knowledge-ranking')
    await evidence.locator("summary").click()
    await expect(evidence).to_contain_text("第 1 名")
    await expect(evidence).to_contain_text("孤儿记录 → 外键")
    await expect(evidence).to_contain_text("标题加权")
    await evidence.locator("[data-locate-result]").click()
    await expect(page.locator('.message.search-hit')).to_be_focused()

    await open_view(page, 'vocab')
    await page.locator('[data-vocab-kind="points"]').click()
    await page.locator('#vocab-course').select_option(label="数据库系统概论")
    await page.locator('#vocab-query').fill("SQL")
    point=page.locator('.vocab-row').filter(has=page.get_by_text('SQL 与查询', exact=True))
    await point.locator('.point-notes-open').click()
    await page.locator('#point-notes-next').click()
    await expect(page.locator('#point-notes-info')).to_contain_text("第 2 / 2 页")
    note=page.locator('.point-note-jump').nth(2)
    aid=await note.get_attribute("data-note")
    await note.click()
    await expect(page.locator('#library')).to_be_visible()
    await page.go_back()
    await expect(page.locator(f'.point-note-jump[data-note="{aid}"]')).to_be_focused()
    await expect(page.locator('#point-notes-info')).to_contain_text("第 2 / 2 页")
    await page.locator('#point-notes-back').click()
    await expect(page.locator('#vocab-query')).to_have_value("SQL")
    await expect(point.locator('.point-notes-open')).to_be_focused()
    assert not errors,errors


async def check_index_job(page,url):
    """Deliberately hold individual model calls so cross-window controls are deterministic."""
    starts=[Event(),Event()]
    releases=[Event(),Event()]
    calls=0
    def slow_vectors(texts):
        nonlocal calls
        this_call=calls
        calls+=1
        if this_call < 2:
            starts[this_call].set()
            if not releases[this_call].wait(15):
                raise RuntimeError("测试中的模型批次未释放")
        return [(1.,0.) for _ in texts]
    other=await page.context.new_page()
    try:
        with patch('knowledge_search.embed',side_effect=slow_vectors):
            await open_view(page, 'knowledge')
            await page.locator('[data-knowledge-tab="index"]').click()
            await page.locator('[data-build]').click()
            assert await asyncio.to_thread(starts[0].wait,3)
            await open_view(page, 'library')
            await other.goto(url+'#knowledge')
            await other.wait_for_function('window.studyReady === true')
            await other.locator('[data-knowledge-tab="index"]').click()
            await expect(other.locator('[data-job-status]')).to_contain_text('后台建立中')
            await other.locator('[data-stop]').click()
            await expect(other.locator('[data-job-status]')).to_contain_text('随后暂停')
            releases[0].set()
            await expect(other.locator('[data-job-status]')).to_contain_text('已暂停')
            await expect(other.locator('[data-index-status]')).to_have_text('8 / 52 条消息已建立索引')
            await other.reload()
            await other.wait_for_function('window.studyReady === true')
            await other.locator('[data-knowledge-tab="index"]').click()
            await expect(other.locator('[data-index-status]')).to_have_text('8 / 52 条消息已建立索引')
            await other.locator('[data-build]').click()
            assert await asyncio.to_thread(starts[1].wait,3)
            await open_view(other, 'vocab')
            releases[1].set()
            await open_view(page, 'knowledge')
            await page.locator('[data-knowledge-tab="index"]').click()
            await expect(page.locator('[data-index-status]')).to_have_text('52 / 52 条消息已建立索引')
        with patch('knowledge_search.embed',side_effect=HTTPException(503,'测试模型已断开')):
            await page.locator('[data-library]').click()
            await page.locator('#query').fill('父子表')
            await page.locator('#search-button').click()
            await expect(page.locator('#knowledge-search-status')).to_contain_text('本机向量模型暂未连接')
            await expect(page.locator('.conversation-item').first).to_contain_text('外键')
            await page.locator('#search-mode').select_option('keyword')
            await expect(page.locator('#knowledge-search-status')).to_have_count(0)
        with app.connect() as db:
            db.execute('DELETE FROM message_embedding WHERE message_id=(SELECT min(message_id) FROM message_embedding)')
        with patch('knowledge_search.embed',return_value=[(1.,0.)]):
            await page.locator('#search-mode').select_option('hybrid')
            await expect(page.locator('#knowledge-search-status')).to_contain_text('51 / 52 条消息参与向量匹配')
    finally:
        for release in releases:
            release.set()
        await other.close()


async def main():
    original=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-knowledge-navigation-") as directory:
            prepare(Path(directory))
            async with async_playwright() as driver:
                browser=await driver.chromium.launch(channel="msedge",headless=True)
                try:
                    context=await browser.new_context(viewport={"width":1280,"height":800})
                    page=await context.new_page()
                    with serve(app.DB_PATH) as url:
                        await check(page,url)
                        await check_index_job(page,url)
                finally:
                    await browser.close()
    finally:
        app.DB_PATH=original
    print("Knowledge navigation browser checks passed")


if __name__=="__main__":
    asyncio.run(main())
