"""Check the normal entry point of each view at phone, tablet and desktop widths."""
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright, expect

from browser_check import app, serve
from browser_navigation import open_view
from support import write_bundle


async def check_header(page, width, opened=None):
    issues = await page.evaluate("""open => {
      const problems = [];
      const nav = document.querySelector('.topnav');
      const panel = open === null ? null : nav.querySelectorAll('.nav-panel')[open];
      const containers = [...document.querySelectorAll('.topbar, .topbar-inner, .topnav'), ...(panel ? [panel] : [])];
      for (const element of containers) {
        const start = [element.scrollLeft, element.scrollTop];
        element.scrollLeft = 10000;
        element.scrollTop = 10000;
        if (Math.abs(element.scrollLeft) > 1 || Math.abs(element.scrollTop) > 1)
          problems.push([element.className, 'scrollable', element.scrollLeft, element.scrollTop]);
        [element.scrollLeft, element.scrollTop] = start;
      }
      const controls = panel ? panel.querySelectorAll('button, a[href]')
        : document.querySelectorAll('.topbar summary, .topbar button, .topbar a[href]');
      for (const control of controls) {
        if (!control.getClientRects().length || control.closest('details:not([open]) > .nav-panel')) continue;
        const rect = control.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        if (rect.left < -1 || rect.top < -1 || rect.right > innerWidth + 1 ||
            rect.bottom > innerHeight + 1 || !control.contains(hit))
          problems.push([control.textContent.trim(), 'clipped or obscured', rect.left, rect.top, rect.right, rect.bottom]);
      }
      return problems;
    }""", opened)
    assert not issues, (width, "navigation panel" if opened is not None else "closed header", issues)


async def check_real_scrollbars(browser):
    """An ordinary overflowing document must have a measurable scrollbar in this Edge process."""
    control = await browser.new_page()
    try:
        await control.set_content("""<!doctype html><style>
          html {overflow-y:scroll} html::-webkit-scrollbar {width:18px}
          html::-webkit-scrollbar-thumb {background:#333} body {min-height:200vh}
          </style><p>滚动条对照页</p>""")
        gutter = await control.evaluate('innerWidth - document.documentElement.clientWidth')
        assert gutter > 0, f"Edge control document has no visible scrollbar ({gutter}px)"
        return gutter
    finally:
        await control.close()


async def check_root_scrolling(page, width):
    await open_view(page, 'stats')
    await page.wait_for_function("document.scrollingElement.scrollHeight - innerHeight >= 400")
    await page.locator('#page-title').click(position={'x': 2, 'y': 2})
    await page.evaluate('window.scrollTo({top:0, behavior:"instant"})')
    gutter = await page.evaluate('innerWidth - document.documentElement.clientWidth')
    assert gutter == 0, (width, "visible root scrollbar", gutter)
    await page.mouse.move(4, 300)
    await page.mouse.wheel(0, 140)
    await page.wait_for_function('document.scrollingElement.scrollTop >= 120')
    previous = await page.evaluate('document.scrollingElement.scrollTop')
    await page.keyboard.press('PageDown')
    await page.wait_for_function('before => document.scrollingElement.scrollTop >= before + 150', arg=previous)


async def audit(base):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="msedge",headless=True,ignore_default_args=['--hide-scrollbars'])
        try:
            control_gutter = await check_real_scrollbars(browser)
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(base)
            await page.wait_for_function("window.studyReady")
            views = await page.locator(".topnav .nav").evaluate_all("buttons=>buttons.map(b=>b.dataset.view)")
            widths = (320, 390, 768, 1024, 1440)
            toggles = page.locator('.topnav details.nav-group > summary.nav-toggle')
            panels = page.locator('.topnav details.nav-group > summary.nav-toggle + .nav-panel')
            assert await toggles.count() == await panels.count() > 0
            assert len(set(views)) == len(views)
            for width in widths:
                await page.set_viewport_size({"width":width,"height":844 if width < 768 else 900})
                await page.mouse.move(2, 200)
                await check_header(page, width)
                for index in range(await toggles.count()):
                    toggle = toggles.nth(index)
                    panel = panels.nth(index)
                    await toggle.click()
                    await expect(toggle).to_have_attribute('aria-expanded', 'true')
                    await expect(panel).to_be_visible()
                    await check_header(page, width, index)
                    await toggle.click()
                    await expect(panel).to_be_hidden()
                for view in views:
                    await open_view(page, view)
                    await expect(page.locator(f'#{view}')).to_be_visible()
                    await page.wait_for_load_state('networkidle')
                    page_width = await page.evaluate('document.documentElement.scrollWidth')
                    assert page_width <= width + 1, (width, view, page_width)
                    current = page.locator('.topnav [aria-current=page]')
                    await expect(current).to_have_count(1)
                    await expect(current).to_have_attribute('data-view', view)
                    group = page.locator('.topnav .nav-group').filter(has=page.locator(f'.nav[data-view="{view}"]'))
                    selected = page.locator('.topnav .nav-toggle.active')
                    await expect(selected).to_have_count(await group.count())
                    if await group.count():
                        await expect(group.locator(':scope > .nav-toggle.active')).to_have_count(1)
                    opened = await page.locator('.topnav details[open] > summary').all_text_contents()
                    hovered = await page.locator('.topnav summary:hover').all_text_contents()
                    assert not opened, (width, view, "menu reopened after navigation", opened, hovered)
                    if width == 320 and view == 'mistakes':
                        # Closing this menu uncovers a second row under the stationary mouse.
                        data_group = page.locator('.topnav details').filter(has=page.locator('.nav[data-view=data]'))
                        await page.mouse.move(2, 230)
                        await data_group.locator('summary').hover()
                        await expect(data_group).to_have_js_property('open', True)
                        await page.mouse.move(2, 230)
                        await expect(data_group).to_have_js_property('open', False)
                await check_root_scrolling(page, width)
            assert not errors, errors
            print(f"PASS: {len(views)} views, accessible menus, no navigation scroll, wheel/PageDown on "
                  f"overflow pages at widths {widths}, visible control scrollbar {control_gutter}px")
        finally:
            await browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        database = folder/'layout.db'
        with patch.object(app,'DB_PATH',database):
            app.restore_bundled(*write_bundle(folder,5))
            with app.connect() as db:
                db.execute("UPDATE conversation SET title=? WHERE conversation_id=1",('SourceCodeIdentifier'*10,))
                db.execute("""INSERT INTO annotation(message_id,author_id,annotation_type,content)
                    SELECT min(message_id),1,'QUESTION',? FROM message""",('LongSQLIdentifier'*12,))
        with serve(database) as base:
            asyncio.run(audit(base))
