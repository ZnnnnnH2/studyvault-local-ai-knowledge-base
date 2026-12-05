"""Exercise named live library queries in Edge. --capture DIR saves two synthetic screenshots."""
import argparse
import asyncio
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from playwright.async_api import async_playwright, expect

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import app
from browser_check import serve
from support import write_bundle


async def check(page,url,temp,capture):
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    await page.goto(url+'#library')
    await page.wait_for_function('window.studyReady === true')
    open_manager=page.locator('#saved-searches-open')
    dialog=page.get_by_role('dialog',name='保存的搜索')
    items=page.locator('#conversation-list .conversation-item')
    await open_manager.press('Enter')
    await expect(dialog.get_by_label('搜索名称')).to_be_focused()
    await expect(dialog).to_contain_text('还没有保存的搜索')
    await dialog.press('Escape')
    await expect(open_manager).to_be_focused()
    await page.locator('#search-mode').select_option('hybrid')
    await page.locator('#course-filter').select_option(label='数据库系统概论')
    await page.locator('#source-filter').select_option(label='Codex')
    await page.locator('#point-filter').select_option(label='SQL 与查询')
    await page.locator('#review-filter').select_option('none')
    await page.locator('#query').fill('孤儿记录')
    await page.locator('#search-button').click()
    await expect(page.locator('#page-info')).to_contain_text('23')
    await open_manager.click()
    await dialog.get_by_role('button',name='保存当前条件').click()
    name=dialog.get_by_label('名称',exact=True)
    await name.fill('数据库期末 · 外键')
    await expect(dialog).to_contain_text('没有复习卡')
    if capture:
        await page.screenshot(path=str(capture/'saved-search-criteria.png'))
    await name.press('Enter')
    find=dialog.get_by_label('搜索名称')
    await expect(dialog.locator('[data-open]')).to_have_count(1)
    await find.focus();await find.press('ArrowDown')
    await expect(dialog.locator('[data-open]')).to_be_focused()
    await dialog.locator('[data-open]').press('Enter')
    await expect(dialog).to_have_count(0)
    await expect(open_manager).to_contain_text('数据库期末 · 外键')
    await expect(items.first).to_be_focused()
    await page.locator('#next-page').click()
    await expect(items).to_have_count(3)
    picked=await items.nth(1).get_attribute('data-id')
    await items.nth(1).press('Enter')
    await expect(page.locator('#detail .message.search-hit')).to_have_count(1)
    await page.go_back()
    await expect(page.locator('#conversation-list [data-id="'+picked+'"]')).to_be_focused()
    await expect(open_manager).to_contain_text('数据库期末 · 外键')
    await expect(items).to_have_count(3)

    app.restore_bundled(*write_bundle(temp/'one-more',24))
    await page.locator('#query').fill('当前库中没有这个字符串')
    await page.locator('#query').press('Enter')
    await expect(items).to_have_count(0)
    await open_manager.click()
    await dialog.locator('[data-open]').click()
    await expect(page.locator('#page-info')).to_contain_text('24')
    await expect(page.locator('#query')).to_have_value('孤儿记录')
    await expect(page.locator('#point-filter option:checked')).to_have_text('SQL 与查询')
    await page.reload()
    await page.wait_for_function('window.studyReady===true')
    await expect(open_manager).to_contain_text('数据库期末 · 外键')
    await expect(page.locator('#page-info')).to_contain_text('24')

    await open_manager.click()
    row=dialog.locator('[data-open]').first
    key=await row.get_attribute('data-open')
    await dialog.get_by_role('button',name='管理 数据库期末 · 外键').click()
    await name.fill('保留草稿')
    other=await page.request.patch(url+'/api/knowledge/saved-searches/'+key,data={'name':'已在另一页面改名','version':1})
    assert other.ok
    await name.press('Enter')
    await expect(dialog.get_by_role('alert')).to_contain_text('另一处已更新')
    await expect(name).to_have_value('保留草稿')
    await dialog.get_by_role('button',name='返回列表',exact=True).click()
    await dialog.get_by_role('button',name='管理 已在另一页面改名').click()
    await name.fill('数据库期末 · 外键');await name.press('Enter')
    await expect(dialog.locator('[data-open]')).to_contain_text('数据库期末 · 外键')

    endpoint=url+'/api/knowledge/saved-searches'
    for title,filters in [('本周到期复习',{'review_status':'due'}),('仍有疑问的会话',{'annotation_status':'open'}),
                         ('收藏的 SQL 讲解',{'favorites_only':True,'q':'SQL'})]:
        result=await page.request.post(endpoint,data={'name':title,'criteria':filters})
        assert result.ok
    await dialog.get_by_label('排序').select_option('name')
    await expect(dialog.locator('[data-open]')).to_have_count(4)
    if capture:
        await page.wait_for_function("getComputedStyle(document.querySelector('#toast')).opacity === '0'")
        await page.evaluate('window.scrollTo(0,0)')
        await page.screenshot(path=str(capture/'saved-search-library.png'))
    await find.fill('没有这个名称')
    await expect(dialog).to_contain_text('没有匹配的名称')
    await dialog.get_by_role('button',name='清除名称筛选').press('Enter')
    await expect(dialog.locator('[data-open]')).to_have_count(4)
    for i in range(19):
        result=await page.request.post(endpoint,data={'name':f'样例 {i:02d}','criteria':{'q':'SQL'}})
        assert result.ok
    await find.fill('样例')
    await expect(dialog.locator('[data-open]')).to_have_count(10)
    first_names=await dialog.locator('[data-open] strong').all_text_contents()
    await dialog.get_by_role('button',name='下一页').click()
    await expect(dialog.locator('[data-open]')).to_have_count(9)
    await expect(dialog.locator('[data-open]').first).to_be_focused()
    second_names=await dialog.locator('[data-open] strong').all_text_contents()
    assert first_names+second_names==[f'样例 {i:02d}' for i in range(19)]

    await page.set_viewport_size({'width':320,'height':760})
    await find.fill('数据库期末')
    await expect(dialog.locator('[data-open]')).to_have_count(1)
    await dialog.locator('[data-edit]').click()
    await name.fill('Z'*80)
    await name.press('Enter')
    await find.fill('Z'*80)
    await find.press('ArrowDown')
    await expect(dialog.locator('[data-open]')).to_have_count(1)
    await expect(dialog.locator('[data-open]')).to_be_focused()
    await expect(dialog.locator('[data-open] strong')).to_have_text('Z'*80)
    assert await dialog.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth')
    await dialog.locator('[data-edit]').click()
    await dialog.locator('[data-delete]').click()
    await dialog.locator('[data-confirm]').get_by_role('button',name='删除',exact=True).press('Enter')
    await expect(dialog).to_contain_text('没有匹配的名称')
    await dialog.press('Escape')
    await expect(page.locator('#page-info')).to_contain_text('24')
    assert not errors,errors


async def shrinking_page(page,url,named,race=False):
    with app.connect() as db:
        db.execute("""INSERT OR IGNORE INTO conversation_state(owner_id,conversation_id,is_favorite)
                      SELECT owner_id,conversation_id,1 FROM conversation""")
        db.execute("UPDATE conversation_state SET is_favorite=1")
    await page.goto(url+'#library')
    await page.wait_for_function('window.studyReady===true')
    if named:
        row=await page.request.post(url+'/api/knowledge/saved-searches',data={'name':'动态收藏列表','criteria':{'favorites_only':True}})
        assert row.ok
        await page.locator('#saved-searches-open').click()
        dialog=page.get_by_role('dialog',name='保存的搜索')
        await dialog.get_by_label('搜索名称').fill('动态收藏列表')
        await dialog.locator('[data-open]').filter(has_text='动态收藏列表').click()
    else:
        await page.locator('#favorites-only').check()
    await expect(page.locator('#page-info')).to_contain_text('24')
    await page.locator('#next-page').click()
    items=page.locator('#conversation-list .conversation-item')
    await expect(items).to_have_count(4)
    picked=await items.nth(2).get_attribute('data-id')
    await items.nth(2).press('Enter')
    await expect(page.locator('#detail .message').first).to_be_visible()
    with app.connect() as db:
        # Named case keeps the original row; ordinary case removes it from the filter.
        keep="ASC" if named else "DESC"
        db.execute(f"""UPDATE conversation_state SET is_favorite=0 WHERE conversation_id NOT IN
                      (SELECT conversation_id FROM conversation ORDER BY conversation_id {keep} LIMIT 5)""")
    if race:
        held,release,delivered=asyncio.Event(),asyncio.Event(),asyncio.Event()
        async def hold_corrected_page(route):
            params=parse_qs(urlsplit(route.request.url).query)
            if not held.is_set() and params.get('offset')==['0'] and not params.get('q'):
                original=await route.fetch();held.set()
                try:
                    await asyncio.wait_for(release.wait(),8)
                    await route.fulfill(response=original)
                finally:
                    delivered.set()
            else:
                await route.continue_()
        await page.route('**/api/conversations?*',hold_corrected_page)
        try:
            await page.go_back()
            await asyncio.wait_for(held.wait(),5)
            await page.locator('#query').fill('这个检索比旧页面响应更晚发出')
            await page.locator('#query').press('Enter')
            await expect(page.locator('#page-info')).to_contain_text('共 0 条')
        finally:
            release.set()
        await asyncio.wait_for(delivered.wait(),5)
        await page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
        await expect(items).to_have_count(0)
        await expect(page.locator('#page-info')).to_contain_text('共 0 条')
        return
    await page.go_back()
    await expect(page.locator('#page-info')).to_contain_text('第 1 / 1 页 · 共 5 条')
    await expect(items).to_have_count(5)
    target=page.locator(f'#conversation-list [data-id="{picked}"]') if named else items.nth(2)
    await expect(target).to_be_focused()


async def main(capture):
    original=app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix='studyvault-saved-search-') as folder:
            temp=Path(folder)
            app.DB_PATH=temp/'knowledge.db'
            app.restore_bundled(*write_bundle(temp/'fixtures',23))
            if capture: capture.mkdir(parents=True,exist_ok=True)
            async with async_playwright() as driver:
                browser=await driver.chromium.launch(channel='msedge',headless=True)
                try:
                    page=await browser.new_page(viewport={'width':1280,'height':860})
                    with serve(app.DB_PATH) as url:
                        await check(page,url,temp,capture)
                        for named,race in ((False,False),(True,False),(False,True)):
                            fresh=await browser.new_page(viewport={'width':1280,'height':860})
                            await shrinking_page(fresh,url,named,race)
                            await fresh.close()
                finally:
                    await browser.close()
    finally:
        app.DB_PATH=original
    print('Saved-search browser checks passed')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',type=Path)
    asyncio.run(main(parser.parse_args().capture))
