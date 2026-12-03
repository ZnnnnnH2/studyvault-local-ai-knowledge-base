"""Correct an accidental grade and verify concurrent windows cannot override it."""
import argparse
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app,serve
from support import write_bundle


async def check(url,capture):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        try:
            ctx=await browser.new_context(viewport={'width':1200,'height':820})
            page=await ctx.new_page()
            await page.goto(url+'/#review')
            await page.wait_for_function('window.studyReady')
            await page.locator('.reveal-answer').click()
            await page.locator('[data-grade=wrong]').click()
            await page.locator('#last-review-grade').click()
            box=page.get_by_role('dialog',name='核对复习评分')
            await expect(box).to_contain_text('已记录为答错')
            if capture:
                capture.mkdir(parents=True,exist_ok=True)
                await box.screenshot(path=capture/'review-grade-correction.png')
            other=await ctx.new_page()
            await other.goto(url+'/#review')
            await other.wait_for_function('window.studyReady')
            await other.locator('#review-history [data-grade-log]').click()
            stale=other.get_by_role('dialog',name='核对复习评分')
            await expect(stale.locator('[data-confirm]')).to_be_enabled()
            await box.locator('[data-confirm]').click()
            await expect(box).to_contain_text('更正已经保存')
            await stale.locator('[data-confirm]').click()
            await expect(stale).to_contain_text('评分已有新的更正')
            await box.locator('[data-close]').click()
            await expect(page.locator('#review-history tbody tr')).to_have_count(1)
            await expect(page.locator('#review-history')).to_contain_text('答对')
            await page.locator('#review-history [data-grade-log]').click()
            await expect(box).to_contain_text('答错 → 答对')
            await page.set_viewport_size({'width':320,'height':720})
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            await page.keyboard.press('Escape')
            await expect(page.locator('#review-history [data-grade-log]')).to_be_focused()
            print('PASS: immediate grade correction, change history, original attempt count, two-tab conflict, keyboard return')
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--capture',type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        directory=Path(temp)
        db=directory/'review.db'
        with patch.object(app,'DB_PATH',db):
            app.restore_bundled(*write_bundle(directory))
            with app.connect() as conn:
                conn.execute("""INSERT INTO review_card(owner_id,message_id,question,answer,due_at)
                    VALUES(1,1,'如何用外键维护参照完整性？','引用父表中已存在的候选键。','2000-01-01')""")
        with serve(db) as base:
            asyncio.run(check(base,args.capture))
