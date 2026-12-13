"""AI 勘误 and 闭卷验证 in Edge: submit an erratum, scan, see the lineage, fix and undo; answer one closed-book question."""
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import write_bundle
from test_study_share import group_service

CLAIM = "外键可以引用被参照表里的任意一列，不必是主键或唯一键"
RIGHT = "外键只能引用被参照表的主键或唯一键"


def prepare(folder):
    app.restore_bundled(*write_bundle(folder, 2))
    with app.connect() as db:
        answer = db.execute("SELECT message_id FROM message WHERE speaker='assistant' ORDER BY message_id").fetchone()[0]
        db.execute("UPDATE message SET content=? WHERE message_id=?", (f"简单说：{CLAIM}。", answer))
        note = db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(?,1,'IMPORTANT','口诀：随便挑一列') RETURNING annotation_id",
                          (answer,)).fetchone()[0]
        card = db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at) VALUES(?,1,'外键能引用哪些列','任意一列','2099-01-01') RETURNING review_card_id",
                          (answer,)).fetchone()[0]
        db.execute("INSERT INTO review_origin(review_card_id,annotation_id) VALUES(?,?)", (card, note))
        for day in ("2026-11-02", "2026-11-05"):
            db.execute("""INSERT INTO review_log(review_card_id,reviewed_at,grade,interval_before,interval_after,streak_before,streak_after,due_before,due_after)
                          VALUES(?,?,'correct',1,3,0,1,?,?)""", (card, day + " 09:00:00", day, day))
        folder_id = db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'期末必背','期末必背') RETURNING folder_id").fetchone()[0]
        db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(?,?)", (folder_id, answer))


async def exercise(url):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='msedge', headless=True)
        page = await (await browser.new_context(viewport={'width': 1280, 'height': 900})).new_page()
        page.on('dialog', lambda dialog: asyncio.ensure_future(dialog.accept()))
        try:
            await page.goto(url + '/')
            await page.wait_for_function('window.studyReady')
            (await page.request.post(url + '/api/study/groups', data={'name': '勘误组', 'alias': '助教'})).ok
            await page.evaluate("switchView('group')")
            panel = page.locator('#er-panel')
            await panel.get_by_role('button', name='提交勘误').click()
            await panel.locator('[name=course]').fill('数据库系统概论')
            await panel.locator('[name=point]').fill('SQL 与查询')
            await panel.locator('[name=wrong_claim]').fill(CLAIM)
            await panel.locator('[name=correct_claim]').fill(RIGHT)
            await panel.locator('#er-form button.button').click()
            item = panel.locator('.er-item').first
            await expect(item.locator('.er-status')).to_have_text('已确认')
            await item.get_by_role('button', name='回扫你的会话').click()
            await expect(item.locator('.er-hit')).to_have_count(1)
            await expect(item.locator('.ln-chain')).to_contain_text('按这个答案答对过 2 次')
            await expect(item.locator('.ln-chain')).to_contain_text('期末必背')
            await item.get_by_role('button', name='修订选中的回答').click()
            await expect(item.locator('.ln-tag.ok')).to_contain_text('已修订')
            await expect(item.locator('.gc-meta')).to_contain_text('1 人已修订')
            card = await (await page.request.get(url + '/api/reviews/queue')).json()
            assert any(RIGHT in c['answer'] for c in card['items']), 'fixed card is due again with the correct claim'
            await expect(page.locator('#br-panel')).to_contain_text(CLAIM)
            await item.get_by_role('button', name='撤销修订').click()
            await expect(item.get_by_label('修订这一处')).to_be_checked()

            await page.evaluate("switchView('selfcheck')")
            view = page.locator('#selfcheck')
            await expect(view.locator('.sc-table tbody tr')).to_have_count(1)
            await expect(view.locator('.sc-chart > svg')).to_be_visible()
            await view.get_by_role('button', name='闭卷作答').click()
            await expect(view.locator('.sc-card .sc-ai')).to_have_count(0)
            await view.locator('#sc-answer').fill('外键引用父表的主键')
            await view.get_by_role('button', name='交卷并查看 AI 当时的回答').click()
            await expect(view.locator('.sc-ai').first).to_be_visible()
            await view.get_by_role('button', name='答对了').click()
            await expect(view.locator('.sc-table .sc-state')).to_have_text('验证中')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            print('PASS: erratum submit/confirm, scan lineage, transactional fix and undo, brief, closed-book attempt')
        finally:
            await browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        with patch.object(app, 'DB_PATH', folder / 'case.db'):
            prepare(folder)
        with group_service(folder / 'group.db'), serve(folder / 'case.db') as service:
            asyncio.run(exercise(service))
