import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from aiohttp import web
from chatgpt_web2api.api_server import APIServer
from chatgpt_web2api.config import Config


class Attempts(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_after_failure(self):
        for stream in (True, False):
            driver = MagicMock()
            driver.navigate_new_chat = AsyncMock()
            api = APIServer(Config(), driver)
            request = MagicMock(headers={})
            request.json = AsyncMock(return_value={"stream":stream,"messages":[{"role":"user","content":"test"}]})
            failure = web.StreamResponse()
            failure["send_failed"] = True
            api._stream_response = AsyncMock(return_value=failure)
            api._full_response = AsyncMock(side_effect=RuntimeError("test failure"))
            with patch("chatgpt_web2api.api_server.MutationLock", return_value=MagicMock()):
                await api._handle_chat(request)
                blocked = await api._handle_chat(request)
            self.assertEqual(blocked.status,422)
            driver.navigate_new_chat.assert_awaited_once()

    async def test_shared_temporary_page(self):
        driver = MagicMock()
        driver.navigate_new_chat = AsyncMock()
        driver.on_temporary_page = AsyncMock(return_value=True)
        api = APIServer(Config(), driver)
        request = MagicMock(headers={})
        request.json = AsyncMock(return_value={"temporary_chat":True,"messages":[{"role":"user","content":"test"}]})
        api._full_response = AsyncMock(return_value=web.Response())
        with patch("chatgpt_web2api.api_server.MutationLock", return_value=MagicMock()):
            for _ in range(2):
                self.assertEqual((await api._handle_chat(request)).status,200)
        driver.navigate_new_chat.assert_awaited_once_with(temporary=True)

    async def test_shadow_model_is_listed_and_enforces_shared_temporary_mode(self):
        import json

        driver = MagicMock()
        driver.get_models = AsyncMock(return_value=[{"slug": "auto"}])
        driver.navigate_new_chat = AsyncMock()
        driver.on_temporary_page = AsyncMock(return_value=True)
        driver.select_model = AsyncMock()
        api = APIServer(Config(), driver)
        request = MagicMock(headers={})
        models = json.loads((await api._handle_models(request)).text)["data"]
        self.assertIn("gpt_shadow", [model["id"] for model in models])
        api._full_response = AsyncMock(return_value=web.Response())
        api._stream_response = AsyncMock(return_value=web.Response())
        body = {"model": "gpt_shadow", "temporary_chat": False,
                "messages": [{"role": "user", "content": "test"}]}
        with patch("chatgpt_web2api.api_server.MutationLock", return_value=MagicMock()):
            request.json = AsyncMock(return_value=body)
            self.assertEqual((await api._handle_chat(request)).status, 200)
            request.json.return_value = {**body, "stream": True}
            self.assertEqual((await api._handle_chat(request)).status, 200)
            request.json.return_value = {**body, "conversation_id": "existing"}
            self.assertEqual((await api._handle_chat(request)).status, 400)
        driver.navigate_new_chat.assert_awaited_once_with(temporary=True)
        driver.select_model.assert_not_awaited()
        self.assertEqual(api._full_response.await_args.args[1], "gpt_shadow")
        self.assertEqual(api._stream_response.await_args.args[1], "gpt_shadow")
