"""Use the visible top navigation just as a student would."""
from playwright.async_api import Page


async def click_topnav_item(page: Page, selector: str) -> None:
    navigation = page.locator('.topnav')
    group = navigation.locator('details.nav-group').filter(has=page.locator(selector))
    if await group.count() and await group.get_attribute('open') is None:
        await group.locator(':scope > summary.nav-toggle').click()
    await navigation.locator(selector).click()


async def open_view(page: Page, view: str) -> None:
    await click_topnav_item(page, f'[data-view="{view}"]')
