"""Two real Edge windows edit and inspect a live functional-dependency counterexample."""
import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from browser_check import serve


def seed():
    with TestClient(app.app), app.connect() as db:
        db.execute("DELETE FROM knowledge_point")
        courses = [db.execute("SELECT course_id FROM course WHERE course_code=?", (code,)).fetchone()[0]
                   for code in ("DB", "OS")]
        terms = ["B+树", "互斥", "地址映射", "外部排序", "并发", "局部性", "恢复", "排队",
                 "日志", "树索引", "检查点", "死锁", "缓冲区", "缓存", "表空间", "视图", "读写锁"]
        db.executemany("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)",
                       ((course, term) for term in terms for course in courses))
        point = db.execute("INSERT INTO knowledge_point(course_id,point_name) VALUES(?,?)", (courses[0], "访问路径")).lastrowid
        return courses, point


async def check(browser, url, courses, first_point, capture):
    context = await browser.new_context(viewport={"width": 1440, "height": 940})
    observer, teacher = await context.new_page(), await context.new_page()
    errors = []
    for page in (observer, teacher):
        page.on("pageerror", lambda error: errors.append(str(error)))
    await observer.goto(url + "#knowledge")
    await observer.wait_for_function("window.studyReady === true")
    await observer.locator('[data-knowledge-tab="dependency"]').click()
    result = observer.locator("[data-dependency-result]")
    await expect(result.locator("[data-witness-count]")).to_contain_text("17 组")
    await expect(result.locator(".knowledge-counterexample")).to_have_count(8)
    form = observer.locator("[data-sample]")
    await form.locator("input").fill("页式存储")
    await form.locator("input").focus()
    await teacher.goto(url + "#vocab")
    await teacher.wait_for_function("window.studyReady === true")
    await teacher.locator('[data-vocab-kind="points"]').click()
    await teacher.locator("#vocab-course").select_option(str(courses[1]))
    await teacher.locator("#vocab-create-name").fill("访问 路径")
    async with teacher.expect_response(lambda r: r.url.endswith("/api/knowledge-points") and r.request.method=="POST") as write:
        await teacher.locator("#vocab-create-form button").press("Enter")
    second_point = (await (await write.value).json())["point_id"]
    start = time.perf_counter()
    await expect(result.locator("[data-witness-count]")).to_contain_text("18 组", timeout=5000)
    await expect(result.locator(".dependency-recent [data-point]")).to_have_count(2)
    elapsed = round((time.perf_counter()-start)*1000, 1)
    await expect(form.locator("input")).to_have_value("页式存储")
    await expect(form.locator("input")).to_be_focused()
    await expect(result.locator("[data-page-number]")).to_have_text("第 1 / 3 页")
    await expect(result.locator("[data-recent-extra]")).to_have_count(1)
    if capture:
        await observer.screenshot(path=str(capture / "dependency-live-witness.png"))
    await result.locator("[data-locate]").press("Enter")
    await expect(result.locator("[data-page-number]")).to_have_text("第 3 / 3 页")
    await expect(result.locator("[data-recent-extra]")).to_have_count(0)
    source = result.locator(f'[data-point="{second_point}"]')
    await expect(source).to_be_focused()
    await source.press("Enter")
    await expect(observer.locator("#point-notes-view")).to_be_visible()
    await observer.go_back()
    await expect(source).to_be_focused()
    await expect(form.locator("input")).to_have_value("页式存储")
    await expect(result.locator("[data-page-number]")).to_have_text("第 3 / 3 页")

    # API clients cannot send a browser notification. The visible observer's
    # revision check must still detect both the disappearance and the return.
    external = await browser.new_context()
    try:
        start = time.perf_counter()
        reply = await external.request.patch(url + f"/api/knowledge-points/{second_point}",
                    data={"point_name": "仅操作系统使用的概念", "allow_similar": True})
        assert reply.ok
        await expect(result.locator("[data-witness-count]")).to_contain_text("17 组", timeout=6500)
        fallback = round((time.perf_counter()-start)*1000, 1)
        await expect(result.locator(".dependency-recent")).to_have_count(0)
        await expect(result.locator(f'[data-point="{first_point}"]')).to_have_count(0)
        await expect(result.locator("[data-witness-count]")).to_be_focused()
        back = await external.request.patch(url + f"/api/knowledge-points/{second_point}",
                    data={"point_name": "访问 路径", "allow_similar": True})
        assert back.ok
        await expect(result.locator(".dependency-recent [data-point]")).to_have_count(2, timeout=6500)
    finally:
        await external.close()

    for width in (320, 768, 1024, 1440):
        for scheme in ("light", "dark"):
            await observer.set_viewport_size({"width": width, "height": 810})
            await observer.emulate_media(color_scheme=scheme)
            assert await result.evaluate("(el)=>el.scrollWidth<=el.clientWidth+1"), (width, scheme)
    if capture:
        await observer.set_viewport_size({"width": 1024, "height": 840})
        await observer.emulate_media(color_scheme="light")
        await observer.screenshot(path=str(capture / "dependency-witness-page.png"))
    assert not errors, errors
    await context.close()
    return {"broadcast_after_commit_ms": elapsed, "external_api_change_ms": fallback}


async def main(args):
    original = app.DB_PATH
    try:
        with tempfile.TemporaryDirectory(prefix="studyvault-fd-witness-") as tmp:
            app.DB_PATH = Path(tmp)/"demo.sqlite3"
            courses, point = seed()
            if args.capture:
                args.capture.mkdir(exist_ok=True, parents=True)
            with serve(app.DB_PATH) as url:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(channel="msedge", headless=True)
                    try:
                        timing = await check(browser, url, courses, point, args.capture)
                    finally:
                        await browser.close()
    finally:
        app.DB_PATH = original
    print("Live dependency witness browser checks passed", timing)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--capture", type=Path)
    asyncio.run(main(args.parse_args()))
