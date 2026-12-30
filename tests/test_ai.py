from pathlib import Path
import os
import tempfile
import threading
import unittest

from studio.ai import Profile, Profiles, ApiError, capability, payload, replacement, prompt_text, protect
from studio.client import Client
from tests.mock_api import server


class ApiTests(unittest.TestCase):
    def test_minimal_model_probe(self):
        for service, model in (("openai", "gpt-5.4"), ("kimi", "kimi-k3"), ("claude", "claude-opus-5")):
            p = self.profile(service, model)
            p.level = "high"
            for stream in [True, False]:
                p.stream = stream
                self.assertEqual(Client(p).test_model(), "OK")
                body = self.seen[-1][2]
                self.assertNotIn("instructions", body)
                self.assertNotIn("system", body)
                if p.protocol == "responses":
                    self.assertEqual(body["input"], "请只回复 OK")
                    self.assertEqual(body["reasoning"], {"effort": "high"})
                else:
                    self.assertEqual(body["messages"], [{"role": "user", "content": "请只回复 OK"}])
                    if p.protocol == "messages":
                        self.assertEqual(body["output_config"], {"effort": "high"})
                    else:
                        self.assertEqual(body["reasoning_effort"], "high")

    def test_claude_messages_and_limits(self):
        p = self.profile("claude", "claude-mock", "/anthropic")
        p.models = Client(p).models()
        self.assertEqual(self.seen[-1][:2], ("/anthropic/models?after_id=claude-mock", None))
        self.assertEqual(capability(p), ("output_config.effort", ["medium", "high", "max"]))
        p.level = "high"
        for stream in (True, False):
            p.stream = stream
            answer = Client(p).answer("测试")
            self.assertEqual(answer, "assign dout = din;")
            route, auth, body = self.seen[-1]
            self.assertEqual(route, "/anthropic/messages")
            self.assertIsNone(auth)
            self.assertEqual(body["output_config"], {"effort": "high"})
            self.assertTrue(body["system"])
            self.assertEqual(body["messages"], [{"role": "user", "content": "测试"}])
            self.assertGreater(body["max_tokens"], 0)
            limited = self.profile("claude", "claude-mock", "/limit")
            limited.stream = stream
            self.assertRaises(ApiError, Client(limited).answer, "too long")
        p.model = "claude-opus-5"
        self.assertEqual(capability(p)[1], [])
        self.assertRaises(ApiError, payload, p, "test")
        p = self.profile("claude", "claude-opus-5", "/short")
        self.assertRaises(ApiError, Client(p).answer, "test")

    def test_testbench_guard(self):
        from studio import ROOT
        from studio.generate import validate_bench

        sample = (ROOT / "examples/pulse_counter/sim/tb_pulse_counter.v").read_text(encoding="utf8")

        def validate(text):
            return validate_bench(text, "pulse_counter", "tb_pulse_counter")

        self.assertEqual(validate(sample).name, "tb_pulse_counter")
        for variant in (
            sample.replace("TEST_PASS", "test"),
            sample.replace("TEST_FAIL", "test"),
            sample.replace("u_pulse_counter(", ""),
            sample.replace("module tb_pulse_counter;", "module other;"),
            '`include "external.v"\n' + sample,
            sample.replace("$finish;", "$dumpvars;"),
        ):
            self.assertRaises(ValueError, validate, variant)

    def test_qwen_workspace_url_and_pages(self):
        p = Profile.default("bailian")
        self.assertRaises(ApiError, p.endpoint)
        p.url = p.url.replace("{WorkspaceId}", "ws-mock")
        self.assertTrue(p.endpoint().endswith("/compatible-mode/v1"))
        p.url = p.url.replace("aliyuncs.com", "aliyuncs.com.example")
        self.assertRaises(ApiError, p.endpoint)
        p = self.profile("bailian", "qwen4-max", "/compatible-mode/v1")
        models = Client(p).models()
        self.assertEqual(set(models), {"qwen4-max", "qwen3.6-plus"})
        self.assertEqual(self.seen[-1][0], "/api/v1/models?page_no=2&page_size=100")
        p.level = "xhigh"
        Client(p).answer("测试")
        self.assertEqual(self.seen[-1][0], "/compatible-mode/v1/chat/completions")
        self.assertEqual(self.seen[-1][2]["reasoning_effort"], "xhigh")
        p.model = "qwen3.6-plus"
        p.level = "disabled"
        self.assertIs(payload(p, "test")["enable_thinking"], False)

    def test_gemini_list_and_effort(self):
        p = self.profile("gemini", "gemini-3-flash-preview", "/v1beta/openai")
        self.assertEqual(set(Client(p).models()), {"gemini-3-flash-preview", "gemini-4-neon"})
        self.assertEqual(self.seen[-1][0], "/v1beta/openai/models?pageToken=page+2")
        p.level = "minimal"
        Client(p).answer("检查")
        self.assertEqual(self.seen[-1][2]["reasoning_effort"], "minimal")
        p.model = "gemini-4-neon"
        self.assertRaises(ApiError, payload, p, "test")
        p.level = "xhigh"
        self.assertEqual(payload(p, "test")["reasoning_effort"], "xhigh")
        p.model = "gemini-2.5-pro"
        self.assertNotIn("none", capability(p)[1])

    def test_service_origin_locked_on_load(self):
        source = {"services": {"openai": {"url": "https://example.test/v1", "env": True}}}
        from unittest.mock import patch

        with patch("studio.ai.json_data", return_value=source):
            items = Profiles(Path("test.json"))
            self.assertEqual(items.current().url, "https://api.openai.com/v1")
            self.assertFalse(items.current().env)
            self.assertIn("忽略", items.notice)

    @classmethod
    def setUpClass(cls):
        cls.srv = server()
        cls.url, cls.seen = cls.srv.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.srv.__exit__(None, None, None)

    def profile(self, name="openai", model="gpt-5.4", suffix="/v1"):
        p = Profile.default(name)
        p.model = model
        p.url = self.url + suffix
        p.key = "vs-test-key"
        return p

    def test_models(self):
        p = self.profile()
        models = Client(p).models()
        self.assertEqual(len(models), 5)
        self.assertEqual(self.seen[-2], ("/v1/models", "Bearer vs-test-key", None))
        self.assertEqual(models["deepseek-v4-pro"], ["high", "max"])
        p.models = models
        p.model = "custom-model"
        self.assertEqual(capability(p)[1], ["low", "medium", "high"])

    def test_openai_both_protocols(self):
        for protocol in ("responses", "chat"):
            for stream in (True, False):
                p = self.profile()
                p.protocol = protocol
                p.level = "high"
                p.stream = stream
                output = []
                result = Client(p).answer("test", output.append)
                self.assertEqual(result, "assign dout = din;")
                self.assertEqual("".join(output), result)
                endpoint, token, data = self.seen[-1]
                if protocol == "responses":
                    self.assertEqual(endpoint, "/v1/responses")
                    self.assertEqual(data["reasoning"], {"effort": "high"})
                    self.assertIs(data["store"], False)
                    self.assertNotIn("messages", data)
                else:
                    self.assertEqual(endpoint, "/v1/chat/completions")
                    self.assertEqual(data["reasoning_effort"], "high")
                    self.assertNotIn("reasoning", data)

    def test_kimi(self):
        p = self.profile("kimi", "kimi-k3.1-pro")
        p.level = "max"
        self.assertEqual(Client(p).answer("检查"), "assign dout = din;")
        args = self.seen[-1][-1]
        self.assertNotIn("thinking", args)
        self.assertEqual(args["reasoning_effort"], "max")
        for m in ("kimi-k2.5", "kimi-k2.6"):
            p.model = m
            for mode in ("disabled", "enabled"):
                p.level = mode
                Client(p).answer("测试")
                args = self.seen[-1][-1]
                self.assertEqual(args["thinking"], {"type": mode})
                self.assertNotIn("reasoning_effort", args)
        p.model = "kimi-k2.7-code"
        p.level = "disabled"
        self.assertRaises(ApiError, payload, p, "test")

    def test_deepseek_advertised_effort(self):
        p = self.profile("deepseek", "deepseek-v4-pro")
        p.models = Client(p).models()
        self.assertEqual(capability(p)[1], ["disabled", "high", "max"])
        p.level = "high"
        Client(p).answer("test")
        d = self.seen[-1][-1]
        self.assertEqual(d["thinking"]["type"], "enabled")
        self.assertEqual(d["reasoning_effort"], "high")
        p.level = "disabled"
        self.assertNotIn("reasoning_effort", payload(p, "test"))

    def test_unknown_model_defaults(self):
        p = self.profile("custom", "abc")
        for k in ("thinking", "reasoning_effort", "reasoning"):
            self.assertNotIn(k, payload(p, "test"))
        p.level = "high"
        self.assertRaises(ApiError, payload, p, "test")
        p.style = "effort"
        self.assertEqual(payload(p, "test")["reasoning_effort"], "high")

    def test_key_redaction_and_redirect(self):
        for path in ("/denied", "/redirect", "/empty", "/bad"):
            p = self.profile(suffix=path)
            with self.assertRaises(ApiError) as exc:
                Client(p).models()
            self.assertNotIn(p.key, str(exc.exception))
            self.assertTrue(self.seen[-1][0].startswith(path))
        self.assertNotIn("vs-test-key", repr(p))

    def test_missing_key_and_bad_url(self):
        p = self.profile()
        p.key = ""
        self.assertRaises(ApiError, Client(p).models)
        for addr in (
            "http://example.com/v1",
            "https://key@localhost/v1",
            "https://example.com?key=1",
            "https://fake.example/v1/models",
            "file:///tmp",
            "http://127.0.0.1.example",
        ):
            p.url = addr
            self.assertRaises(ApiError, p.endpoint)

    def test_incomplete_never_applied(self):
        for family, model in (("openai", "gpt-5.4"), ("kimi", "kimi-k2.6")):
            for path in ("/short", "/missing-stop"):
                with self.assertRaises(ApiError):
                    Client(self.profile(family, model, path)).answer("prompt")
        p = self.profile("custom", "x", "/length")
        p.stream = False
        with self.assertRaises(ApiError):
            Client(p).answer("hello")

    def test_cancel(self):
        client = Client(self.profile(suffix="/slow"))
        seen = threading.Event()

        def run():
            try:
                client.answer("test")
            except (InterruptedError, ApiError, ConnectionError):
                seen.set()

        t = threading.Thread(target=run)
        t.start()
        threading.Event().wait(0.12)
        client.stop()
        t.join(3)
        self.assertTrue(seen.is_set())

    def test_prompts(self):
        prompt = prompt_text("complete", "m.v", 5, "left", "middle", "right")
        self.assertIn("left<CURSOR>right", prompt)
        self.assertEqual(replacement("```verilog\n    x\n```"), "    x")
        self.assertRaises(ApiError, replacement, "```broken")
        self.assertRaises(ApiError, prompt_text, "fix", "m", 5, "", "a" * 60001, "")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_dpapi(self):
        (Path.cwd() / "outputs").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "outputs") as folder:
            path = Path(folder) / "test.json"
            profiles = Profiles(path)
            p = profiles.current()
            p.key = "test-secret-key"
            profiles.save()
            self.assertNotIn(p.key, path.read_text(encoding="utf-8"))
            self.assertFalse(Profiles(path).current().key)
            p.remember = True
            profiles.save()
            self.assertNotIn(p.key, path.read_text(encoding="utf-8"))
            self.assertEqual(Profiles(path).current().key, p.key)
            self.assertRaises(ApiError, protect, protect(b"x", "source"), "other", True)
