"""Follow a calendar day to an original message and return to the same day."""
import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app,serve


async def exercise(url,capture):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        page=await browser.new_page(viewport={'width':1280,'height':900})
        try:
            await page.goto(url+'/#stats')
            await page.wait_for_function('window.studyReady')
            await page.locator('#stats-calendar-tab').click()
            await expect(page.locator('#calendar-grid table')).to_be_visible()
            await page.locator('#calendar-prev-month').click()
            await expect(page.locator('#calendar-events [data-event]').first).to_be_visible()
            if capture:
                capture.mkdir(parents=True,exist_ok=True)
                await page.screenshot(path=capture/'study-calendar.png',animations='disabled')
            await page.locator('#calendar-kind').select_option('review')
            day=page.locator('#calendar-grid [aria-selected=true] button')
            await expect(page.locator('#calendar-events')).not_to_contain_text('正在读取')
            available=page.locator('#calendar-grid [data-day]:not([data-level="0"])')
            # Choose an actual review day in the simulated semester.
            await available.first.click()
            date=await day.get_attribute('data-day')
            target=page.locator('#calendar-events [data-event]').first
            origin=await target.get_attribute('data-event')
            await target.click()
            await expect(page.locator('.message.search-hit')).to_be_visible()
            await page.locator('#detail .source-return').click()
            await expect(page.locator('#calendar-day-title')).to_contain_text(date)
            await expect(page.locator('#calendar-events [data-event="'+origin+'"]')).to_be_focused()
            await page.reload()
            await page.wait_for_function('window.studyReady')
            await expect(page.locator('#calendar-day-title')).to_contain_text(date)
            await expect(page.locator('#calendar-kind')).to_have_value('review')
            await page.set_viewport_size({'width':320,'height':760})
            await day.focus()
            await page.keyboard.press('End')
            await page.keyboard.press('Enter')
            await expect(day).to_be_focused()
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            await page.locator('#stats-db-tab').click()
            await expect(page.locator('#study-calendar-pane')).not_to_be_visible()
            await page.locator('#stats-learning-tab').click()
            await expect(page.locator('#learning-analytics')).to_be_visible()
            print('PASS: month grid, actual day activity, course/type control, exact source and return, refresh, keyboard, mobile')
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--capture',type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        db=Path(temp)/'study.db'
        with patch.object(app,'DB_PATH',db):
            app.restore_bundled()
            app.seed_demo_activity()
        with serve(db) as url:
            asyncio.run(exercise(url,args.capture))
