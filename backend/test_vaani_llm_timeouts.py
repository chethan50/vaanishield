"""A model that hangs must not hold Vaani's reply: each attempt has its own time limit."""

import os
import unittest
from unittest.mock import patch

from services.vaani_agent import llm as llm_mod
from services.vaani_agent.llm import AgentLLM, AgentLLMError, ChatResult


class _ReadTimeout(Exception):
    """Stands in for the provider SDK's timeout error."""


class _RecordingLLM(AgentLLM):
    """Provider calls are replaced; the first model times out, later ones answer."""

    def __init__(self, chain, failing=()):
        super().__init__(chain=chain)
        self.failing = set(failing)
        self.timeouts = []

    def _attempt(self, provider, model, timeout):
        self.timeouts.append((f"{provider}:{model}", timeout))
        if f"{provider}:{model}" in self.failing:
            raise _ReadTimeout("The read operation timed out")
        return ChatResult(text="Hi Arjun!")

    def _groq_chat(self, model, messages, tools, max_tokens, temperature, timeout=None):
        return self._attempt("groq", model, timeout)

    def _gemini_chat(self, model, messages, tools, max_tokens, temperature, timeout=None):
        return self._attempt("gemini", model, timeout)


CHAIN = [("groq", "fast"), ("gemini", "flash"), ("groq", "small")]


class ModelTimeoutTests(unittest.TestCase):
    def setUp(self):
        for name in ("_cooldowns", "_budgets", "_unavailable_streak"):
            saved = dict(getattr(llm_mod, name))
            getattr(llm_mod, name).clear()
            self.addCleanup(lambda n=name, s=saved: (getattr(llm_mod, n).clear(), getattr(llm_mod, n).update(s)))
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in ("VAANISHIELD_AGENT_MODEL_TIMEOUT", "VAANISHIELD_AGENT_LAST_MODEL_TIMEOUT"):
            os.environ.pop(key, None)

    def _chat(self, client):
        return client.chat([{"role": "user", "content": "hi"}], purpose="probe")

    def test_models_with_a_fallback_get_a_short_limit_and_the_last_a_longer_one(self):
        client = _RecordingLLM(CHAIN, failing={"groq:fast", "gemini:flash"})
        self.assertEqual(self._chat(client).model, "groq:small")
        self.assertEqual(client.timeouts, [("groq:fast", 10.0), ("gemini:flash", 10.0), ("groq:small", 20.0)])

    def test_a_timed_out_model_is_rested_so_the_next_turn_does_not_wait_on_it(self):
        client = _RecordingLLM(CHAIN, failing={"gemini:flash"})
        client.chain = [("gemini", "flash"), ("groq", "fast")]
        self._chat(client)
        client.timeouts.clear()
        self._chat(client)
        self.assertEqual(client.timeouts[0][0], "groq:fast", "the timed-out model goes to the back of the queue")

    def test_limits_can_be_tuned_from_the_environment(self):
        os.environ["VAANISHIELD_AGENT_MODEL_TIMEOUT"] = "6"
        os.environ["VAANISHIELD_AGENT_LAST_MODEL_TIMEOUT"] = "nonsense"
        self.assertEqual(llm_mod.attempt_timeout(is_last=False), 6.0)
        self.assertEqual(llm_mod.attempt_timeout(is_last=True), 20.0, "bad values fall back to the default")

    def test_when_every_model_times_out_the_turn_fails_cleanly(self):
        client = _RecordingLLM([("groq", "fast")], failing={"groq:fast"})
        with self.assertRaises(AgentLLMError):
            self._chat(client)
        self.assertEqual(client.timeouts, [("groq:fast", 20.0)], "a lone model gets the longer limit")


if __name__ == "__main__":
    unittest.main()
