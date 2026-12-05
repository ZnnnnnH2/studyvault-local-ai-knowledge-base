"""Exercise file layout preservation, two editors, stale deletion and saving a detached draft."""
import asyncio
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from browser_check import serve


async def check(browser, base):
    a=await browser.new_page(viewport={"width":1200,"height":920})
    b=await browser.new_page(viewport={"width":390,"height":844})
    failures=[]
    for page in (a,b):
        page.on("pageerror",lambda e:failures.append(str(e)))
        await page.goto(base+"/#ask")
    raw="    事务讨论。\r\n外键维护参照完整性。\r\n课后练习。\r\n"
    await a.locator(".ss-material summary").first.click()
    await a.locator("#qa-file").set_input_files({"name":"错编码.txt","mimeType":"text/plain","buffer":b"\xff\xfe\x80"})
    await expect(a.locator("[data-material-status]")).to_contain_text("UTF-8")
    await a.locator("#qa-file").set_input_files({"name":"事务复习.md","mimeType":"text/markdown","buffer":b"\xef\xbb\xbf"+raw.encode()})
    await expect(a.locator("#qa-material-content")).to_have_value(raw.replace("\r\n","\n"))
    keys=[]
    async def drop_once(route):
        keys.append(route.request.post_data_json.get("request_id"))
        if len(keys)==1:
            assert (await route.fetch()).ok
            await route.abort("failed")
        else:
            await route.continue_()
    await a.route("**/api/study/materials",drop_once)
    await a.locator("#qa-material-form button").click()
    await expect(a.locator("[data-material-status]")).to_contain_text("重新保存")
    await a.locator("#qa-material-form button").click()
    await expect(a.locator("#qa-chosen")).to_contain_text("事务复习.md")
    await a.unroute("**/api/study/materials",drop_once)
    assert keys[0] and keys==[keys[0],keys[0]]
    material=(await (await a.request.get(base+"/api/study/sources",params={"kind":"material"})).json())
    assert material["total"]==1
    mid=material["items"][0]["id"];detail=base+f"/api/study/source/material/{mid}"
    assert (await(await a.request.get(detail)).json())["content"]==raw
    await a.locator("#qa-question").fill("外键")
    await a.locator("#qa-submit").click()
    await expect(a.locator("#qa-response .ss-answer")).to_contain_text("参照完整性")
    await b.locator("#qa-kind").select_option("material")
    async def edit(page):
        await page.locator("#qa-items [data-source-index]").first.click()
        dialog=page.locator("#ss-material-dialog")
        await dialog.locator("[data-edit]").click()
        return dialog
    da,db=await edit(a),await edit(b)
    first="🙂前言。\n"+raw.replace("\r\n","\n")
    other=raw.replace("\r\n","\n")+"第二窗口的补注。\n"
    await da.locator("[data-body]").fill(first)
    await db.locator("[data-body]").fill(other)
    await da.locator("[data-save]").click()
    await expect(da.locator("[data-reader] .ss-full")).to_contain_text("前言")
    await db.locator("[data-save]").click()
    await expect(db.locator("[data-status]")).to_contain_text("草稿已保留")
    await expect(db.locator("[data-comparison] .ss-full")).to_contain_text("前言")
    await expect(db.locator("[data-body]")).to_have_value(other)
    await expect(db.locator("[data-save]")).to_be_disabled()
    await db.locator("[data-merge]").click()
    merged=first+"第二窗口的补注。\n"
    await db.locator("[data-body]").fill(merged)
    await db.locator("[data-save]").click()
    await expect(db.locator("[data-reader] .ss-full")).to_contain_text("第二窗口")
    assert (await(await a.request.get(detail)).json())["content"]==merged.replace("\n","\r\n")
    assert await b.evaluate("document.documentElement.scrollWidth<=innerWidth")
    a.once("dialog",lambda d:d.accept())
    await da.locator("[data-delete]").click()
    await expect(da.locator("[data-status]")).to_contain_text("查看最新版本后再决定是否删除")
    await da.locator("[data-close]").click()
    await a.locator("#qa-response .ss-answer [data-citation]").first.click()
    await expect(a.locator("#qa-original [data-status]")).to_contain_text("资料已修改，引文现位于")
    await a.locator("#qa-original [data-close]").click()
    da=await edit(a)
    await da.locator("[data-body]").fill("我还要保留的个人草稿。")
    b.once("dialog",lambda d:d.accept())
    await db.locator("[data-delete]").click()
    await expect(db).to_be_hidden()
    await da.locator("[data-save]").click()
    await expect(da.locator("[data-copy]")).to_be_visible()
    await expect(da.locator("[data-body]")).to_have_value("我还要保留的个人草稿。")
    await da.locator("[data-copy]").click()
    await expect(da.locator("[data-reader] .ss-full")).to_have_text("我还要保留的个人草稿。")
    assert not failures,failures


async def main():
    with tempfile.TemporaryDirectory(prefix="studyvault-edit-") as root,serve(Path(root)/"personal.db") as base:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel="msedge",headless=True)
            try:
                await check(browser,base)
                print("PASS: UTF-8 file, CRLF, whitespace, interrupted creation, optimistic conflict, preserved drafts, changed citation, stale delete and save as new.")
            finally:
                await browser.close()


if __name__=="__main__":
    asyncio.run(main())
