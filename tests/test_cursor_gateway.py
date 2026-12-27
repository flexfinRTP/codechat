import unittest
from unittest.mock import patch

from cursor_gateway import (
    GATEWAY_KEY,
    app,
    fit_chat_request,
    model_catalog,
    promote_text_tool_calls,
    requested_model,
    rewrite_tool_stream,
)


class CursorGatewayTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_models_require_key(self):
        response = self.client.get("/v1/models")
        self.assertEqual(response.status_code, 401)

    def test_models_lists_both_local_aliases(self):
        response = self.client.get("/v1/models", headers={"Authorization": f"Bearer {GATEWAY_KEY}"})
        self.assertEqual(response.status_code, 200)
        ids = [item["id"] for item in response.get_json()["data"]]
        self.assertEqual(ids, ["ornith-uncensored", "unbound-v2"])

    def test_catalog_helper_lists_both_models(self):
        ids = [item["id"] for item in model_catalog()["data"]]
        self.assertIn("ornith-uncensored", ids)
        self.assertIn("unbound-v2", ids)

    def test_requested_model_accepts_friendly_names(self):
        self.assertEqual(requested_model({"model": "Qwen4"}), "unbound-v2")
        self.assertEqual(requested_model({"model": "Ornith"}), "ornith-uncensored")

    def test_chat_switches_model_then_proxies(self):
        with patch("cursor_gateway.ensure_model") as ensure, patch("cursor_gateway.proxy_upstream") as proxy:
            proxy.return_value = app.response_class("ok", status=200)
            response = self.client.post(
                "/v1/chat/completions",
                json={"model": "ornith-uncensored", "messages": [{"role": "user", "content": "hi"}]},
                headers={"Authorization": f"Bearer {GATEWAY_KEY}"},
            )
        self.assertEqual(response.status_code, 200)
        ensure.assert_called_once_with("ornith-uncensored")
        proxy.assert_called_once()

    def test_fit_chat_request_drops_old_history_to_fit_window(self):
        body = {
            "model": "unbound-v2",
            "max_tokens": 8192,
            "messages": [
                {"role": "system", "content": "You are a coding agent."},
                {"role": "user", "content": "old " * 20000},
                {"role": "assistant", "content": "older reply " * 20000},
                {"role": "user", "content": "keep this latest question"},
            ],
        }
        fitted = fit_chat_request(body, 32768)
        texts = [message.get("content") for message in fitted["messages"]]
        self.assertIn("keep this latest question", texts)
        self.assertEqual(fitted["max_tokens"], 32768 // 6)
        self.assertLess(len(fitted["messages"]), 4)

    def test_fit_chat_request_keeps_tools_and_latest_tool_result(self):
        body = {
            "model": "unbound-v2",
            "messages": [
                {"role": "system", "content": "Use tools."},
                {"role": "user", "content": "old " * 20000},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "file body"},
                {"role": "user", "content": "continue"},
            ],
            "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
        }
        fitted = fit_chat_request(body, 32768)
        self.assertTrue(fitted.get("tools"))
        self.assertEqual(fitted["messages"][-1]["content"], "continue")
        self.assertEqual(fitted.get("tool_choice"), "auto")

    def test_promote_text_tool_calls_to_openai_shape(self):
        payload = {
            "choices": [{
                "message": {"role": "assistant", "content": "<tool_call>{\"name\":\"read_file\",\"arguments\":{\"path\":\"a.py\"}}</tool_call>"},
                "finish_reason": "stop",
            }]
        }
        promoted = promote_text_tool_calls(payload)
        calls = promoted["choices"][0]["message"]["tool_calls"]
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(promoted["choices"][0]["finish_reason"], "tool_calls")

    def test_fit_keeps_current_tool_loop(self):
        body = {
            "model": "unbound-v2",
            "messages": [
                {"role": "system", "content": "Use tools."},
                {"role": "user", "content": "old " * 20000},
                {"role": "assistant", "content": "older reply"},
                {"role": "user", "content": "read app.py"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "print('hi')"},
            ],
            "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
        }
        fitted = fit_chat_request(body, 32768)
        roles = [message.get("role") for message in fitted["messages"]]
        self.assertEqual(roles[-3:], ["user", "assistant", "tool"])
        self.assertEqual(fitted["messages"][-3]["content"], "read app.py")
        self.assertTrue(fitted.get("tools"))

    def test_rewrite_tool_stream_promotes_text_calls(self):
        raw = (
            b'data: {"id":"1","model":"unbound-v2","choices":[{"delta":{"content":"<tool_call>{\\"name\\":\\"read_file\\",\\"arguments\\":{\\"path\\":\\"a.py\\"}}</tool_call>"}}]}\n\n'
            b"data: [DONE]\n\n"
        )
        rewritten = rewrite_tool_stream(raw).decode("utf-8")
        self.assertIn("tool_calls", rewritten)
        self.assertIn("read_file", rewritten)
        self.assertIn("tool_calls", rewritten.split("finish_reason")[-1])

    def test_fit_keeps_image_when_it_fits(self):
        body = {
            "model": "unbound-v2",
            "messages": [
                {"role": "system", "content": "You are a coding agent."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look at this " + ("detail " * 400)},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
                    ],
                },
            ],
        }
        fitted = fit_chat_request(body, 32768)
        content = fitted["messages"][-1]["content"]
        self.assertIsInstance(content, list)
        self.assertTrue(any(isinstance(part, dict) and part.get("type") == "image_url" for part in content))

    def test_fit_drops_whole_image_with_note_when_it_does_not_fit(self):
        body = {
            "model": "unbound-v2",
            "max_tokens": 256,
            "messages": [
                {"role": "system", "content": "You are a coding agent."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look at this"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
                    ],
                },
            ],
        }
        fitted = fit_chat_request(body, 2048)
        content = fitted["messages"][-1]["content"]
        if isinstance(content, list):
            self.assertFalse(any(isinstance(part, dict) and part.get("type") == "image_url" for part in content))
            blob = " ".join(part.get("text") or "" for part in content if isinstance(part, dict))
        else:
            blob = str(content)
        self.assertIn("Media omitted", blob)
        self.assertIn("look at this", blob)


if __name__ == "__main__":
    unittest.main()
