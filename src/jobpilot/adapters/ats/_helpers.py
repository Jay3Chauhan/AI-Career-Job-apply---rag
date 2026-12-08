from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from patchright.async_api import Page

logger = logging.getLogger(__name__)


async def click_first_apply_button(page: Page) -> bool:
    """Click the job page's Apply CTA, but only when no application form is showing yet.

    Never matches final-submit buttons ("Submit application"), so it is dry-run safe.
    """
    from jobpilot.browser.widgets import click_apply_cta
    from jobpilot.engine.page_state import inspect_page

    try:
        info = await inspect_page(page)
        if info.visible_fields >= 2:
            return False
        clicked = await click_apply_cta(page)
        if clicked:
            await page.wait_for_timeout(800)
            return True
    except Exception as exc:
        logger.debug("click_first_apply_button: %s", exc)
    return False
