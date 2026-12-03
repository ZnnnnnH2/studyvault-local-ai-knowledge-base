"""Verify selective local files downloaded by Edge from synthetic classroom material."""
import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright,expect

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
from browser_check import serve
from support import write_bundle


async def check(page,base,examples):
    first="外键允许订单表引用客户表中的主键，维护参照完整性。"
    second="外键可以允许空值，具体取决于列的空值约束。"
    for title,content in (("第 3 讲 · 参照完整性","相邻的备课草稿。\n"+first+"\n后续课堂安排。"),
                          ("课后练习 · 空值",second)):
        res=await page.request.post(base+"/api/study/materials",data={"title":title,"content":content})
        assert res.ok
    await page.goto(base+"/#ask")
    await page.locator("#qa-kind").select_option("material")
    await expect(page.locator("#qa-items input")).to_have_count(2)
    await page.locator("#qa-picker [data-choose-page]").click()
    question="外键如何维护参照完整性？"
    await page.locator("#qa-question").fill(question);await page.locator("#qa-submit").click()
    await page.locator("#qa-response [data-citation-export]").click()
    modal=page.locator("#qa-citation-export");save=modal.locator("[data-save]");review=modal.locator("[data-preview]")
    await expect(save).to_be_disabled()
    row=modal.locator("[data-items] label").filter(has_text=first)
    await row.locator("input").check()
    await review.click();await expect(modal.locator("pre")).to_contain_text(first)
    note=await modal.locator("pre").text_content()
    assert second not in note and question not in note and "相邻的备课草稿" not in note
    if examples:
        await modal.screenshot(path=examples/"qa-citation-export-preview.png",animations="disabled")
    async def download(expected,file):
        async with page.expect_download() as event:
            await save.click()
        result=await event.value
        data=(await result.path()).read_text(encoding="utf-8")
        assert result.suggested_filename.endswith(expected) and len(data)>50
        if examples: await result.save_as(examples/file)
        return data
    assert await download(".md","selected-citations.md")==note
    await modal.locator("[data-format]").select_option("jsonld")
    await modal.locator("[data-titles]").uncheck()
    await modal.locator("[data-context]").check();await modal.locator("[data-question]").check()
    raw=await download(".jsonld","selected-citations.jsonld");bundle=json.loads(raw)
    item=bundle["first"]["items"][0]
    assert bundle["total"]==1 and bundle["label"]==question and second not in raw and "第 3 讲" not in raw
    assert item["target"]["selector"][0]["exact"]==first and "相邻的备课草稿" in item["target"]["selector"][0]["prefix"]
    # A changed selection must invalidate the download already waiting for the personal service.
    await modal.locator("[data-format]").select_option("markdown")
    delayed=asyncio.Event();release=asyncio.Event();finished=asyncio.Event()
    async def hold(route):
        result=await route.fetch();delayed.set();await release.wait()
        await route.fulfill(response=result);finished.set()
    await page.route("**/api/study/turns/*/citation-export",hold)
    files=[];page.on("download",lambda value:files.append(value))
    try:
        await save.click();await asyncio.wait_for(delayed.wait(),5)
        await row.locator("input").uncheck()
        await modal.locator("[data-items] label").filter(has_text=second).locator("input").check()
    finally:
        release.set()
    await asyncio.wait_for(finished.wait(),5)
    await page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
    assert not files
    await page.unroute("**/api/study/turns/*/citation-export",hold)
    await review.click();await expect(modal.locator("pre")).to_contain_text(second)
    await expect(modal.locator("pre")).not_to_contain_text(first)
    await modal.locator("[data-close]").click()


async def main(examples=None):
    if examples: examples.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studyvault-export-") as d:
        root=Path(d)
        with patch.object(app,"DB_PATH",root/"personal.sqlite3"):
            app.restore_bundled(*write_bundle(root))
            with serve(app.DB_PATH) as base:
                async with async_playwright() as pw:
                    browser=await pw.chromium.launch(channel="msedge",headless=True)
                    try:
                        page=await browser.new_page(viewport={"width":1100,"height":860},accept_downloads=True)
                        await check(page,base,examples)
                    finally:
                        await browser.close()
    print("PASS: real Markdown and Web Annotation downloads, optional context, exact preview and cancellation after selection changes.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--examples",type=Path,help="可选保存合成示例文件与预览截图")
    asyncio.run(main(parser.parse_args().examples))
