"""Exercise deep links, remembered search filters and keyboard navigation in real Edge."""
import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from browser_check import app, serve
from browser_navigation import click_topnav_item, open_view
from support import write_bundle


def group_for(page, view):
    return page.locator('.topnav details.nav-group').filter(has=page.locator(f'.nav[data-view="{view}"]'))


async def current_view(page, view):
    current = page.locator('.topnav .nav[aria-current=page]')
    await expect(current).to_have_count(1)
    await expect(current).to_have_attribute('data-view', view)
    await expect(page.locator(f'main > section#{view}')).to_be_visible()
    group = group_for(page, view)
    await expect(page.locator('.topnav .nav-toggle.active')).to_have_count(await group.count())
    if await group.count():
        await expect(group.locator(':scope > .nav-toggle.active')).to_have_count(1)
    await expect(page.locator('.topnav .nav-toggle[aria-expanded=true]')).to_have_count(0)
    await expect(page.locator('.topnav details[open]')).to_have_count(0)


async def check_hover(page):
    assert await page.evaluate("matchMedia('(hover: hover) and (pointer: fine)').matches")
    group = group_for(page, 'review')
    toggle = group.locator(':scope > summary.nav-toggle')
    panel = group.locator(':scope > .nav-panel')
    first = panel.locator('button').first
    await page.mouse.move(2, 260)
    await toggle.hover()
    await expect(toggle).to_have_attribute('aria-expanded', 'true')
    await expect(group).to_have_js_property('open', True)
    box = await first.bounding_box()
    assert box
    await page.mouse.move(box['x'] + box['width']/2, box['y'] + box['height']/2, steps=12)
    await expect(first).to_be_visible()
    await page.mouse.move(2, 260, steps=6)
    await expect(group).to_have_js_property('open', False)
    await expect(toggle).to_have_attribute('aria-expanded', 'false')

    await toggle.hover()
    await expect(group).to_have_js_property('open', True)
    await page.keyboard.press('Escape')
    await expect(group).to_have_js_property('open', False)
    await page.mouse.move(2, 260)
    await toggle.hover()
    await expect(panel).to_be_visible()
    await toggle.click()
    await expect(group).to_have_js_property('open', True)
    await page.mouse.move(2, 260)
    # Let the usual hover-leave dismissal expire before checking the pinned state.
    await page.wait_for_timeout(400)
    await expect(panel).to_be_visible()
    await page.mouse.click(2, 260)
    await expect(group).to_have_js_property('open', False)
    await expect(panel).to_be_hidden()


async def check_native_and_touch(browser, url):
    native = await browser.new_context(java_script_enabled=False, viewport={'width': 1280, 'height': 800})
    try:
        page = await native.new_page()
        await page.goto(url)
        groups = page.locator('nav.topnav > details.nav-group')
        assert await groups.count() == 4
        for group in await groups.all():
            summary = group.locator(':scope > summary.nav-toggle')
            panel = group.locator(':scope > .nav-panel')
            await expect(group).to_have_js_property('open', False)
            await summary.click()
            await expect(group).to_have_js_property('open', True)
            await expect(panel.locator('button,a').first).to_be_visible()
            await summary.click()
            await expect(group).to_have_js_property('open', False)
            await expect(panel.locator('button,a').first).to_be_hidden()
    finally:
        await native.close()

    touch = await browser.new_context(has_touch=True, is_mobile=True, viewport={'width': 390, 'height': 844})
    try:
        page = await touch.new_page()
        await page.goto(url)
        await page.wait_for_function('window.studyReady')
        assert await page.evaluate("matchMedia('(hover: none)').matches")
        group = group_for(page, 'data')
        summary = group.locator(':scope > summary.nav-toggle')
        await summary.tap()
        await expect(group).to_have_js_property('open', True)
        await expect(summary).to_have_attribute('aria-expanded', 'true')
        await summary.tap()
        await expect(group).to_have_js_property('open', False)
        await summary.tap()
        await group.locator('.nav[data-view=data]').tap()
        await current_view(page, 'data')
    finally:
        await touch.close()


async def check_dropdowns(page):
    nav = page.locator('.topnav')
    for direct in ('overview', 'library'):
        await expect(nav.locator(f':scope > .nav[data-view="{direct}"]')).to_be_visible()
    for views in (
        {'mistakes', 'review', 'selfcheck', 'prep'}, {'knowledge', 'vocab', 'group'},
        {'ask', 'compare', 'stats'}, {'data'},
    ):
        group = group_for(page, sorted(views)[0])
        await expect(group).to_have_count(1)
        panel_id = await group.locator(':scope > .nav-panel').get_attribute('id')
        assert panel_id
        await expect(group.locator(':scope > summary.nav-toggle')).to_have_attribute('aria-controls', panel_id)
        actual = await group.locator('.nav[data-view]').evaluate_all("items => items.map(item => item.dataset.view)")
        assert set(actual) == views, (views, actual)
    data = group_for(page, 'data')
    await expect(data.locator('.nav-panel #scan')).to_have_count(1)
    await expect(data.locator('.nav-panel #scan')).to_be_hidden()
    await expect(data.locator('.nav-panel a[href="/api/export/conversations.json"]')).to_have_count(1)

    review = group_for(page, 'review')
    toggle = review.locator(':scope > summary.nav-toggle')
    panel = review.locator(':scope > .nav-panel')
    await toggle.focus()
    await page.keyboard.press('Space')
    await expect(toggle).to_have_attribute('aria-expanded', 'true')
    await expect(panel).to_be_visible()
    await page.keyboard.press('Tab')
    inside = await panel.evaluate("el => el.contains(document.activeElement)")
    assert inside, "Tab from an open navigation group must reach a child"
    await page.keyboard.press('Escape')
    await expect(toggle).to_be_focused()
    await expect(toggle).to_have_attribute('aria-expanded', 'false')
    await expect(panel).to_be_hidden()

    children = panel.locator('button,a')
    await toggle.press('ArrowUp')
    await expect(children.last).to_be_focused()
    await page.keyboard.press('ArrowDown')
    await expect(children.first).to_be_focused()
    await page.keyboard.press('Escape')
    await expect(toggle).to_be_focused()

    await toggle.press('Enter')
    await expect(panel).to_be_visible()
    target = panel.locator('.nav[data-view="review"]')
    for _ in range(await panel.locator('button,a').count() + 1):
        if await target.evaluate("el => el === document.activeElement"):
            break
        await page.keyboard.press('Tab')
    await expect(target).to_be_focused()
    await page.keyboard.press('Enter')
    await current_view(page, 'review')

    await toggle.click()
    study = group_for(page, 'knowledge').locator(':scope > .nav-toggle')
    await study.click()
    await expect(panel).to_be_hidden()
    await expect(study).to_have_attribute('aria-expanded', 'true')
    await page.locator('#page-title').click(position={'x': 4, 'y': 4})
    await expect(study).to_have_attribute('aria-expanded', 'false')
    await toggle.click()
    await panel.locator('button,a').last.focus()
    await page.keyboard.press('Tab')
    await expect(toggle).to_have_attribute('aria-expanded', 'false')
    await expect(panel).to_be_hidden()

    # Keep the scan on the same UI and HTTP route while the test owns all input files.
    with patch.object(app, 'scan_and_import', return_value=[]) as scanner:
        async with page.expect_response(lambda res: res.url.endswith('/api/import/scan')) as scanning:
            await click_topnav_item(page, '#scan')
        response = await scanning.value
        assert response.ok and (await response.json())['scanned'] == 0
        scanner.assert_called_once()
    await expect(data.locator('summary.nav-toggle')).to_have_attribute('aria-expanded', 'false')
    async with page.expect_download() as saving:
        await click_topnav_item(page, 'a[href="/api/export/conversations.json"]')
    download = await saving.value
    assert download.suggested_filename == 'studyvault-export.json'
    assert len(json.loads((await download.path()).read_text(encoding='utf-8'))) == 3
    await expect(data.locator('summary.nav-toggle')).to_have_attribute('aria-expanded', 'false')


async def check(url):
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="msedge",headless=True,ignore_default_args=['--hide-scrollbars'])
        context = await browser.new_context(viewport={"width":1360,"height":880},
                                            permissions=["clipboard-read","clipboard-write"])
        page = await context.new_page()
        errors = []
        page.on("pageerror",lambda err: errors.append(str(err)))
        try:
            await page.goto(url)
            await page.wait_for_function("window.studyReady === true")
            await expect(page).to_have_url(url+"/#mistakes")
            await current_view(page, 'mistakes')
            await check_hover(page)
            await check_dropdowns(page)
            await open_view(page, 'mistakes')
            await page.keyboard.press("Control+k")
            await expect(page.locator("#finder-query")).to_be_focused()
            await page.locator("#finder-query").fill("周报")
            await page.keyboard.press("Enter")
            await expect(page.locator("#analytics-week")).to_be_focused()
            await expect(page).to_have_url(url+"/#stats")
            await current_view(page, 'stats')
            await group_for(page, 'data').locator(':scope > .nav-toggle').click()
            await page.go_back()
            await current_view(page, 'mistakes')
            await page.go_forward()
            await current_view(page, 'stats')
            await open_view(page, 'library')
            await current_view(page, 'library')
            await page.locator('#course-filter').select_option(label='数据库系统概论')
            await page.locator('#query').fill('外键')
            await page.locator('#search-button').click()
            await expect(page.locator('.conversation-item')).to_have_count(3)
            await page.locator('.conversation-item').first.click()
            await expect(page.locator('#detail .message')).to_have_count(2)
            await page.locator('#detail .message-permalink').last.click()
            link = await page.evaluate('navigator.clipboard.readText()')
            assert link.startswith(url+'/#library/') and len(link.split('#library/')[1].split('/')) == 2
            other = await context.new_page()
            await other.goto(link)
            await other.wait_for_function('window.studyReady')
            await expect(other.locator('#detail .message.search-hit .speaker')).to_contain_text('#2')
            await other.close()
            await open_view(page, 'stats')
            await page.go_back()
            await expect(page.locator('#query')).to_have_value('外键')
            await expect(page.locator('#detail .message')).to_have_count(2)
            await expect(page.locator('#course-filter option:checked')).to_have_text('数据库系统概论')
            await page.reload()
            await page.wait_for_function('window.studyReady')
            await expect(page.locator('#detail .message')).to_have_count(2)
            await page.set_viewport_size({"width":390,"height":844})
            await expect(page.locator('#close-reader')).to_be_visible()
            await expect(page.locator('#query')).to_be_hidden()
            await page.locator('#close-reader').click()
            await expect(page.locator('#query')).to_be_visible()
            await expect(page.locator('#detail')).to_be_hidden()
            await page.locator('#clear-library-filters').click()
            await expect(page.locator('#course-filter')).to_have_value('')
            await expect(page.locator('#query')).to_have_value('')
            await page.locator('#nav-finder').click()
            await page.locator('#finder-query').fill("nothing-matches")
            await expect(page.locator('#finder-count')).to_contain_text("没有匹配")
            await page.keyboard.press("Escape")
            await expect(page.locator('#nav-finder')).to_be_focused()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            await check_native_and_touch(browser, url)
            assert errors == [], errors
            print("PASS: native disclosures without JavaScript, desktop hover and click, touch, keyboard, "
                  "scan and JSON download, active parent, history, finder, deep link, filters and mobile reader")
        finally:
            await browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        with patch.object(app,'DB_PATH',root/'db.sqlite3'):
            app.restore_bundled(*write_bundle(root,3))
        with serve(root/'db.sqlite3') as base:
            asyncio.run(check(base))
