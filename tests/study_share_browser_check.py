"""Check source-scoped answers and a privacy-reviewed publication in a real browser."""
import asyncio
import argparse
import json
import multiprocessing
import os
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib import request

import uvicorn

from playwright.async_api import async_playwright, expect
from browser_navigation import open_view

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import group_server
from support import write_bundle


def run_child(kind, path, group_url, sock, stop):
    app.DB_PATH = path
    os.environ["STUDYVAULT_GROUP_DB"] = str(path)
    os.environ["STUDYVAULT_GROUP_URL"] = group_url
    service = group_server.app if kind == "group" else app.app
    server = uvicorn.Server(uvicorn.Config(service, log_level="error"))
    def watch():
        stop.wait()
        server.should_exit = True
    threading.Thread(target=watch, daemon=True).start()
    server.run(sockets=[sock])


@contextmanager
def service(kind, path, group_url=""):
    ctx = multiprocessing.get_context("spawn")
    stop = ctx.Event()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        child = ctx.Process(target=run_child, args=(kind, path, group_url, sock, stop))
        child.start()
        try:
            endpoint = "/health" if kind == "group" else "/api/study/groups"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and child.is_alive():
                try:
                    with request.urlopen(base + endpoint, timeout=.3) as response:
                        if response.status == 200:
                            break
                except OSError:
                    threading.Event().wait(.05)
            else:
                raise RuntimeError("本机验收服务未启动")
            yield base
        finally:
            stop.set()
            child.join(10)
            if child.is_alive():
                child.terminate()
                child.join()
            child.close()


async def check_picker(browser, base):
    page = await browser.new_page(viewport={"width": 390, "height": 844})
    for i in range(34):
        response = await page.request.post(base + "/api/study/materials", data={
            "title": f"专项复习材料 {i:02}", "content": "说明。" * 55 + f"外键测试例 {i:02} 涉及参照完整性。"})
        assert response.ok
    await page.goto(base + "/#ask")
    await page.locator("#qa-kind").select_option("material")
    query = page.locator("#qa-query")
    await query.fill("外键测试例")
    await query.press("Enter")
    await expect(page.locator("#qa-items mark")).to_have_count(8)
    await expect(page.locator("#qa-picker [data-page]")).to_contain_text("1–8 / 34")
    for i in range(4):
        if i == 0:
            for source in await page.locator("#qa-items input").all():
                await source.press("Space")
        else:
            await page.locator("#qa-picker [data-choose-page]").press("Enter")
        await page.locator("#qa-picker [data-next]").press("Enter")
        await expect(page.locator("#qa-picker [data-page]")).to_contain_text(f"{9+i*8}–")
    await expect(page.locator("#qa-chosen button")).to_have_count(32)
    await page.locator("#qa-items input").first.press("Space")
    await expect(page.locator("#qa-items input").first).not_to_be_checked()
    await page.locator("#qa-question").fill("总结这些材料")
    await page.locator("#qa-submit").press("Enter")
    await expect(page.locator(".ss-citation-index summary")).to_contain_text("5 / 32")
    await page.locator("#qa-chosen button").nth(5).press("Enter")
    await expect(page.locator("#qa-chosen button").nth(5)).to_be_focused()
    before = (await (await page.request.get(base+"/api/study/threads")).json())["total"]
    requests = []
    async def lose_first_answer(route):
        requests.append(route.request.post_data_json.get("request_id"))
        if len(requests) == 1:
            written = await route.fetch()
            assert written.ok
            await route.abort("failed")
        else:
            await route.continue_()
    await page.route("**/api/study/ask", lose_first_answer)
    await page.locator("#qa-question").fill("请概括这些资料")
    await page.locator("#qa-submit").click()
    await expect(page.locator("#qa-response")).to_contain_text("重新提交")
    await expect(page.locator("#qa-submit")).to_be_enabled()
    await page.locator("#qa-submit").click()
    await expect(page.locator(".ss-citation-index summary")).to_contain_text("5 / 31")
    after = (await (await page.request.get(base+"/api/study/threads")).json())["total"]
    assert after == before+1 and len(requests)==2 and requests[0] and requests[0]==requests[1], (before,after)
    await page.close()


async def check(browser, base, second_base, capture=None):
    page = await browser.new_page(viewport={"width": 1400, "height": 960})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(base)
    await open_view(page, 'ask')
    tab = page.get_by_role("tab", name="资料问答")
    await tab.focus()
    await tab.press("ArrowRight")
    await expect(page.locator("#t2s-question")).to_be_visible()
    await expect(page.locator("#grounded-qa")).to_be_hidden()
    await page.reload()
    await open_view(page, 'ask')
    await expect(page.get_by_role("tab", name="数据查询")).to_have_attribute("aria-selected", "true")
    await page.get_by_role("tab", name="数据查询").press("Home")
    await expect(tab).to_be_focused()
    await expect(page.locator("#t2s-question")).to_be_hidden()
    # Citation navigation survives reloading a separate message page. Browser history stores only IDs.
    await page.locator("#qa-items input").first.check()
    await page.locator("#qa-question").fill("外键如何维护参照完整性？")
    await page.locator("#qa-submit").click()
    if capture:
        await expect(page.locator("#qa-response .ss-answer")).to_contain_text("参照完整性")
        await page.locator(".ss-citation-index summary").click()
        await page.locator("#grounded-qa .ss-qa-grid").screenshot(path=capture/"qa-selected-sources.png",animations="disabled")
    await page.locator("#qa-response [data-citation]").first.click()
    await page.locator("#qa-original [data-message]").click()
    await page.wait_for_url("**/#library/**")
    await expect(page.locator("#detail .message.assistant .message-content").first).to_contain_text("参照完整性")
    await page.reload()
    await expect(page.locator("#detail .message.assistant .message-content").first).to_contain_text("参照完整性")
    await page.go_back()
    await expect(page.locator("#qa-original")).to_be_visible()
    await expect(page.locator("#qa-original mark")).to_contain_text("外键")
    snapshot=await page.evaluate("JSON.stringify(history.state.viewContext)")
    assert "外键" not in snapshot and "question" not in snapshot
    await page.locator("#qa-original [data-close]").click()
    await expect(page.locator("#qa-response")).to_contain_text("外键")
    await expect(page.locator("#qa-chosen button")).to_have_count(1)
    await page.locator("#qa-chosen button").click()
    await page.locator(".ss-material summary").first.click()
    await page.locator("#qa-material-title").fill("仅个人可见的文件名")
    source = "🙂姓名：李明，学号：D203065，邮箱：sample@example.org。外键维护参照完整性。我的私人行程。"
    await page.locator("#qa-material-content").fill(source)
    await page.locator("#qa-material-form button").click()
    await expect(page.locator("#qa-chosen")).to_contain_text("仅个人可见")
    await page.locator("#qa-question").fill("外键的作用是什么？")
    await page.locator("#qa-submit").click()
    await expect(page.locator("#qa-response")).to_contain_text("参照完整性")
    await page.locator("[data-citation]").first.click()
    await expect(page.locator("#qa-original")).to_be_visible()
    await expect(page.locator("#qa-original mark")).to_contain_text("参照完整性")
    await page.locator("#qa-original [data-close]").click()

    await open_view(page, 'group')
    await page.locator("#ss-name").fill("测试组")
    await page.locator("#ss-alias").fill("虚构组员甲")
    await page.locator("#ss-join-btn").click()
    await expect(page.locator("#ss-active")).to_be_visible()
    await page.locator(".ss-invite summary").click()
    invitation = await page.get_by_role("textbox", name="小组邀请码").input_value()
    peer = await browser.new_page(viewport={"width": 1100, "height": 850})
    peer.on("pageerror", lambda error: errors.append(str(error)))
    await peer.goto(second_base)
    await open_view(peer, 'group')
    await peer.locator("#ss-action").select_option("join")
    await peer.locator("#ss-name").fill(invitation)
    await peer.locator("#ss-alias").fill("虚构组员乙")
    await peer.locator("#ss-join-btn").click()
    await expect(peer.locator("#ss-feed")).to_contain_text("成员 2")
    await page.locator("#ss-kind").select_option("material")
    await page.locator("#ss-items input").first.check()
    await page.locator("#ss-review").click()
    await expect(page.locator("#ss-preview [data-hit-row]")).to_have_count(3)
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await page.locator(".ss-original").evaluate("(el) => el.setSelectionRange(0,el.value.indexOf('我的私人行程'))")
    await page.locator("[data-slice]").click()
    await expect(page.locator(".ss-outgoing")).not_to_contain_text("私人行程")
    async def slow_preview(route):
        await asyncio.sleep(.45)
        await route.continue_()
    await page.route("**/api/study/preview", slow_preview)
    for label in ("姓名", "学号", "邮箱"):
        choice = page.locator(".ss-hit").filter(has=page.locator("legend",has_text=label)).get_by_role("radio",name="隐去")
        await choice.check()
    await expect(page.locator("#ss-review-status")).to_contain_text("测试组")
    await expect(page.locator("#ss-preview input:checked")).to_have_count(3)
    if capture:
        await page.locator("#ss-preview").screenshot(path=capture/"group-privacy-review.png",animations="disabled")
    await page.unroute("**/api/study/preview", slow_preview)
    await page.locator("#ss-publish").click()
    await expect(page.locator("#ss-feed")).to_contain_text("参照完整性")
    for omitted in ("李明", "D203065", "sample@example.org", "私人行程", "仅个人可见的文件名"):
        await expect(page.locator("#ss-feed")).not_to_contain_text(omitted)
    await expect(peer.locator('[data-updates]')).to_have_text('查看最新',timeout=16000)
    await peer.locator('[data-updates]').click()
    await expect(peer.locator("#ss-feed")).to_contain_text("虚构组员甲")
    await expect(peer.locator("#ss-feed")).to_contain_text("参照完整性")
    if capture:
        await peer.locator("#ss-feed-panel").screenshot(path=capture/"group-published-excerpt.png",animations="disabled")
    await expect(peer.locator("#ss-feed [data-withdraw]")).to_have_count(0)
    # While the peer is reading, a quiet activity check must preserve the existing DOM and selection.
    await peer.locator(".ss-feed-card p").evaluate("""el=>{
      el.dataset.reading='retained'; const r=document.createRange(); r.selectNodeContents(el);
      const s=getSelection();s.removeAllRanges();s.addRange(r);
    }""")
    async with peer.expect_response(lambda r: r.url.partition('?')[0].endswith('/activity'),timeout=16000):
        await peer.locator(".ss-feed-card p").wait_for()
    await expect(peer.locator('[data-reading="retained"]')).to_be_visible()
    assert "参照完整性" in await peer.evaluate("getSelection().toString()")
    # Two windows for the same member can race. Keep the reviewed first draft for reconciliation.
    assert (await page.request.post(base+"/api/study/materials",data={"title":"两表约束的勘误","content":"外键有助于保证两表的参照完整性。"})).status == 200
    await page.locator("#ss-feed [data-edit]").click()
    await page.locator("#ss-query").fill("两表约束的勘误")
    await page.locator("#ss-picker [data-search]").click()
    await page.locator("#ss-items input").first.check()
    await page.locator("#ss-review").click()
    await expect(page.locator("#ss-publish")).to_be_enabled()
    other=await browser.new_page()
    try:
        authenticated=(await (await other.request.get(base+"/api/study/groups")).json())["items"][0]["membership_id"]
        feed=(await (await other.request.get(base+f"/api/study/groups/{authenticated}/entries")).json())["items"]
        item=feed[0]
        source_c=(await (await other.request.post(base+"/api/study/materials",data={"title":"另一窗口的资料","content":"另一窗口已提交的公开结论。"})).json())["id"]
        draft={"entries":[{"kind":"material","id":source_c,"scope":"whole"}],
               "target":{"membership_id":authenticated,"entry_id":item["entry_id"],"version":item["version"]}}
        receipt=(await (await other.request.post(base+"/api/study/preview",data=draft)).json())["receipt"]
        status=await other.request.post(base+f"/api/study/groups/{authenticated}/entries/{item['entry_id']}/replace",data=dict(draft,receipt=receipt))
        assert status.status==200
    finally:
        await other.close()
    await page.locator("#ss-publish").click()
    await expect(page.locator("#ss-review-status")).to_contain_text("已在其他窗口更新")
    await expect(page.locator("#ss-chosen")).to_contain_text('两表约束的勘误')
    await page.locator("#ss-edit-target [data-latest]").click()
    await expect(page.locator("#ss-edit-target details")).to_contain_text("另一窗口已提交")
    await page.locator("#ss-review").click()
    await page.locator("#ss-publish").click()
    await expect(page.locator("#ss-feed")).to_contain_text("第 3 版")
    await expect(page.locator("#ss-feed")).to_contain_text("保证两表的参照完整性")
    async def offline(route):
        await route.fulfill(status=503,json={"detail":"验收用临时断线"})
    await page.route("**/api/study/groups/*/entries?*",offline)
    await page.locator("#ss-refresh").click()
    await expect(page.locator("[data-sync]")).to_contain_text("显示的是上次加载的内容")
    await expect(page.locator("#ss-feed")).to_contain_text("第 3 版")
    await page.unroute("**/api/study/groups/*/entries?*",offline)
    await page.locator("[data-updates]").click()
    await expect(page.locator("[data-sync]")).to_have_text("已是最新")
    await peer.locator("#ss-kind").select_option("material")
    await expect(peer.locator("#ss-items")).to_contain_text("没有找到内容")
    peer.once("dialog", lambda d: d.accept())
    await peer.get_by_role("button", name="退出小组").click()
    await expect(peer.locator("#ss-feed-panel")).not_to_be_visible()
    await expect(peer.locator("#ss-active")).to_have_count(0)
    await page.set_viewport_size({"width": 390, "height": 844})
    await expect(page.locator("#ss-feed")).to_be_visible()
    assert await page.locator('#group').evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
    # A second window can remove a source after an answer has already been saved.
    material_id = (await (await page.request.get(base+"/api/study/sources",params={"kind":"material","q":"仅个人可见的文件名"})).json())["items"][0]["id"]
    assert (await page.request.delete(base+f"/api/study/materials/{material_id}")).status == 200
    await open_view(page, 'ask')
    await page.locator("#qa-branches summary").click()
    await page.locator("#qa-branches [data-root]").first.click()
    await page.locator("#qa-branches [data-turn]").first.click()
    await page.locator("#qa-branches [data-cited]").first.click()
    await expect(page.locator("#qa-original [data-status]")).to_contain_text("资料已删除")
    await expect(page.locator("#qa-original .ss-quote")).to_contain_text("参照完整性")
    await page.locator("#qa-original [data-close]").click()
    # Locate a sentence near the end of a long Chinese handout without dragging through it.
    body = "复习关系数据库的约束和运算。\n"*7500 + "🙂验证无损分解需要检查连接能否还原原关系。下一段个人草稿。"
    assert (await page.request.post(base+"/api/study/materials",data={"title":"长篇复习讲义","content":body})).status == 200
    await open_view(page, 'group')
    await page.locator("#ss-kind").select_option("material")
    await page.locator("#ss-query").fill("长篇复习讲义")
    await page.locator("#ss-picker [data-search]").click()
    await page.locator("#ss-items input").first.check()
    await page.locator("#ss-review").click()
    await expect(page.locator("#ss-review-status")).to_contain_text("12000")
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await page.locator(".ss-locate summary").press("Enter")
    await page.locator("[data-find]").fill("无损分解")
    await expect(page.locator("[data-match-count]")).to_have_text("1 / 1 处匹配")
    await page.locator("[data-find-add]").press("Enter")
    await expect(page.locator(".ss-outgoing")).to_have_text("🙂验证无损分解需要检查连接能否还原原关系。")
    await expect(page.locator("#ss-publish")).to_be_enabled()
    await page.locator("[data-remove-range]").press("Enter")
    await expect(page.locator(".ss-outgoing")).to_have_text("还没有选择片段")
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await expect(page.locator(".ss-original")).to_be_focused()
    await page.locator("#ss-chosen [data-remove]").click()
    await page.request.post(base+"/api/study/materials", data={"title":"隐私命中分页演示",
        "content":"\n".join(f"🙂 第{i}组的联系方式为 p{i}@example.org。" for i in range(120))})
    await page.locator("#ss-query").fill("隐私命中分页演示")
    await page.locator("#ss-query").press("Enter")
    await expect(page.locator("#ss-items")).to_contain_text("隐私命中分页演示")
    await page.locator("#ss-items input").first.check()
    await page.locator("#ss-review").click()
    await expect(page.locator("[data-hit-status]")).to_contain_text("1–8 / 120")
    await expect(page.locator("[data-hit-row]")).to_have_count(8)
    for radio in await page.locator('[data-hit-row] input[value="redact"]').all():
        await radio.check()
    await page.locator("[data-hit-pending]").press("Enter")
    await expect(page.locator("[data-hit-status]")).to_contain_text("9–16 / 120")
    await expect(page.locator('[data-hit-row] input').first).to_be_focused()
    await page.locator("[data-hit-locate]").first.press("Enter")
    assert await page.locator(".ss-original").evaluate("n=>n.value.slice(n.selectionStart,n.selectionEnd)") == "p8@example.org"
    await page.locator("[data-slice]").press("Enter")
    await expect(page.locator("[data-hit-status]")).to_contain_text("1–1 / 1")
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await page.locator('[data-hit-row] input[value="redact"]').check()
    await expect(page.locator("#ss-publish")).to_be_enabled()
    await expect(page.locator(".ss-outgoing")).to_have_text("〔邮箱已隐去〕")
    await page.set_viewport_size({"width":320,"height":844})
    new_group = await (await page.request.post(base + "/api/study/groups", data={"name":"另一个讨论组"+"复习"*26,"alias":"a"*56})).json()
    await page.locator("#ss-refresh").click()
    await expect(page.locator("#ss-active option")).to_have_count(2)
    await expect(page.locator("#ss-publish")).to_be_enabled()
    await page.locator("#ss-active").select_option(str(new_group["membership_id"]))
    await expect(page.locator("#ss-active")).to_be_focused()
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await expect(page.locator("#ss-feed")).to_contain_text("共 0 条")
    await page.locator("#ss-review").click()
    await expect(page.locator("#ss-review-status")).to_contain_text("另一个讨论组")
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    selected_id=int((await page.locator("#ss-chosen [data-remove]").get_attribute("data-remove")).split(":")[1])
    with app.connect() as db:
        db.execute("UPDATE study_material SET content='插入的私人留言。\n' || content || '\n公开的新定义。' WHERE material_id=?",(selected_id,))
    await page.locator("#ss-publish").click()
    await expect(page.locator("#ss-review-status")).to_contain_text("原文已更新")
    await expect(page.locator("#ss-feed")).to_contain_text("共 0 条")
    await page.get_by_role("button",name="加载最新原文",exact=True).click()
    await expect(page.locator(".ss-outgoing")).to_have_text("还没有选择片段")
    await expect(page.locator("#ss-publish")).to_be_disabled()
    await page.locator(".ss-original").evaluate("el=>el.setSelectionRange(el.value.indexOf('公开的新定义。'),el.value.length)")
    await page.locator("[data-slice]").click()
    await expect(page.locator(".ss-outgoing")).to_have_text("公开的新定义。")
    await page.locator("#ss-publish").click()
    await expect(page.locator("#ss-feed .ss-feed-card p")).to_have_text("公开的新定义。")
    assert not errors, errors
    await peer.close()
    await page.close()
    await check_picker(browser, base)
    return {"browser": "Microsoft Edge", "checked": ["材料入库", "仅选中来源问答", "引文定位", "创建小组",
            "问答和统计页签键盘操作", "删除来源后的历史引用", "含表情片段选择", "逐项核对", "共享端脱敏结果",
            "第二成员独立服务", "成员退出", "窄屏布局", "十万字讲义定位", "键盘增删中文句子",
            "成员更新提示", "同步保留选区", "双窗口替换冲突与恢复", "掉线保留阅读内容",
            "刷新后返回回答及引文", "34份材料跨页键盘选择", "32份材料问答覆盖范围",
            "120处隐私命中分页、跳到未核对项与原文定位", "切换小组后重新核对目标", "已保存回答的网络重试去重",
            "原文修改后拦截旧选区并重新手选"]}


async def main(capture=None):
    if capture:
        capture.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studyvault-share-browser-") as directory:
        root = Path(directory)
        personal = root / "personal.db"
        with patch.object(app, "DB_PATH", personal):
            app.restore_bundled(*write_bundle(root))
            with service("group", root / "group.db") as group, service("personal", personal, group) as base, \
                    service("personal", root / "peer.db", group) as peer:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(channel="msedge", headless=True)
                    try:
                        print(json.dumps(await check(browser, base, peer, capture), ensure_ascii=False))
                    finally:
                        await browser.close()


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--capture",type=Path,help="保存三张面向使用说明的合成场景截图")
    asyncio.run(main(parser.parse_args().capture))
