import unittest
from unittest.mock import AsyncMock, Mock

from chatgpt_web2api.cdp_driver import CDPDriver


class BrowserHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_sign_in_tab_does_not_create_another_tab(self):
        driver = CDPDriver(tab_mode="adopt", existing_target="signed-in-tab")
        driver._find_owned_tab_ws = Mock(return_value=None)
        driver._adopt_existing_chatgpt_tab = Mock()
        driver._create_owned_tab = AsyncMock()

        with self.assertRaisesRegex(RuntimeError, "selected at sign-in"):
            await driver.connect()

        driver._adopt_existing_chatgpt_tab.assert_not_called()
        driver._create_owned_tab.assert_not_awaited()

    async def test_first_request_reuses_ready_empty_composer(self):
        driver = CDPDriver(tab_mode="adopt", existing_target="signed-in-tab")
        driver._js = AsyncMock(return_value=True)
        driver._cdp = AsyncMock()

        await driver.navigate_new_chat()

        driver._cdp.assert_not_awaited()
