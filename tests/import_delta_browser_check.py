"""Real Edge acceptance of message-level diffs, receipts and conflicting uploads."""
import asyncio
import argparse
import json
import re
import struct
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

from browser_check import serve
from import_scale_check import export
from test_chatgpt_archive import packet


async def check(browser,url,capture=None):
    page=await browser.new_page(viewport={"width":320,"height":780})
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    await page.goto(url)
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'data')
    modal=page.locator(".history-dialog")
    async def preview(files):
        await page.locator("#import-files").set_input_files([{"name":name,"mimeType":"application/zip" if name.endswith(".zip") else "application/json","buffer":data} for name,data in files])
        await page.locator("#import-form button").click()
        await expect(page.locator("[data-preview-changes]").first).to_be_visible()
    async def import_rows(expected):
        await page.locator("#start-import").click()
        await expect(page.locator("#transfer-counts")).to_contain_text(expected)
    async def fits():
        size=await modal.evaluate("el=>[el.scrollWidth,el.clientWidth,el.getBoundingClientRect().right,innerWidth]")
        assert size[0]-size[1]<=1 and size[2]<=size[3]+1,size
    async def screenshot(name,target):
        if capture is None:
            return
        capture.mkdir(parents=True,exist_ok=True)
        original=page.viewport_size
        await page.set_viewport_size({"width":1440,"height":960})
        await page.evaluate("document.fonts.ready")
        await target.evaluate("element=>element.scrollIntoView({block:'center',behavior:'instant'})")
        dest=capture/name
        await page.screenshot(path=str(dest),animations="disabled")
        with dest.open("rb") as stream:
            header=stream.read(24)
            assert header[:8]==b"\x89PNG\r\n\x1a\n" and struct.unpack(">II",header[16:24])==(1440,960)
        await page.set_viewport_size(original)
    baseline=json.loads(export(4,1,45))
    baseline[0]["title"]="外键约束与参照完整性"
    original=json.dumps(baseline).encode()
    await preview([("第01周-参照完整性.json",original)])
    opener=page.locator("[data-preview-changes]").first
    await opener.focus()
    await opener.press("Enter")
    await expect(modal.get_by_role("heading")).to_have_text("导入变化预览")
    await expect(modal.locator(".delta-items li")).to_have_count(18)
    await fits()
    await modal.locator("[data-changes-next]").press("Enter")
    await expect(modal).to_contain_text("19–36 / 45")
    await expect(modal.locator("[data-changes-next]")).to_be_focused()
    await modal.locator("[data-changes-next]").press("Enter")
    await expect(modal.locator("[data-changes-prev]")).to_be_focused()
    await page.keyboard.press("Escape")
    await expect(opener).to_be_focused()
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    backup=await (await page.request.get(url+"/api/backup")).body()
    chat=baseline[0]
    new_answer="订单的客户编号引用客户表时，删除客户记录需要遵守外键定义的删除规则。"
    chat["mapping"]["n42"]["children"].append("n45")
    chat["mapping"]["n45"]={"parent":"n42","children":[],"message":{"author":{"role":"assistant"},"metadata":{},
                         "content":{"content_type":"text","parts":[new_answer]}}}
    await preview([("第02周-外键续导.json",json.dumps(baseline).encode()),
                   ("第01周-参照完整性.json",original),("待修复的课堂记录.jsonl",b"{}")])
    await expect(page.locator("#import-preview")).to_contain_text("续导 1 · 重复 1")
    await expect(page.locator("#import-preview")).to_contain_text("异常 1")
    await screenshot("01-upload-preview.png",page.locator("#import-preview"))
    await opener.click()
    await expect(modal).to_be_visible()
    await expect(modal).to_contain_text("第02周-外键续导.json")
    await modal.locator('[data-change-filter="ADDED"]').press("Enter")
    await expect(modal.locator(".delta-items li")).to_have_count(1)
    await expect(modal).to_contain_text(new_answer)
    await expect(modal.locator('[data-change-filter="ADDED"]')).to_be_focused()
    await page.keyboard.press("Escape")
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    await expect(page.locator("#transfer-recent")).to_contain_text("已续导 · 新增 1 条消息")
    await page.locator("#transfer-recent [data-receipt]").first.click()
    await expect(modal.get_by_role("heading")).to_have_text("导入变化")
    await expect(modal.locator('[data-change-filter="MATCHED"]')).to_contain_text("45")
    await modal.locator('[data-change-filter="ADDED"]').click()
    await expect(modal.locator(".delta-items li")).to_have_count(1)
    await expect(modal).to_contain_text("备选分支")
    await screenshot("02-committed-changes.png",modal)
    await modal.locator("[data-change-message]").click()
    await expect(page.locator("#detail .message").last).to_contain_text(new_answer)
    await page.locator("[data-history-branches]").click()
    find=modal.get_by_role("searchbox")
    await find.fill("订单的客户编号")
    await find.press("Enter")
    await expect(modal.locator("[data-node]")).to_have_count(1)
    await modal.locator("[data-node] summary").click()
    await modal.locator("[data-tree-sources]").click()
    await expect(modal.get_by_role("heading")).to_have_text("消息 #46 的导入来源")
    await expect(modal).to_contain_text("备选分支")
    await modal.locator(".delta-tail summary").click()
    await screenshot("03-message-sources.png",modal)
    await modal.locator("[data-source-event]").click()
    await expect(modal.locator(".delta-located")).to_contain_text(new_answer)
    await expect(modal.locator(".delta-located")).to_be_focused()
    await modal.locator("[data-history-back]").click()
    await expect(modal.locator("[data-source-event]")).to_be_focused()
    await modal.locator("[data-history-back]").click()
    await expect(modal.locator("[data-tree-sources]")).to_be_focused()
    await expect(modal.get_by_role("searchbox")).to_have_value("订单的客户编号")
    await page.keyboard.press("Escape")
    await open_view(page, 'data')
    await page.locator("[data-history-detail]").first.click()
    await modal.locator("[data-item-changes]").click()
    await expect(modal.get_by_role("heading")).to_have_text("导入变化")
    await modal.locator("[data-history-back]").click()
    await expect(modal).to_contain_text("第02周-外键续导.json")
    await page.keyboard.press("Escape")

    def keyed(text):
        entries=[{"type":"session_meta","payload":{"id":"version-conflict"}},
                 {"type":"response_item","payload":{"id":"message1","role":"user","content":"索引"*300+text}}]
        return "\n".join(json.dumps(r) for r in entries).encode()
    await preview([("first.jsonl",keyed("甲")),("other.jsonl",keyed("乙"))])
    await import_rows("已导入 1 · 跳过 0 · 失败 1")
    await page.locator("#transfer-recent [data-outcome-conflict]").click()
    await expect(modal).to_contain_text("第 601 个字符")
    await expect(modal.locator(".delta-compare section").first).to_contain_text("甲")
    await expect(modal.locator(".delta-compare section").last).to_contain_text("乙")
    for width in (320,390,768):
        await page.set_viewport_size({"width":width,"height":780})
        await fits()
    await modal.locator("[data-change-message]").click()
    await expect(page.locator("#detail")).to_contain_text("甲")
    await expect(page.locator("#detail .message")).to_have_count(1)
    await open_view(page, 'data')
    await page.locator("#restore-file").set_input_files({"name":"第01周-复习库.sqlite3","mimeType":"application/vnd.sqlite3","buffer":backup})
    await page.locator("#restore-form button").click()
    await expect(page.locator("#restore-preview h3")).to_have_text("备份预览",timeout=15000)
    await expect(page.locator("#confirm-restore")).to_be_disabled()
    await expect(page.locator('[data-backup-record="message"] td')).to_have_text(["47","45","-2"])
    await screenshot("04-restore-preview.png",page.locator("#restore-preview"))
    # A simultaneous editor changes a real study record after the displayed counts.
    note=await page.request.post(url+"/api/annotations",data={"message_id":1,"annotation_type":"NOTE","content":"另一页刚复核的外键定义"})
    assert note.ok
    await page.locator("#confirm-restore-check").check()
    await page.locator("#confirm-restore").click()
    await expect(page.locator("#restore-preview [role=alert]")).to_contain_text(re.compile(r"[（、]批注[、）]"),timeout=15000)
    await expect(page.locator("#confirm-restore-check")).not_to_be_checked()
    await expect(page.locator("#confirm-restore")).to_be_disabled()
    await expect(page.locator('[data-backup-record="annotation"] td')).to_have_text(["1","0","-1"])
    await screenshot("07-restore-recheck.png",page.locator("#restore-preview"))
    await page.locator("#confirm-restore-check").check()
    await page.locator("#confirm-restore").click()
    await expect(page.locator("#restore-result h3")).to_have_text("恢复完成",timeout=15000)
    await page.reload()
    await page.wait_for_function("window.studyReady === true")
    await open_view(page, 'data')
    await page.locator("#preview-last-safety").press("Enter")
    await expect(page.locator('[data-backup-record="message"] td')).to_have_text(["45","47","+2"])
    await expect(page.locator("#confirm-restore")).to_be_disabled()
    def partial_keys(keys):
        turns=[("user","什么是实体完整性？"),("assistant","主键必须唯一。"),("user","什么是参照完整性？"),("assistant","外键按约束引用父记录。")]
        records=[{"type":"session_meta","payload":{"id":"identity-browser"}}]
        for (role,body),key in zip(turns,keys):
            value={"role":role,"content":body}
            if key:
                value["id"]=key
            records.append({"type":"response_item","payload":value})
        return "\n".join(json.dumps(rec) for rec in records).encode()
    await preview([("课堂早版.jsonl",partial_keys(["q1",None,None]))])
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    await preview([("补录原始标识.jsonl",partial_keys(["q1","a1","q2","a2"]))])
    await expect(page.locator("#import-preview")).to_contain_text("补录 2 个消息 ID")
    await opener.click()
    await modal.locator('[data-change-filter="IDENTITY"]').press("Enter")
    await expect(modal.locator(".delta-items li")).to_have_count(2)
    await expect(modal).to_contain_text("主键必须唯一")
    await page.keyboard.press("Escape")
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    await expect(page.locator("#transfer-recent")).to_contain_text("已续导 · 新增 1 条消息 · 补录 2 个消息 ID")
    await page.locator("#transfer-recent [data-receipt]").first.click()
    await modal.locator('[data-change-filter="IDENTITY"]').click()
    await expect(modal.locator(".delta-items li")).to_have_count(2)
    await modal.locator("[data-change-message]").first.click()
    await expect(page.locator("#detail")).to_contain_text("主键必须唯一")
    await open_view(page, 'data')
    minimal=json.loads(export(7,1,2))[0]
    minimal["conversation_id"]="explicit-model-browser"
    minimal["id"]="explicit-model-browser"
    await preview([("原始模型缺失.json",json.dumps([minimal]).encode())])
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    answer=next(v["message"] for v in minimal["mapping"].values() if v.get("message") and v["message"]["author"]["role"]=="assistant")
    answer["metadata"]["model_slug"]="课堂模型 <A>"
    await preview([("来源模型已补充.json",json.dumps([minimal]).encode())])
    await expect(page.locator("#import-preview")).to_contain_text("补录 1 条回答的来源模型")
    await opener.click()
    await modal.locator('[data-change-filter="MODEL"]').press("Enter")
    await expect(modal.locator(".delta-items li")).to_have_count(1)
    await expect(modal).to_contain_text("课堂模型 <A>")
    await page.keyboard.press("Escape")
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    await expect(page.locator("#transfer-recent")).to_contain_text("新增 0 条消息 · 补录 1 条回答的来源模型")
    answer["metadata"]["model_slug"]="课堂模型 B"
    await preview([("来源不一致.json",json.dumps([minimal]).encode())])
    await opener.click()
    await expect(modal.locator(".delta-compare section").first).to_contain_text("课堂模型 <A>")
    await expect(modal.locator(".delta-compare section").last).to_contain_text("课堂模型 B")
    await page.keyboard.press("Escape")
    missing=json.loads(export(8,1,3))[0]
    del missing["current_node"]
    await preview([("早期无当前节点.json",json.dumps([missing]).encode())])
    await expect(page.locator("#import-preview")).to_contain_text("导出文件没有标明当前分支")
    await import_rows("已导入 1 · 跳过 0 · 失败 0")
    await page.locator("#transfer-recent [data-receipt]").first.click()
    await modal.locator("[data-change-message]").first.click()
    await page.locator("[data-history-branches]").click()
    await expect(modal).to_contain_text("默认显示最新的分支，末条消息 #3")
    await page.keyboard.press("Escape")
    await open_view(page, 'data')
    await page.set_viewport_size({"width":320,"height":780})
    assert ".zip" in await page.locator("#import-files").get_attribute("accept")
    shard1,shard2=json.loads(export(49,1,5)),json.loads(export(50,1,6))
    shard1[0]["title"]="可重复读与幻读"
    shard2[0]["title"]="外键删除规则与检查约束"
    shard2[0]["is_archived"]=True
    archive_data=packet([("conversations-002.json",shard2),("conversations-001.json",shard1),
                         ("index.html",b"viewer"),("user.json",{}),("files/diagram.png",b"placeholder")])
    archive_name="第三周 ChatGPT 导出.zip"
    await preview([(archive_name,archive_data)])
    await expect(page.locator("#import-preview .archive-scope")).to_contain_text("会话文件 2 份 · 跳过其他文件 3 份")
    await expect(page.locator("#import-preview tbody tr").first).to_contain_text("conversations-001.json")
    await expect(page.locator("#import-preview tbody tr").last).to_contain_text("导出时在 ChatGPT 中已归档")
    await screenshot("08-chatgpt-zip.png",page.locator("#import-preview"))
    layout=await page.evaluate("""() => ({page:document.documentElement.scrollWidth,viewport:innerWidth,
        outside:[...document.querySelectorAll('#data *')].filter(el=>el.offsetWidth && el.getBoundingClientRect().right>innerWidth+1
        && !el.closest('.table-scroll')).map(el=>[el.tagName,el.id||el.className,Math.round(el.getBoundingClientRect().right)]).slice(0,20)})""")
    assert layout['page']<=layout['viewport']+1,layout
    assert await page.locator("#import-preview .table-scroll").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    await page.locator("[data-preview-changes]").last.press("Enter")
    await expect(modal).to_contain_text("conversations-002.json")
    await page.keyboard.press("Escape")
    await import_rows("已导入 2 · 跳过 0 · 失败 0")
    await page.locator("#transfer-files summary").press("Enter")
    await expect(page.locator("#transfer-files li")).to_have_count(1)
    await expect(page.locator("#transfer-files li")).to_contain_text("2/2 个会话")
    await page.locator("#transfer-recent [data-receipt]").last.click()
    await expect(modal).to_contain_text(archive_name+" › conversations-002.json")
    await expect(modal).to_contain_text("导出时在 ChatGPT 中已归档")
    await modal.locator("[data-change-message]").first.click()
    await expect(page.locator("#detail")).to_contain_text("scale-50-000")
    await open_view(page, 'data')
    await preview([(archive_name,archive_data)])
    await expect(page.locator("#import-preview")).to_contain_text("重复 2")
    await expect(page.locator("#start-import")).to_be_disabled()
    assert not errors,errors
    await page.close()
    return {"matched":45,"added":1,"conflict_character":601,"viewports":[320,390,768],"javascript_errors":errors}


async def main(url,capture):
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel="msedge",headless=True)
        try:
            print(json.dumps(await check(browser,url,capture)))
        finally:
            await browser.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",type=Path,help="Optional directory for 1440×960 upload, source and restore evidence captures")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="studyvault-delta-browser-") as tmp,serve(Path(tmp)/"demo.db") as url:
        asyncio.run(main(url,args.capture.resolve() if args.capture else None))
