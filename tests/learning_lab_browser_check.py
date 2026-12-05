"""Run the personal learning workflows through Edge with a disposable library."""
import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

from browser_check import app, serve
from support import dump_jsonl, write_bundle


async def exercise(base):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = await browser.new_page(viewport={"width":1440,"height":980})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(base)
            await page.wait_for_function("window.studyReady")
            await open_view(page, 'compare')
            choices = page.locator('#answer-options input')
            await page.locator('#question-groups .small-button').first.click()
            await page.locator('[data-pick-pair]').click()
            await expect(choices.nth(0)).to_be_checked()
            await expect(choices.nth(1)).to_be_checked()
            await page.locator('#compare-begin').click()
            await expect(page.locator('#compare-reading')).not_to_contain_text('SyntheticModel')
            await page.locator('#verdict-form [name=verdict]').select_option('both')
            await page.locator('[data-passages=B] summary').click()
            await page.locator('[data-passages=B] button').first.click()
            await expect(page.locator('#verdict-form [name=side]')).to_have_value('B')
            assert '外键指向候选键' in await page.locator('#verdict-form [name=quote]').input_value()
            await page.locator('#verdict-form button').click()
            await expect(page.locator('.lab-source')).to_have_count(2)
            await expect(page.locator('#compare-reading')).to_contain_text('SyntheticModel')
            await expect(page.locator('#compare-history')).to_contain_text('外键有什么用')
            await open_view(page, 'prep')
            spec = {"title":"浏览器验收计划","start_date":"2026-12-02","exam_date":"2026-12-10",
                    "daily_minutes":25,"chapters":["第3章 SQL","第6章 关系数据理论"]}
            await page.locator('#plan-file').set_input_files({"name":"plan.json","mimeType":"application/json",
                "buffer": json.dumps(spec,ensure_ascii=False).encode()})
            await expect(page.locator('#plan-create input[name=title]')).to_have_value(spec["title"])
            await page.locator('#plan-create button.button').click()
            await expect(page.locator('#exam-plans')).to_contain_text(spec["title"])
            await page.locator('#exam-plans input').first.check()
            await expect(page.locator('#exam-plans .pill')).to_contain_text('1 /')
            completed = await page.locator('#exam-plans input:checked').get_attribute('data-task')
            await page.locator('#exam-plans [data-edit-plan]').click()
            await page.locator('#plan-create [name=exam_date]').fill('2026-12-12')
            await page.locator('#plan-exceptions summary').click()
            await page.locator('#override-day').fill('2026-12-09')
            await page.locator('#override-add').click()
            await expect(page.locator('#override-list')).to_contain_text('2026-12-09 · 休息')
            await page.locator('#plan-file').set_input_files({"name":"invalid.json","mimeType":"application/json",
                "buffer": json.dumps({**spec,"availability":{"2026-12-09":-1}}).encode()})
            await expect(page.locator('#app-status')).to_contain_text('availability')
            await expect(page.locator('#plan-create [name=exam_date]')).to_have_value('2026-12-12')
            await page.locator('#plan-submit').click()
            await expect(page.locator('#exam-plans')).to_contain_text('考试日期 2026-12-12')
            await expect(page.locator(f'#exam-plans input[data-task="{completed}"]')).to_be_checked()
            await expect(page.locator('#exam-plans .lab-tasks')).not_to_contain_text('2026-12-09')
            async with page.expect_download() as calendar:
                await page.locator('#exam-plans a[download]').click()
            assert (await calendar.value).suggested_filename.endswith('.ics')
            await page.locator('#practice-tab').click()
            await page.locator('#source-form [name=source_title]').fill('验收用样卷')
            await page.locator('#source-form [name=question]').fill('如何检查关系分解的无损性？')
            await page.locator('#source-form button').click()
            await expect(page.locator('#practice-items details').first).to_contain_text('如何检查关系分解的无损性？')
            await page.locator('#practice-items summary').first.click()
            await expect(page.locator('#practice-items details').first).to_contain_text('验收用样卷')
            evidence=page.locator('#practice-items .practice-evidence [data-jump]').first
            await evidence.click()
            await expect(page.locator('.message.search-hit')).to_contain_text('课后复核外键')
            await page.locator('#detail .source-return').click()
            await expect(page.locator('#practice-items details[open] .practice-evidence').first).to_be_visible()
            await open_view(page, 'stats')
            await page.locator('#analytics-month').fill("2026-01")
            await expect(page.locator('#answer-bars')).to_contain_text("SyntheticModel")
            await page.locator('#analytics-model').select_option('named:SyntheticModel-0')
            await page.locator('#answer-bars [data-dimension=model]').first.click()
            await expect(page.locator('#chart-evidence h3')).to_contain_text('1 条回答')
            await page.locator('#chart-evidence [data-jump]').click()
            await expect(page.locator('#detail .message.search-hit')).to_have_count(1)
            await page.locator('#detail .source-return').click()
            await expect(page.locator('#chart-evidence h3')).to_contain_text('1 条回答')
            await expect(page.locator('#analytics-model')).to_have_value('named:SyntheticModel-0')
            await page.locator('#analytics-week').fill('2026-01-01')
            await expect(page.locator('#week-body')).to_contain_text('2025-12-29')
            async with page.expect_download() as info:
                await page.locator('#download-week').click()
            file_name = (await info.value).suggested_filename
            assert '2025-12-29' in file_name, (file_name,await page.locator('#analytics-week').input_value(),await page.locator('#week-body').inner_text())
            await open_view(page, 'data')
            await page.locator('#load-classroom').click()
            await expect(page.locator('#answer-query')).to_have_value('WHERE 与 HAVING 如何筛选数据')
            await expect(page.locator('#answer-options input')).to_have_count(2)
            await page.set_viewport_size({"width":390,"height":844})
            await open_view(page, 'prep')
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), "备考页面横向溢出"
            assert errors == [], errors
            print('匿名判断与揭晓、范围文件导入、计划完成、个人薄弱题、统计与周报下载、窄屏均通过')
        finally:
            await browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        manifest, notes = write_bundle(path)
        rows = [json.loads(line) for line in manifest.read_text("utf-8").splitlines()]
        for i, row in enumerate(rows):
            row["messages"][0]["content"] = "外键有什么用？"
            row["messages"][1].update(content=f"SyntheticModel-{i}：外键指向候选键。", model_name=f"SyntheticModel-{i}")
        dump_jsonl(manifest, rows)
        database = path / "personal.db"
        with patch.object(app, "DB_PATH", database):
            app.restore_bundled(manifest, notes)
            with app.connect() as db:
                mid, course = db.execute("SELECT message_id,course_id FROM message JOIN conversation USING(conversation_id) LIMIT 1").fetchone()
                point = db.execute("SELECT point_id FROM knowledge_point WHERE course_id=? ORDER BY point_name LIMIT 1",(course,)).fetchone()[0]
                note = db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,'QUESTION','课后复核外键')",(mid,)).lastrowid
                db.execute("INSERT INTO annotation_point(annotation_id,point_id) VALUES(?,?)",(note,point))
        with serve(database) as url:
            asyncio.run(exercise(url))
