"""Export a single selected message with optional attachments from a topic folder."""
import argparse
import asyncio
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from support import write_bundle


async def exercise(service,folder,capture):
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel='msedge',headless=True)
        page=await browser.new_page(viewport={'width':390,'height':844})
        try:
            await page.goto(service+'/#knowledge')
            await page.wait_for_function('window.studyReady')
            await page.locator('[data-knowledge-tab=folders]').click()
            trigger=page.locator('[data-export-topic]')
            await trigger.click()
            dialog=page.get_by_role('dialog',name='导出专题学习包')
            await expect(dialog).to_contain_text('1 条消息 · 0 条批注 · 0 张卡')
            await dialog.locator('[name=notes]').check()
            await dialog.locator('[name=cards]').check()
            await expect(dialog).to_contain_text('1 条消息 · 1 条批注 · 1 张卡')
            async with page.expect_download() as download:
                await dialog.locator('[data-download]').click()
            filename=folder/'export.zip'
            await (await download.value).save_as(filename)
            with zipfile.ZipFile(filename) as packet:
                assert set(packet.namelist())=={'index.md','messages/m-1.md','review.md'}
                assert '只附本条' in packet.read('messages/m-1.md').decode()
            # A second window edits a selected note after the current preview.
            await page.request.patch(service+'/api/annotations/1',data={'content':'已在另一页面修订'})
            await dialog.locator('[data-download]').click()
            await expect(dialog.locator('[role=status]')).to_contain_text('已有变化')
            await dialog.locator('[name=anki]').focus()
            await dialog.locator('[name=anki]').press('Space')
            await expect(dialog).to_contain_text('自测题单和 Anki 牌组收录同一组 1 张卡')
            await expect(dialog.locator('[name=anki]')).to_be_focused()
            await page.set_viewport_size({'width':320,'height':780})
            assert await dialog.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            if capture is not None:
                capture.mkdir(parents=True,exist_ok=True)
                await page.set_viewport_size({'width':1440,'height':960})
                await page.evaluate('document.fonts.ready')
                await page.screenshot(path=str(capture/'05-anki-packet.png'),animations='disabled')
                await page.set_viewport_size({'width':390,'height':844})
            async with page.expect_download() as second:
                await dialog.get_by_role('button',name='下载含 Anki 牌组的学习包').press('Enter')
            filename=folder/'anki-export.zip'
            await (await second.value).save_as(filename)
            with zipfile.ZipFile(filename) as packet:
                assert 'anki/StudyVault.apkg' in packet.namelist()
                assert '检查什么？' in packet.read('anki/cards.txt').decode()
            await dialog.locator('[data-close]').click()
            await expect(trigger).to_be_focused()
            print('PASS: scoped Markdown, optional Anki APKG/UTF-8 text, keyboard toggle/download, 320px, stale preview and restored focus')
        finally:
            await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',type=Path,help='Save the export dialog as a 1440×960 PNG')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        folder=Path(temp)
        with patch.object(app,'DB_PATH',folder/'packet.db'):
            app.restore_bundled(*write_bundle(folder,2))
            with app.connect() as db:
                db.execute("INSERT INTO topic_folder(owner_id,name,name_key) VALUES(1,'参照完整性','reference')")
                db.execute("INSERT INTO topic_folder_message(folder_id,message_id) VALUES(1,1)")
                db.execute("INSERT INTO annotation(message_id,author_id,annotation_type,content) VALUES(1,1,'NOTE','只附本条')")
                db.execute("INSERT INTO review_card(message_id,owner_id,question,answer,due_at) VALUES(1,1,'检查什么？','键关联。','2099-01-01')")
        with serve(folder/'packet.db') as service:
            asyncio.run(exercise(service,folder,args.capture))
