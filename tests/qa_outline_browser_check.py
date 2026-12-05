"""Browse, search, drill down and open citations in a large synthetic answer tree in Edge."""
import asyncio
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright,expect

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import app
from browser_check import serve
from support import write_bundle


def seed():
    with TestClient(app.app) as client:
        cid=client.get("/api/conversations").json()["items"][0]["conversation_id"]
        root=client.post("/api/study/ask",json={"question":"如何维护参照完整性","sources":[{"kind":"conversation","id":cid}]}).json()
        rid=root["turn_id"]
        with app.connect() as db:
            sources,response=db.execute("SELECT sources_json,response_json FROM qa_turn WHERE turn_id=?",(rid,)).fetchone()
            branches={}
            for i in range(1,122):
                parent=rid if i<=100 else branches[1] if i<=120 else branches[101]
                title=f"题组复习 {i}" if i<=100 else f"专项复习 {i}"
                if i==121: title="唯一末级 · 外键到哪里核对"
                branches[i]=db.execute("""INSERT INTO qa_turn(owner_id,root_id,parent_id,request_key,request_hash,question,sources_json,response_json)
                                          VALUES(1,?,?,?,?,?,?,?)""",(rid,parent,f"qa-tree-{i}","f"*64,title,sources,response)).lastrowid
        return rid


async def check(page,base,rid):
    await page.goto(base+"/#ask")
    await page.wait_for_function("window.studyReady")
    await page.locator("#qa-branches summary").click()
    await page.locator(f'[data-root="{rid}"]').click()
    tree=page.locator("[data-qa-tree]")
    status=tree.locator("[role=status]");search=tree.locator("input[type=search]")
    await expect(status).to_contain_text("问答 122 轮")
    await expect(tree.locator("li [data-turn]")).to_have_count(20)
    await tree.locator("li [data-turn]").first.focus()
    await page.keyboard.press("End")
    await expect(tree.locator("li [data-turn]").last).to_be_focused()
    await tree.locator("[data-drill]").first.click()
    await expect(status).to_have_text("问答 122 轮 · 直接追问 20")
    await tree.locator("[data-drill]").first.click()
    await expect(status).to_have_text("问答 122 轮 · 直接追问 1")
    await expect(tree.locator("li [data-turn]")).to_have_text("唯一末级 · 外键到哪里核对")
    await tree.get_by_role("button",name="返回上一级",exact=True).click()
    await expect(status).to_have_text("问答 122 轮 · 直接追问 20")
    await search.fill("题组复习");await search.press("Enter")
    await expect(status).to_have_text("匹配的问题 100")
    await tree.locator("[data-next]").click()
    await expect(tree.locator("[data-page]")).to_have_text("21–40 / 100")
    await tree.locator("[data-drill]").first.click()
    await expect(status).to_have_text("问答 122 轮 · 直接追问 0")
    await tree.get_by_role("button",name="返回搜索结果",exact=True).click()
    await expect(search).to_have_value("题组复习")
    await expect(tree.locator("[data-page]")).to_have_text("21–40 / 100")

    held=asyncio.Event();release=asyncio.Event()
    async def slow(route):
        if parse_qs(urlsplit(route.request.url).query).get("q")==["专项复习"]:
            held.set();await release.wait()
        await route.continue_()
    await page.route("**/api/study/threads/*/browse?**",slow)
    try:
        await search.fill("专项复习");await search.press("Enter");await asyncio.wait_for(held.wait(),5)
        await search.fill("唯一末级");await search.press("Enter")
        await expect(status).to_have_text("匹配的问题 1")
    finally:
        release.set()
    leaf=tree.locator("li [data-turn]")
    await expect(leaf).to_have_count(1);await leaf.click()
    answer=page.locator("#qa-history-answer")
    await expect(answer.locator("h3")).to_be_focused()
    await expect(answer).to_contain_text("唯一末级")
    await answer.locator(".ss-answer [data-citation]").first.click()
    await expect(page.locator("#qa-original .ss-full mark")).to_contain_text("参照完整性")
    await page.locator("#qa-original [data-message]").click()
    await expect(page.locator("#detail .ss-library-quote")).to_contain_text("参照完整性")
    await page.reload();await page.wait_for_function("window.studyReady");await page.go_back()
    await expect(page.locator("#qa-original .ss-full mark")).to_contain_text("参照完整性")
    snapshot=await page.evaluate("JSON.stringify(history.state.viewContext)")
    assert "唯一末级" not in snapshot and "参照完整性" not in snapshot
    await page.locator("#qa-original [data-close]").click()
    await expect(answer.locator("h3")).to_contain_text("唯一末级")
    await answer.get_by_role("button",name="返回分支列表").click()
    await expect(tree.locator('[data-turn][aria-current=true]')).to_be_focused()
    assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")


async def main():
    with tempfile.TemporaryDirectory(prefix="studyvault-qa-outline-") as d:
        root=Path(d)
        with patch.object(app,"DB_PATH",root/"qa.sqlite3"):
            app.restore_bundled(*write_bundle(root))
            rid=seed()
            with serve(app.DB_PATH) as base:
                async with async_playwright() as pw:
                    browser=await pw.chromium.launch(channel="msedge",headless=True)
                    try:
                        page=await browser.new_page(viewport={"width":390,"height":844})
                        errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
                        await check(page,base,rid)
                        assert not errors,errors
                    finally:
                        await browser.close()
    print("PASS: bounded pages, keyboard, ancestor navigation, thread search, out-of-order results and historical citations at 390px.")


if __name__=="__main__":
    asyncio.run(main())
