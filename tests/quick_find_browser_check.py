"""Exercise the global record finder in the desktop and narrow Edge layouts."""
import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import write_bundle


def prepare(directory):
    app.restore_bundled(*write_bundle(directory,15))
    with app.connect() as db:
        mid = db.execute("SELECT min(message_id) FROM message WHERE speaker='assistant'").fetchone()[0]
        db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at)
            VALUES(?,1,'外键可以引用哪些列？','父表中的主键或具有唯一性约束的候选键。','2026-01-01')""",(mid,))
        db.execute("INSERT INTO study_material(owner_id,title,content) VALUES(1,'完整性约束课堂笔记','外键用于维护两个关系之间的参照完整性。')")
    return mid


async def exercise(url, mid, capture=None):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='msedge',headless=True)
        page = await browser.new_page(viewport={'width':1280,'height':900})
        errors = []
        page.on('pageerror',lambda error:errors.append(str(error)))
        try:
            await page.goto(url+'/#review')
            await page.wait_for_function('window.studyReady')
            await page.locator('#nav-finder').click()
            await page.locator('#finder-records').click()
            query, rows = page.locator('#finder-query'),page.locator('#finder-results')
            await query.fill('外键')
            await expect(rows).to_contain_text('复习卡')
            await expect(rows).to_contain_text('学习材料')
            if capture:
                capture.mkdir(parents=True,exist_ok=True)
                await page.screenshot(path=capture/'quick-find.png',animations='disabled')
            await rows.get_by_role('option',name='查看全部消息正文 →').click()
            await expect(rows.get_by_role('option')).to_have_count(12)
            first = await rows.get_by_role('option').first.text_content()
            await page.locator('#finder-next').click()
            await expect(page.locator('#finder-count')).to_contain_text('第 13')
            assert await rows.get_by_role('option').first.text_content() != first
            await page.locator('#finder-kind').select_option('material')
            await expect(rows.get_by_role('option')).to_have_count(1)
            await query.press('Enter')
            await expect(page.locator('#finder-body mark')).to_have_text('外键')
            await page.keyboard.press('Escape')
            await expect(query).to_be_focused()
            await page.locator('#finder-kind').select_option('card')
            await expect(rows).to_contain_text('外键可以引用哪些列')
            await query.press('Enter')
            await page.locator('#finder-source').click()
            await expect(page.locator('#feature-finder')).not_to_be_visible()
            await expect(page.locator('.search-hit')).to_have_attribute('data-message-id',str(mid))
            await page.set_viewport_size({'width':320,'height':720})
            await page.keyboard.press('Control+k')
            await page.locator('#finder-records').click()
            await expect(rows).to_contain_text('最近阅读')
            await query.fill('完整性')
            await query.fill('不存在的课堂材料')
            await expect(page.locator('#finder-count')).to_contain_text('没有匹配记录')
            assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            await query.press('Escape')
            assert not errors,errors
            print('PASS: six-source finder, literal text, drilldown, paging, material preview, card-to-message, recent reading, mobile')
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--capture',type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        directory=Path(temp)
        with patch.object(app,'DB_PATH',directory/'case.db'):
            mid=prepare(directory)
        with serve(directory/'case.db') as service:
            asyncio.run(exercise(service,mid,args.capture))
