"""Verify full vocabulary paging, on-demand merge choices, and saved tag/point intersections in Edge."""
import asyncio
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
from browser_check import serve
from support import write_bundle


def prepare(directory):
    app.DB_PATH=directory/'tags.sqlite3'
    app.restore_bundled(*write_bundle(directory/'fixtures',26))
    with app.connect() as db:
        db.executemany("INSERT INTO tag(owner_id,tag_name) VALUES(1,?)",[(f'重点概念 {i:04d}',) for i in range(1000)])
        tags=dict(db.execute("SELECT tag_name,tag_id FROM tag"))
        ids=[r[0] for r in db.execute("SELECT conversation_id FROM conversation ORDER BY conversation_id")]
        for i in range(40):
            db.execute('INSERT INTO conversation_tag VALUES(?,?)',(ids[i%26],tags[f'重点概念 {i:04d}']))
        source,target=tags['重点概念 0123'],tags['重点概念 0999']
        for cid,tid in ((ids[0],target),(ids[1],target),(ids[2],source)):
            db.execute('INSERT INTO conversation_tag VALUES(?,?)',(cid,tid))
        db.execute('DELETE FROM conversation_point WHERE conversation_id=?',(ids[1],))
        db.execute("INSERT INTO tag_alias(owner_id,tag_id,alias_name) VALUES(1,?,'课堂别名')",(target,))
        return source,target


async def check(page,url,source,target,capture):
    errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
    await page.goto(url)
    await page.wait_for_function('window.studyReady===true')
    start=time.perf_counter()
    await open_view(page, 'vocab')
    rows=page.locator('#vocab-list .vocab-row')
    await expect(rows).to_have_count(24)
    elapsed=round((time.perf_counter()-start)*1000)
    await expect(page.locator('#vocab-count')).to_have_text('1002 个')
    await expect(page.locator('.vocab-merge option')).to_have_count(0)
    await page.locator('#vocab-list-pages').get_by_role('button',name='下一页').click()
    await expect(page.locator('#vocab-list-pages')).to_contain_text('第 2 / 42 页')
    related=rows.filter(has=page.locator('.vocab-related')).nth(2)
    picked=await related.get_attribute('data-id')
    await related.locator('.vocab-related').press('Enter')
    await expect(page.locator('#tag-filter')).to_have_value(picked)
    await expect(page.locator('#page-info')).to_contain_text('共 1 条')
    await page.go_back()
    await expect(page.locator('#vocab-list-pages')).to_contain_text('第 2 / 42 页')
    await expect(page.locator(f'.vocab-row[data-id="{picked}"] .vocab-related')).to_be_focused()
    await page.locator('#vocab-query').fill('重点概念 0123')
    await expect(page.locator('#vocab-list')).to_have_attribute('data-query','重点概念 0123')
    source_row=page.locator(f'.vocab-row[data-id="{source}"]')
    await source_row.locator('.vocab-merge summary').click()
    merge=source_row.locator('.vocab-merge-form')
    await expect(merge.locator('select')).to_be_enabled()
    assert await merge.locator('option').count()<=21
    await source_row.get_by_label('搜索合并目标').fill('重点概念 0999')
    await merge.locator('select').select_option(str(target))
    await merge.get_by_role('button',name='合并',exact=True).click()
    await expect(source_row).to_have_count(0)
    with app.connect() as db:
        assert db.execute("SELECT count(*) FROM conversation_tag WHERE tag_id=?",(target,)).fetchone()[0]==3

    await open_view(page, 'library')
    await page.locator('#clear-library-filters').click()
    await page.locator('#choose-library-tag').click()
    chooser=page.get_by_role('dialog',name='选择会话标签')
    find=chooser.get_by_label('搜索名称或别名')
    await find.fill('课堂别名'); await find.press('ArrowDown')
    tag=chooser.locator('[data-choices] button').filter(has_text='重点概念 0999')
    await expect(tag).to_be_focused()
    await tag.press('Enter')
    await expect(page.locator('#page-info')).to_contain_text('共 3 条')
    await page.locator('#course-filter').select_option(label='数据库系统概论')
    await page.locator('#point-filter').select_option(label='SQL 与查询')
    await expect(page.locator('#page-info')).to_contain_text('共 2 条')
    await page.locator('#search-mode').select_option('hybrid')
    await page.locator('#query').fill('孤儿记录')
    await page.locator('#query').press('Enter')
    await expect(page.locator('#page-info')).to_contain_text('共 2 条')
    await page.locator('#saved-searches-open').click()
    saved=page.get_by_role('dialog',name='保存的搜索')
    await saved.get_by_role('button',name='保存当前条件').click()
    await expect(saved).to_contain_text('标签「重点概念 0999」')
    await saved.get_by_label('名称',exact=True).fill('外键标签交集')
    await saved.get_by_role('button',name='保存',exact=True).click()
    await saved.locator('[data-open]').click()
    await expect(saved).to_have_count(0)
    await expect(page.locator('#saved-searches-open')).to_contain_text('外键标签交集')
    await page.reload()
    await page.wait_for_function('window.studyReady===true')
    await expect(page.locator('#choose-library-tag')).to_have_text('重点概念 0999')
    await expect(page.locator('#point-filter option:checked')).to_have_text('SQL 与查询')
    await expect(page.locator('#saved-searches-open')).to_contain_text('外键标签交集')
    await expect(page.locator('#page-info')).to_contain_text('共 2 条')
    if capture:
        # The guide uses a classroom label while the scale test itself searches for item 0999.
        renamed=await page.request.patch(url+f'/api/tags/{target}',data={'tag_name':'外键 · 期末复习','allow_similar':True})
        assert renamed.ok
        await page.reload()
        await page.wait_for_function('window.studyReady===true')
        await expect(page.locator('#choose-library-tag')).to_have_text('外键 · 期末复习')
        await page.locator('#conversation-list .conversation-item').first.click()
        await expect(page.locator('#detail .message.search-hit')).to_have_count(1)
        await page.wait_for_function("getComputedStyle(document.querySelector('#toast')).opacity==='0'")
        await page.screenshot(path=str(capture/'library-tag-point-intersection.png'))
        await page.go_back()
        await expect(page.locator('#page-info')).to_contain_text('共 2 条')
    await page.set_viewport_size({'width':320,'height':760})
    if not await page.locator('#choose-library-tag').is_visible():
        await page.locator('#filter-toggle').click()
    await page.locator('#choose-library-tag').click()
    await expect(chooser).to_be_visible()
    assert await chooser.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth')
    await chooser.get_by_role('button',name='清除标签筛选').click()
    await expect(page.locator('#tag-filter')).to_have_value('')
    assert not errors,errors
    return {'terms':1002,'first_page_ms':elapsed,'visible_terms':24,'closed_merge_options':0,'open_merge_options_max':21}


async def main(capture=None):
    original=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix='studyvault-tag-scale-') as folder:
            source,target=prepare(Path(folder))
            if capture: capture.mkdir(parents=True,exist_ok=True)
            async with async_playwright() as driver:
                browser=await driver.chromium.launch(channel='msedge',headless=True)
                try:
                    page=await browser.new_page(viewport={'width':1280,'height':860})
                    with serve(app.DB_PATH) as url:
                        print(json.dumps(await check(page,url,source,target,capture),ensure_ascii=False))
                finally:
                    await browser.close()
    finally:
        app.DB_PATH=original


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',type=Path)
    asyncio.run(main(parser.parse_args().capture))
