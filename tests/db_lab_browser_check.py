"""Exercise real query plans, foreign-key browsing, and two WAL connections in Edge."""
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import write_bundle


async def exercise(url):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        page=await browser.new_page(viewport={'width':320,'height':844})
        try:
            await page.goto(url)
            await page.wait_for_function('window.studyReady')
            await page.keyboard.press('Control+k')
            await page.locator('#finder-query').fill('查询计划')
            await page.keyboard.press('Enter')
            await expect(page.locator('#db-experiment-mode')).to_be_focused()
            await page.locator('#lab-table').select_option('annotation_point')
            await expect(page.locator('#lab-table-info')).to_contain_text('annotation_id, point_id')
            await page.locator('#lab-table-info [data-table=annotation]').click()
            await expect(page.locator('#lab-table')).to_have_value('annotation')
            await page.locator('#db-experiment-mode').select_option('index')
            await page.locator('#lab-index-form button').click()
            await expect(page.locator('#lab-index-result')).to_contain_text('两组有序结果摘要一致')
            await page.locator('#lab-index-result details summary').click()
            await expect(page.locator('#lab-index-result details')).to_contain_text('SHA-256')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            await page.locator('#db-experiment-mode').select_option('transaction')
            await page.locator('#lab-transaction-form select').select_option('rollback')
            await page.locator('#lab-transaction-form button').click()
            for _ in range(4):
                await page.locator('#lab-transaction-result [data-next]').click()
            await expect(page.locator('#lab-transaction-result')).to_contain_text('第 5 / 5 步')
            await expect(page.locator('#lab-transaction-result .db-plan-pair section').last).to_contain_text('复习日志 · 0 条')
            await page.locator('#stats-learning-tab').click()
            await expect(page.locator('#analytics-week')).to_be_visible()
            print('PASS: schema constraints, linked table, real index comparison, WAL rollback, narrow layout and return to statistics')
        finally:
            await browser.close()


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as temp:
        folder=Path(temp)
        with patch.object(app,'DB_PATH',folder/'lab.db'):
            app.restore_bundled(*write_bundle(folder))
        with serve(folder/'lab.db') as service:
            asyncio.run(exercise(service))
