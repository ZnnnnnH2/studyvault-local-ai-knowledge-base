"""Run a self-test in two Edge tabs, resume it and repeat its wrong answers."""
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import write_bundle


def prepare(folder):
    app.restore_bundled(*write_bundle(folder,4))
    with app.connect() as db:
        rows=db.execute("SELECT message_id FROM message WHERE speaker='assistant' ORDER BY message_id").fetchall()
        for n,row in enumerate(rows):
            db.execute("""INSERT INTO review_card(message_id,owner_id,question,answer,due_at,lapse_count)
                VALUES(?,1,?,?,'2099-01-01',?)""",(row[0],'关系模型自测 '+str(n),'参照完整性 '+str(n),n))


async def exercise(url):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        context=await browser.new_context(viewport={'width':390,'height':844})
        page=await context.new_page()
        try:
            await page.goto(url+'/#review')
            await page.wait_for_function('window.studyReady')
            await page.locator('#rehearsal-tab').click()
            await page.locator('#round-form [name=course]').select_option(label='数据库系统概论')
            await page.locator('#round-form [name=scope]').select_option('lapsed')
            await page.locator('#round-limit').fill('2')
            await page.locator('#round-limit').press('Tab')
            await expect(page.locator('#round-preview')).to_contain_text('本轮抽取 2 张')
            await page.locator('#round-form [type=submit]').click()
            card=page.locator('#round-current')
            await expect(card.locator('h2')).to_have_text('第 1 / 2 张')
            await card.locator('[data-flip]').click()
            await expect(card.locator('.round-answer')).to_contain_text('参照完整性 3')
            await page.reload()
            await page.wait_for_function('window.studyReady')
            await expect(card.locator('.round-answer')).to_be_visible()
            await card.locator('[data-source]').click()
            await expect(page.locator('#detail .search-hit')).to_have_count(1)
            await page.locator('#detail .source-return').click()
            await expect(card.locator('.round-answer')).to_be_visible()
            other=await context.new_page()
            await other.goto(url+'/#review')
            await other.wait_for_function('window.studyReady')
            await other.locator('#rehearsal-tab').click()
            await other.locator('#round-history [data-session]').first.click()
            await other.locator('#round-current [data-flip]').click()
            await card.locator('[data-mark=wrong]').click()
            await expect(card.locator('h2')).to_have_text('第 2 / 2 张')
            await other.locator('#round-current [data-mark=correct]').click()
            await expect(other.locator('#app-status')).to_contain_text('自测已更新')
            await expect(other.locator('#round-current h2')).to_have_text('第 2 / 2 张')
            await other.close()
            await card.locator('[data-flip]').click()
            await card.locator('[data-mark=correct]').click()
            await expect(card).to_contain_text('答对 1 张 · 答错 1 张')
            await card.locator('[data-repeat]').click()
            await expect(card.locator('h2')).to_have_text('第 1 / 1 张')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            await page.locator('#scheduled-tab').click()
            await expect(page.locator('#due-count')).to_have_text('0 张')
            assert (await (await page.request.get(url+'/api/reviews/history')).json())['total']==0
            print('PASS: filtered rehearsal, local answer reveal, reload, source return, two-tab grading, retry wrongs, formal queue intact')
        finally:
            await browser.close()


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as temp:
        folder=Path(temp)
        with patch.object(app,'DB_PATH',folder/'case.db'):
            prepare(folder)
        with serve(folder/'case.db') as service:
            asyncio.run(exercise(service))
