"""Tests for handing a bounded task to a cheap model.

This exists to move reading out of an expensive context: 449k of one session's
516k tokens were file contents and command output entering the window and staying
there. A delegated survey returns a conclusion instead, for fractions of a penny.

The properties worth pinning are about *failure*, because the failure mode here
is silent. `gpt-oss` models emit `reasoning_content` as a separate field and
reasoning is billed before content, so a tight `max_tokens` returns
`content == ""` with a normal `finish_reason` and no error at all. Measured:
three models at `max_tokens=160` all returned empty strings while spending the
full budget. A delegate that passes that blank on puts a hole in whatever
consumed it, and the hole looks like an answer.

No network. Every call is faked, because a test that needs an API key and a
provider is a test that gets skipped.
"""
from __future__ import annotations

import io
import json
import unittest
import unittest.mock as mock

from code_intelligence import delegate


def fake_response(content: str = "an answer", reasoning: str = "",
                  completion_tokens: int = 40, cost: float = 0.00009,
                  finish: str = "stop"):
    payload = {
        "choices": [{"finish_reason": finish,
                     "message": {"role": "assistant", "content": content,
                                 "reasoning_content": reasoning}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": completion_tokens,
                  "estimated_cost": cost},
    }
    cm = mock.MagicMock()
    cm.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
    cm.__exit__.return_value = False
    return cm


class DelegateCase(unittest.TestCase):
    def setUp(self) -> None:
        delegate.LEDGER.__init__()
        self._key = mock.patch.object(delegate, "api_key", lambda: "test-key")
        self._key.start()

    def tearDown(self) -> None:
        self._key.stop()


class TestTheEmptyContentTrap(DelegateCase):
    """The failure that has no error, from the provider's own behaviour."""

    def test_empty_content_raises_rather_than_returning_a_blank(self) -> None:
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content="", reasoning="x" * 900)):
            with self.assertRaises(delegate.DelegationError) as ctx:
                delegate.ask("anything")
        self.assertIn("empty content", str(ctx.exception))

    def test_the_error_says_where_the_budget_went(self) -> None:
        """Otherwise the caller cannot tell a refusal from a starved budget."""
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content="", reasoning="y" * 500,
                                                   completion_tokens=1200)):
            with self.assertRaises(delegate.DelegationError) as ctx:
                delegate.ask("anything")
        msg = str(ctx.exception)
        self.assertIn("1200", msg)
        self.assertIn("reasoning", msg)

    def test_a_budget_too_small_to_hold_reasoning_is_refused_up_front(self) -> None:
        """160 tokens looked sufficient and silently was not. Refusing early is
        cheaper than a call that returns nothing and still bills."""
        with self.assertRaises(delegate.DelegationError) as ctx:
            delegate.ask("anything", max_tokens=160)
        self.assertIn("reasoning is billed", str(ctx.exception))

    def test_the_floor_is_not_silently_clamped(self) -> None:
        """Clamping would honour the caller's intent while contradicting their
        instruction, which is how a limit stops being believed."""
        with mock.patch("urllib.request.urlopen", return_value=fake_response()):
            with self.assertRaises(delegate.DelegationError):
                delegate.ask("anything", max_tokens=delegate.MIN_TOKENS - 1)


class TestDefaults(DelegateCase):
    def test_reasoning_effort_defaults_to_low(self) -> None:
        """Measured: low, medium and high all answered correctly, and high cost
        3x and took 5x as long."""
        seen = {}

        def capture(req, timeout=None):
            seen.update(json.loads(req.data.decode()))
            return fake_response()

        with mock.patch("urllib.request.urlopen", side_effect=capture):
            delegate.ask("anything")
        self.assertEqual(seen["reasoning_effort"], "low")

    def test_the_default_model_is_the_measured_one(self) -> None:
        self.assertEqual(delegate.DEFAULT_MODEL, "openai/gpt-oss-120b")

    def test_a_system_prompt_is_sent_ahead_of_the_task(self) -> None:
        seen = {}

        def capture(req, timeout=None):
            seen.update(json.loads(req.data.decode()))
            return fake_response()

        with mock.patch("urllib.request.urlopen", side_effect=capture):
            delegate.ask("task", system="be terse")
        self.assertEqual(seen["messages"][0], {"role": "system", "content": "be terse"})
        self.assertEqual(seen["messages"][1]["content"], "task")


class TestFailuresAreNamed(DelegateCase):
    def test_a_transport_failure_names_the_model(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            with self.assertRaises(delegate.DelegationError) as ctx:
                delegate.ask("anything")
        self.assertIn(delegate.DEFAULT_MODEL, str(ctx.exception))

    def test_a_missing_key_explains_where_to_put_one(self) -> None:
        self._key.stop()
        try:
            with mock.patch.dict("os.environ", {}, clear=True), \
                 mock.patch.object(delegate, "KEY_FILES", ()):
                with self.assertRaises(delegate.DelegationError) as ctx:
                    delegate.ask("anything")
            self.assertIn("DEEPINFRA_API_KEY", str(ctx.exception))
        finally:
            self._key.start()


class TestLedger(DelegateCase):
    """Cost is reported so the saving can be checked rather than claimed."""

    def test_a_call_is_recorded(self) -> None:
        with mock.patch("urllib.request.urlopen", return_value=fake_response()):
            delegate.ask("anything")
        self.assertEqual(delegate.LEDGER.calls, 1)
        self.assertEqual(delegate.LEDGER.tokens_in, 1000)

    def test_cost_comes_from_the_provider_not_a_local_price_table(self) -> None:
        """A price this file kept in step with the catalogue would drift out of it."""
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(cost=0.000123)):
            delegate.ask("anything")
        self.assertAlmostEqual(delegate.LEDGER.cost_usd, 0.000123, places=9)

    def test_a_failed_call_still_records_what_it_spent(self) -> None:
        """A call that returned nothing was still billed; hiding it would
        understate the cost of delegating."""
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content="", completion_tokens=900)):
            with self.assertRaises(delegate.DelegationError):
                delegate.ask("anything")
        self.assertEqual(delegate.LEDGER.tokens_out, 900)

    def test_the_ledger_reads_as_a_sentence(self) -> None:
        with mock.patch("urllib.request.urlopen", return_value=fake_response()):
            delegate.ask("anything")
        self.assertIn("call(s)", str(delegate.LEDGER))


class TestAskJson(DelegateCase):
    def test_plain_json_parses(self) -> None:
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content='{"a": 1}')):
            self.assertEqual(delegate.ask_json("anything"), {"a": 1})

    def test_a_fenced_reply_is_tolerated(self) -> None:
        """Models fence JSON however firmly they are told not to."""
        fenced = '```json\n{"a": 2}\n```'
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content=fenced)):
            self.assertEqual(delegate.ask_json("anything"), {"a": 2})

    def test_unparseable_output_raises_with_the_text(self) -> None:
        with mock.patch("urllib.request.urlopen",
                        return_value=fake_response(content="not json at all")):
            with self.assertRaises(delegate.DelegationError) as ctx:
                delegate.ask_json("anything")
        self.assertIn("not json", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
