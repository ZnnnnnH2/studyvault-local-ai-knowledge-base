"""Exercise knowledge screens with narrow viewports, long imported titles, and an empty library."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from browser_check import serve
from support import write_bundle


async def widths(page):
    return await page.locator('#knowledge').evaluate("""root => {
        const targets = [root, ...root.querySelectorAll('.knowledge-map, .knowledge-folders, .panel, .knowledge-form, select, .knowledge-heading')];
        return targets.map(el => ({part: el.id || el.className || el.tagName,
          width:el.clientWidth, content:el.scrollWidth, right:Math.round(el.getBoundingClientRect().right)}))
          .filter(row => row.width && (row.content > row.width+2 || row.right > innerWidth+2));
    }""")


async def layout(page, url):
    await page.goto(url+'#knowledge')
    await page.wait_for_function('window.studyReady === true')
    failures = {}
    for width in (320,390,760,1280):
        await page.set_viewport_size({'width':width, 'height':844})
        for tab, ready in [('outline','[data-chapter]'),('folders','[data-folder-detail] h2'),('dependency','[data-sample]')]:
            await page.locator(f'[data-knowledge-tab="{tab}"]').click()
            await expect(page.locator(ready).first).to_be_visible()
            if tab=='outline':
                await page.locator('[data-chapter="1"]').click()
                await expect(page.locator('[data-chapter-detail] h2')).to_have_text('Z'*100)
            problems=await widths(page)
            if problems:
                failures[f'{width}/{tab}'] = problems
    return failures


async def recover_and_edit(page, url):
    # Simulate a single interrupted read while the student switches chapters.
    async def fail_once(route):
        await route.fulfill(status=503,json={'detail':'临时读取中断'})
    await page.locator('[data-knowledge-tab="outline"]').click()
    await page.route('**/api/knowledge/outline/*/5/conversations?*',fail_once,times=1)
    await page.locator('[data-chapter="5"]').click()
    detail=page.locator('[data-chapter-detail]')
    await expect(detail.get_by_role('alert')).to_contain_text('临时读取中断')
    await detail.get_by_role('button',name='重试',exact=True).click()
    await expect(detail.locator('[data-open-cid]')).to_have_count(2)
    await page.locator('[data-chapter="1"]').click()
    await expect(detail.locator('.empty-state')).to_have_text('本章没有相关会话')
    await expect(detail.locator('[data-open-cid]')).to_have_count(0)
    await detail.get_by_role('button',name='调整匹配词').click()
    dialog=page.get_by_role('dialog')
    terms=dialog.get_by_label('每行一个匹配词')
    await expect(terms).to_have_value('W'*80)
    await terms.fill('外键')
    edited=await page.request.patch(url+'/api/knowledge/outline/1/1/terms',
                                     data={'previous':['W'*80],'title':'Z'*100,'keywords':['参照完整性']})
    assert edited.ok
    await dialog.get_by_role('button',name='保存匹配词').click()
    await expect(dialog.get_by_role('alert')).to_contain_text('这一章已更新')
    await expect(terms).to_have_value('外键')
    await dialog.get_by_role('button',name='载入最新匹配词').click()
    await expect(terms).to_have_value('参照完整性')
    await terms.fill('参照完整性\n外键')
    await dialog.get_by_role('button',name='保存匹配词').click()
    await expect(dialog).to_have_count(0)
    await expect(detail.locator('[data-open-cid]')).to_have_count(2)
    await expect(detail.get_by_role('button',name='调整匹配词')).to_be_focused()
    await expect(detail.locator('.knowledge-heading')).to_contain_text('目录来源 · 手工调整')

    await page.locator('#knowledge [data-course]').select_option(label='A'*80)
    await expect(page.locator('#knowledge')).to_contain_text('还没有章节目录')
    await open_view(page, 'data')
    with app.connect() as db:
        db.execute("DELETE FROM course WHERE course_code='EDGE'")
    await page.go_back()
    await expect(page.locator('#knowledge [data-course]')).to_have_value('1')
    await expect(page.locator('[data-chapter]')).to_have_count(12)

    # All deletions are confined to this check's temporary database.
    with app.connect() as db:
        db.execute("DELETE FROM conversation")
        db.execute("DELETE FROM topic_folder")
    await page.locator('[data-knowledge-tab="folders"]').click()
    await expect(page.locator('#knowledge')).to_contain_text('还没有专题夹')
    await page.get_by_role('button',name='新建专题夹').click()
    await expect(dialog.get_by_role('textbox')).to_be_focused()
    await dialog.press('Escape')
    await page.locator('[data-knowledge-tab="index"]').click()
    await expect(page.locator('[data-build]')).to_be_disabled()
    await page.locator('[data-go-import]').click()
    await expect(page.locator('#data')).to_be_visible()
    await page.go_back()
    await expect(page.locator('[data-index-status]')).to_have_text('0 / 0 条消息已建立索引')


async def main():
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix='studyvault-knowledge-edges-') as folder:
            temp = Path(folder)
            app.DB_PATH = temp/'knowledge.sqlite3'
            app.restore_bundled(*write_bundle(temp/'fixtures'))
            with app.connect() as db:
                db.execute("UPDATE syllabus_chapter SET title=?,keywords_json=?,source=? WHERE chapter_no=1",
                           ('Z'*100,json.dumps(['W'*80]),'S'*120))
                db.execute("INSERT INTO course(course_name,course_code) VALUES(?,'EDGE')",('A'*80,))
                db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,?,?)",('F'*80,'f'*80))
            async with async_playwright() as driver:
                browser=await driver.chromium.launch(channel='msedge',headless=True)
                try:
                    page=await browser.new_page()
                    with serve(app.DB_PATH) as url:
                        failures=await layout(page,url)
                        await recover_and_edit(page,url)
                finally:
                    await browser.close()
            assert not failures,json.dumps(failures,ensure_ascii=False)
    finally:
        app.DB_PATH=original
    print('Knowledge edge-case browser checks passed')


if __name__=='__main__':
    asyncio.run(main())
