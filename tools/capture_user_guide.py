"""Capture the personal workflows for the user guide from a disposable demo."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'tests'))
from browser_check import app,serve
from browser_navigation import open_view


async def capture(url,destination):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        page=await browser.new_page(viewport={'width':1400,'height':930},device_scale_factor=1,
                                    locale='zh-CN',color_scheme='light',reduced_motion='reduce')
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        destination.mkdir(parents=True,exist_ok=True)

        async def shot(name,selector=None):
            await expect(page.locator('.toast.show')).to_have_count(0,timeout=6000)
            await page.evaluate('document.fonts.ready')
            surface=page.locator(selector) if selector else page
            await surface.screenshot(path=destination/(name+'.png'),animations='disabled')
            print(name,flush=True)

        async def go(view):
            await open_view(page, view)
            await expect(page.locator('#'+view)).to_be_visible()

        try:
            await page.goto(url)
            await page.wait_for_function('window.studyReady')
            await expect(page.locator('.eb-group').first).to_be_visible()
            await shot('mistake-book')
            await page.locator('#eb-kind label:has-text("AI 答错")').click()
            await page.locator('.eb-item.kind-correction .eb-source').first.click()
            marked=page.locator('.message.search-hit')
            await expect(marked.locator('.annotation.type-correction').first).to_be_visible()
            await shot('reader-annotation','.message.search-hit')

            await go('review')
            await page.locator('.review-card .reveal-answer').first.click()
            await expect(page.locator('.review-card .review-actions').first).to_be_visible()
            await shot('scheduled-review')
            await page.locator('#rehearsal-tab').click()
            await page.locator('#round-form [name=course]').select_option(label='数据库系统概论')
            await page.locator('#round-form [name=scope]').select_option('lapsed')
            await page.locator('#round-limit').fill('5')
            await page.locator('#round-limit').press('Tab')
            await expect(page.locator('#round-form [type=submit]')).to_be_enabled()
            await shot('rehearsal-setup','#round-builder')
            await page.locator('#round-form [type=submit]').click()
            await page.locator('#round-current [data-flip]').click()
            await expect(page.locator('#round-current .round-answer')).to_be_visible()
            await shot('rehearsal-answer','#round-current')

            await go('prep')
            now=date.today()
            spec=dict(title='数据库系统概论 · 期末复习',start_date=now.isoformat(),
                      exam_date=(now+timedelta(days=12)).isoformat(),daily_minutes=35,
                      chapters=['第3章 SQL 查询','第6章 关系数据理论','第10章 数据库恢复'],
                      availability={(now+timedelta(days=2)).isoformat():0})
            await page.locator('#plan-file').set_input_files({'name':'数据库考试范围.json',
                'mimeType':'application/json','buffer':json.dumps(spec,ensure_ascii=False).encode()})
            await expect(page.locator('#plan-create input[name=title]')).to_have_value(spec['title'])
            await page.locator('#plan-submit').click()
            await expect(page.locator('#exam-plans')).to_contain_text(spec['title'])
            await page.locator('#exam-plans input').first.check()
            await expect(page.locator('#exam-plans .pill')).to_contain_text('1 /')
            await shot('exam-plan','#exam-plans')
            await page.locator('#practice-tab').click()
            await page.locator('#public-exercises summary').click()
            await page.locator('#public-exercises [data-exercise="0"]').click()
            await page.locator('#source-form button').click()
            practice=page.locator('#practice-items details').filter(has_text='2008 秋 Quiz II').first
            await expect(practice).to_be_visible()
            await practice.locator('summary').click()
            await shot('exam-priority','#practice-items details[open]')

            await go('overview')
            await expect(page.locator('#overview-exams')).to_contain_text('期末复习')
            await shot('overview')
            await go('compare')
            await page.locator('#compare-example').click()
            await expect(page.locator('#answer-options input')).to_have_count(2)
            for box in await page.locator('#answer-options input').all():
                await box.check()
            await page.locator('#compare-begin').click()
            await expect(page.locator('[data-answer=A]')).to_be_visible()
            # Select the side which states the order of WHERE and GROUP BY correctly.
            a=await page.locator('[data-answer=A]').inner_text()
            side='A' if 'HAVING SUM(salary)' in a else 'B'
            assert 'HAVING SUM(salary)' in await page.locator('[data-answer='+side+']').inner_text()
            await page.locator('#verdict-form [name=verdict]').select_option(side)
            await page.locator('[data-passages='+side+'] summary').click()
            await page.locator('[data-passages='+side+'] button').first.click()
            await shot('comparison-blind','#compare-reading')
            await page.locator('#verdict-form button').click()
            await expect(page.locator('.lab-source')).to_have_count(2)
            await shot('comparison-revealed','#compare-reading')

            await go('stats')
            await expect(page.locator('#answer-bars button').first).to_be_visible()
            await shot('answer-distribution','#learning-analytics article:first-child')
            await expect(page.locator('#week-body')).to_contain_text('复习')
            await shot('weekly-report','#learning-analytics article:nth-child(2)')
            await page.locator('#stats-db-tab').click()
            await page.locator('#lab-table').select_option('annotation_point')
            await expect(page.locator('#lab-table-info')).to_contain_text('annotation_id, point_id')
            await shot('schema-inspector','#lab-schema')
            await page.locator('#db-experiment-mode').select_option('index')
            await page.locator('#lab-index-form button').click()
            await expect(page.locator('#lab-index-result')).to_contain_text('两组有序结果摘要一致')
            await shot('database-index','#lab-index')
            await page.locator('#db-experiment-mode').select_option('transaction')
            await page.locator('#lab-transaction-form select').select_option('rollback')
            await page.locator('#lab-transaction-form button').click()
            for _ in range(3):
                await page.locator('#lab-transaction-result [data-next]').click()
            await expect(page.locator('#lab-transaction-result')).to_contain_text('第 4 / 5 步')
            await shot('database-transaction','#lab-transaction')
            await go('ask')
            await page.locator('#ask-sql-tab').click()
            await page.locator('#t2s-question').fill('哪门课我还没弄懂的疑问最多？')
            await page.locator('#t2s-form button').click()
            await expect(page.locator('#t2s-result table')).to_be_visible()
            await shot('data-query')
            assert not errors,errors
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    # Exercise the offline path independently of the host's cloud settings.
    with tempfile.TemporaryDirectory(prefix='studyvault-guide-') as temp,patch.dict(
            os.environ,{'DEEPSEEK_API_KEY':'','STUDYVAULT_LLM_API_KEY':''}):
        database=Path(temp)/'classroom.db'
        with patch.object(app,'DB_PATH',database):
            app.restore_bundled()
            app.seed_demo_activity()
        with serve(database) as url:
            asyncio.run(capture(url,args.output))
