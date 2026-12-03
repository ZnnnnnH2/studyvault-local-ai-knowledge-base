"""Navigate from the dashboard into the middle of a long conversation and back."""
import asyncio
import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import dump_jsonl, write_bundle


def prepare(directory):
    manifest, notes = write_bundle(directory, 1)
    row = json.loads(manifest.read_text("utf-8"))
    row["messages"] = [{"speaker": "user" if i%2 else "assistant", "content": f"课程阅读第 {i} 条"}
                       for i in range(1,96)]
    row.update(message_count=95,user_message_count=48,assistant_message_count=47)
    dump_jsonl(manifest,[row])
    app.restore_bundled(manifest,notes)
    with app.connect() as db:
        target,cid,course = db.execute("SELECT message_id,conversation_id,course_id FROM message JOIN conversation USING(conversation_id) WHERE seq_no=72").fetchone()
        for kind, content in [('NOTE','普通摘记'),('QUESTION','第七十二条的原始疑问')]:
            db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,?,?)",(target,kind,content))
        today=date.today()
        plan=db.execute("""INSERT INTO exam_plan(owner_id,course_id,title,start_date,exam_date,daily_minutes)
            VALUES(1,?,'长会话关联考试',?,?,30)""",(course,today.isoformat(),(today+timedelta(days=7)).isoformat())).lastrowid
        task=db.execute("INSERT INTO exam_task(plan_id,study_date,chapter,activity,minutes) VALUES(?,?,'数据库设计','检查外键',20)",
                        (plan,today.isoformat())).lastrowid
    return cid,target,task


async def exercise(url,cid,mid,task):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel="msedge",headless=True)
        page=await browser.new_page(viewport={"width":390,"height":844})
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        try:
            await page.goto(url+'/#overview')
            await page.wait_for_function('window.studyReady')
            await expect(page.locator('[data-count=open_tasks] .value')).to_have_text('1')
            await page.locator('[data-plan-task]').click()
            await expect(page.locator(f'#exam-plans [data-task="{task}"]')).to_be_focused()
            await page.go_back()
            await page.locator('[data-count=open_tasks]').click()
            await expect(page.locator('#overview-todo-items')).not_to_contain_text('普通摘记')
            await page.locator('#overview-todo-items button').click()
            await expect(page.locator('.message.search-hit')).to_have_attribute('data-message-id',str(mid))
            await expect(page.locator('#detail .message')).to_have_count(30)
            heading=page.locator('.reader-pages').first
            await expect(heading).to_contain_text('第 61–90 条')
            await heading.locator('[data-next]').click()
            await expect(page.locator('#detail .message')).to_have_count(5)
            await heading.locator('[name=page]').fill('2')
            await heading.locator('[type=submit]').click()
            await expect(heading).to_contain_text('第 31–60 条')
            await page.reload()
            await page.wait_for_function('window.studyReady')
            await expect(heading).to_contain_text('第 31–60 条')
            await page.locator('#detail .source-return').click()
            await expect(page).to_have_url(url+'/#overview')
            await expect(page.locator('#overview-todo-items button')).to_be_visible()
            assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            assert errors==[], errors
            print("PASS: actionable dashboard, exact dated task, annotation jump, 95-message paging, reload and direct return")
        finally:
            await browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        directory=Path(temp)
        db_path=directory/'reading.db'
        with patch.object(app,'DB_PATH',db_path):
            identifiers=prepare(directory)
        with serve(db_path) as base:
            asyncio.run(exercise(base,*identifiers))
