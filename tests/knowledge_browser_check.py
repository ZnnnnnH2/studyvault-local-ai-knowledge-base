"""Exercise student-facing knowledge tools against an isolated loopback server in Edge.

Pass --local-model to build and query an actual bge-m3 index using the installed Ollama.
"""
import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import app
from browser_check import serve
from support import write_bundle


async def check(page, url, local_model, capture=None):
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    async def screenshot(name):
        if capture:
            await page.wait_for_function("getComputedStyle(document.querySelector('#toast')).opacity === '0'")
            await page.evaluate("window.scrollTo(0,0)")
            await page.screenshot(path=str(capture/name))
    await page.goto(url)
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'knowledge')
    await expect(page.locator('[data-chapter]')).to_have_count(12)
    await page.locator('[data-chapter="5"]').click()
    await expect(page.locator('[data-chapter-detail]')).to_contain_text('数据完整性')
    await screenshot('knowledge-course-map.png')
    await page.locator('[data-chapter-detail] [data-open-cid]').first.click()
    await expect(page.locator('.message.search-hit')).to_have_count(1)
    await page.locator('.message.search-hit [data-topic-message]').click()
    dialog=page.get_by_role('dialog')
    for name in ('数据库期末','数据结构'):
        await dialog.locator('[data-create] input').fill(name)
        await dialog.get_by_role('button',name='新建并选中').click()
        await expect(dialog.get_by_label(name,exact=True)).to_be_checked()
    await dialog.get_by_role('button',name='保存选择').click()
    await expect(dialog).to_have_count(0)
    await open_view(page, 'knowledge')
    await page.locator('[data-knowledge-tab="folders"]').click()
    await expect(page.locator('[data-folder]')).to_have_count(2)
    for name in ('数据库期末','数据结构'):
        await page.locator('[data-folder]').filter(has_text=name).click()
        await expect(page.locator('[data-folder-detail] [data-open-mid]')).to_have_count(1)
        await expect(page.locator('[data-folder-detail]')).to_contain_text('外键')
    await screenshot('knowledge-topic-folders.png')
    await page.locator('[data-knowledge-tab="dependency"]').click()
    form=page.locator('[data-sample]')
    for course in ('数据库系统概论','操作系统'):
        await form.locator('select').select_option(label=course)
        await form.locator('input').fill('B+ 树样本')
        await form.get_by_role('button').click()
        await expect(form.locator('input')).to_have_value('B+ 树样本')
        await expect(page.locator('[data-knowledge-panel]')).to_contain_text('当前样本满足依赖' if course=='数据库系统概论' else '当前样本存在反例')
    await expect(page.locator('.knowledge-counterexample [data-point]')).to_have_count(2)
    await screenshot('knowledge-fd-conflict.png')
    await page.locator('[data-knowledge-tab="outline"]').click()
    await page.locator('#knowledge select[data-course]').select_option(label='操作系统')
    await page.locator('[data-import]').click()
    await dialog.locator('[name="chapters"]').fill('## 第一章 进程调度 | 进程、调度')
    await dialog.get_by_role('button',name='导入到当前课程').click()
    await expect(page.locator('[data-chapter="1"]')).to_contain_text('进程调度')
    await page.locator('[data-knowledge-tab="index"]').click()
    if local_model:
        await page.locator('[data-build]').click()
        await expect(page.locator('[data-index-status]')).to_have_text('4 / 4 条消息已建立索引',timeout=120000)
    await page.locator('[data-library]').click()
    await page.locator('#query').fill('孤儿记录')
    await page.locator('#search-button').click()
    await expect(page.locator('.conversation-item .match-snippet').first).to_contain_text('外键',timeout=60000)
    await page.locator('.conversation-item').first.click()
    await expect(page.locator('.message.search-hit')).to_have_count(1)
    await page.set_viewport_size({'width':390,'height':844})
    await open_view(page, 'knowledge')
    await page.locator('[data-knowledge-tab="outline"]').click()
    await expect(page.locator('[data-chapter-detail] h2')).to_contain_text('进程调度')
    assert await page.locator('#knowledge').evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    assert not errors, errors


async def main(local_model,capture=None):
    original=app.DB_PATH
    with tempfile.TemporaryDirectory(prefix='studyvault-knowledge-browser-') as temporary:
        root=Path(temporary)
        try:
            app.DB_PATH=root/'fixture.db'
            app.restore_bundled(*write_bundle(root/'fixtures'))
            if capture: capture.mkdir(parents=True,exist_ok=True)
            async with async_playwright() as playwright:
                browser=await playwright.chromium.launch(channel='msedge',headless=True)
                try:
                    page=await browser.new_page(viewport={'width':1360,'height':960})
                    with serve(app.DB_PATH) as url:
                        await check(page,url,local_model,capture)
                finally:
                    await browser.close()
        finally:
            app.DB_PATH=original
    print('Knowledge browser checks passed'+(' with local bge-m3 inference' if local_model else ''))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--local-model',action='store_true')
    parser.add_argument('--capture',type=Path)
    args=parser.parse_args()
    asyncio.run(main(args.local_model,args.capture))
