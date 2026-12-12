"""ASR router tests with fake providers (no network, no real sleeping)."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from aura_api.providers.speech.capabilities import (
    elevenlabs_capabilities,
    gemini_capabilities,
    primary_language,
    sarvam_capabilities,
)
from aura_api.providers.speech.router import (
    AsrRouter,
    Candidate,
    RoutingPolicy,
    load_language_preferences,
)
from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingProviderNotice,
    StreamingTranscriptEvent,
)

FRAME = b"\x01\x00" * 1600  # 100 ms


def ev(kind: str, text: str, locale: str | None = None) -> StreamingTranscriptEvent:
    return StreamingTranscriptEvent(kind, text, detected_locale=locale)  # type: ignore[arg-type]


class FakeInner:
    """A session driven by the test: push events/exceptions, or None to end the stream."""

    def __init__(self, name: str, auto_end: bool = True) -> None:
        self.name = name
        self.auto_end = auto_end
        self.audio: list[bytes] = []
        self.ended = False
        self.closed = False
        self.queue: asyncio.Queue = asyncio.Queue()
        self.fail_on_send = False

    async def send_audio(self, pcm: bytes) -> None:
        if self.fail_on_send:
            raise StreamingProviderError("send failed")
        self.audio.append(pcm)

    async def end_audio(self) -> None:
        self.ended = True
        if self.auto_end:
            self.queue.put_nowait(None)  # a real provider flushes, then ends the stream

    async def events(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    async def close(self) -> None:
        self.closed = True
        self.queue.put_nowait(None)


class FakeProvider:
    def __init__(self, name: str, supports: bool = True, fail_opens: int = 0) -> None:
        self.provider_name = name
        self.supports = supports
        self.fail_opens = fail_opens
        self.auto_end = True
        self.open_calls = 0
        self.inners: list[FakeInner] = []

    def supports_locale(self, locale):
        return self.supports

    async def open_session(self, locale):
        self.open_calls += 1
        if self.fail_opens > 0:
            self.fail_opens -= 1
            raise StreamingProviderError("cannot open")
        inner = FakeInner(self.provider_name, self.auto_end)
        self.inners.append(inner)
        return inner


class Harness:
    def __init__(self, names=("sarvam", "elevenlabs"), policy=None, **router_kwargs) -> None:
        self.providers = {name: FakeProvider(name) for name in names}
        caps = {
            "sarvam": sarvam_capabilities(),
            "elevenlabs": elevenlabs_capabilities(),
            "gemini": gemini_capabilities(),
        }
        self.sleeps: list[float] = []
        self.now = 1000.0

        async def fake_sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        router_kwargs.setdefault("sleep", fake_sleep)
        router_kwargs.setdefault("clock", lambda: self.now)
        self.router = AsrRouter(
            [Candidate(n, self.providers[n], caps[n]) for n in names], policy, **router_kwargs
        )


async def next_event(events, timeout: float = 2.0):
    return await asyncio.wait_for(anext(events), timeout)


class OrderingTests(unittest.TestCase):
    def names(self, harness: Harness, locale=None) -> list[str]:
        return [c.name for c in harness.router.candidate_order(locale)[0]]

    def test_auto_default_prefers_sarvam_then_elevenlabs(self) -> None:
        self.assertEqual(self.names(Harness()), ["sarvam", "elevenlabs"])

    def test_elevenlabs_preferred(self) -> None:
        h = Harness(policy=RoutingPolicy(strategy="elevenlabs_preferred"))
        self.assertEqual(self.names(h), ["elevenlabs", "sarvam"])

    def test_sarvam_preferred(self) -> None:
        h = Harness(policy=RoutingPolicy(strategy="sarvam_preferred"))
        self.assertEqual(self.names(h), ["sarvam", "elevenlabs"])

    def test_explicit_primary_and_fallback_override_the_strategy(self) -> None:
        h = Harness(
            ("sarvam", "elevenlabs", "gemini"),
            RoutingPolicy(strategy="sarvam_preferred", primary="gemini", fallback="elevenlabs"),
        )
        self.assertEqual(self.names(h), ["gemini", "elevenlabs", "sarvam"])

    def test_unconfigured_provider_is_never_selected(self) -> None:
        h = Harness(("elevenlabs",), RoutingPolicy(strategy="sarvam_preferred", primary="sarvam"))
        self.assertEqual(self.names(h), ["elevenlabs"])

    def test_language_preferences_from_benchmarks_apply_only_to_that_language(self) -> None:
        policy = RoutingPolicy(language_preferences={"kn": ("elevenlabs", "sarvam")})
        h = Harness(policy=policy)
        self.assertEqual(self.names(h, "kn-IN"), ["elevenlabs", "sarvam"])
        self.assertEqual(self.names(h, "ta-IN"), ["sarvam", "elevenlabs"])  # default policy
        self.assertEqual(self.names(h), ["sarvam", "elevenlabs"])  # auto-detect: language unknown

    def test_documented_language_support_gates_eligibility(self) -> None:
        h = Harness()
        for locale in ("en-US", "ta-IN", "te-IN", "kn-IN", "ml-IN", None):
            self.assertEqual(len(self.names(h, locale)), 2, locale)
        self.assertEqual(self.names(h, "tcy"), [])  # Tulu: documented by no provider
        self.assertFalse(h.router.supports_locale("tcy"))
        self.assertTrue(h.router.supports_locale(None))

    def test_adapter_veto_removes_a_provider(self) -> None:
        h = Harness()
        h.providers["sarvam"].supports = False
        self.assertEqual(self.names(h, "ta-IN"), ["elevenlabs"])

    def test_gemini_defers_to_its_adapter(self) -> None:
        h = Harness(("gemini",))
        self.assertEqual(self.names(h, "te-IN"), ["gemini"])
        h.providers["gemini"].supports = False  # e.g. Tamil is not in Gemini's table
        self.assertEqual(self.names(h, "ta-IN"), [])

    def test_registry_makes_no_verified_claims(self) -> None:
        for caps in (sarvam_capabilities(), elevenlabs_capabilities(), gemini_capabilities()):
            self.assertFalse(any(entry.verified for entry in caps.languages.values()))
        self.assertIsNone(elevenlabs_capabilities().languages["ta"].code_mixing)  # not claimed
        self.assertEqual(primary_language("ta-IN"), "ta")
        self.assertIsNone(primary_language("auto"))

    def test_policy_validation(self) -> None:
        with self.assertRaises(ValueError):
            RoutingPolicy(strategy="fastest")
        with self.assertRaises(ValueError):
            RoutingPolicy(primary="whisper")

    def test_preferences_file_loading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / "good.json"
            good.write_text(json.dumps({"language_preferences": {"TA": ["sarvam", "elevenlabs"]}}))
            self.assertEqual(load_language_preferences(str(good)), {"ta": ("sarvam", "elevenlabs")})
            for content in ("not json", json.dumps({"language_preferences": {"ta": ["nope"]}}),
                            json.dumps({"x": 1})):
                bad = Path(directory) / "bad.json"
                bad.write_text(content)
                with self.assertRaises(RuntimeError):
                    load_language_preferences(str(bad))
            with self.assertRaises(RuntimeError):
                load_language_preferences(str(Path(directory) / "missing.json"))


class ConnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_primary_is_used_and_selection_is_announced(self) -> None:
        h = Harness()
        session = await h.router.open_session(None)
        notice = await next_event(session.events())
        await session.close()
        self.assertEqual(notice, StreamingProviderNotice("sarvam", "selected"))
        self.assertEqual(h.providers["elevenlabs"].open_calls, 0)
        self.assertEqual(session.route_log, [("sarvam", "default_order")])

    async def test_primary_connect_failure_falls_back_with_a_recorded_reason(self) -> None:
        h = Harness()
        h.providers["sarvam"].fail_opens = 99
        session = await h.router.open_session("ta-IN")
        notice = await next_event(session.events())
        await session.close()
        self.assertEqual(notice.provider, "elevenlabs")
        self.assertIn(("sarvam", "connect_failed"), session.route_log)
        self.assertEqual(session.route_log[-1], ("elevenlabs", "fallback_after_failure"))

    async def test_retry_limit_and_exponential_backoff_between_retries(self) -> None:
        h = Harness(connect_attempts=3, backoff_base_seconds=0.25, backoff_cap_seconds=0.4,
                    breaker_threshold=99)
        h.providers["sarvam"].fail_opens = 99
        session = await h.router.open_session(None)
        await session.close()
        self.assertEqual(h.providers["sarvam"].open_calls, 3)  # bounded, not infinite
        self.assertEqual(h.sleeps, [0.25, 0.4])  # backoff grows and is capped; none between providers

    async def test_both_providers_unavailable_raises(self) -> None:
        h = Harness()
        for provider in h.providers.values():
            provider.fail_opens = 99
        with self.assertRaises(StreamingProviderError):
            await h.router.open_session(None)
        self.assertEqual(h.providers["sarvam"].open_calls, 2)
        self.assertEqual(h.providers["elevenlabs"].open_calls, 2)

    async def test_no_eligible_provider_raises(self) -> None:
        with self.assertRaises(StreamingProviderError):
            await Harness().router.open_session("tcy")

    async def test_circuit_breaker_skips_a_failing_provider_until_cooldown(self) -> None:
        h = Harness(breaker_threshold=2, breaker_cooldown_seconds=30)
        h.providers["sarvam"].fail_opens = 99
        first = await h.router.open_session(None)
        await first.close()
        calls = h.providers["sarvam"].open_calls
        second = await h.router.open_session(None)
        self.assertEqual(h.providers["sarvam"].open_calls, calls)  # skipped while unhealthy
        self.assertIn(("sarvam", "skipped_unhealthy"), second.route_log)
        await second.close()
        self.assertEqual(h.router.describe()["unhealthy"], ["sarvam"])
        h.now += 31  # cooldown passed
        h.providers["sarvam"].fail_opens = 0
        third = await h.router.open_session(None)
        self.assertEqual((await next_event(third.events())).provider, "sarvam")
        await third.close()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def _started(self, **kwargs):
        h = Harness(**kwargs)
        session = await h.router.open_session(None)
        events = session.events()
        await next_event(events)  # selected notice
        return h, session, events

    async def test_finals_pass_through_and_buffer_is_cleared_after_a_final(self) -> None:
        h, session, events = await self._started()
        for _ in range(3):
            await session.send_audio(FRAME)
        h.providers["sarvam"].inners[0].queue.put_nowait(ev("final", "hello there", "en-IN"))
        self.assertEqual((await next_event(events)).text, "hello there")
        # A later failure must not replay audio that was already finalized.
        await session.send_audio(FRAME)
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        notice = await next_event(events)
        self.assertEqual((notice.provider, notice.reason, notice.previous),
                         ("elevenlabs", "fallback", "sarvam"))
        self.assertEqual(h.providers["elevenlabs"].inners[0].audio, [FRAME])
        await session.close()

    async def test_mid_utterance_failure_replays_audio_to_the_next_provider(self) -> None:
        h, session, events = await self._started()
        sent = [bytes([i + 1, 0]) * 1600 for i in range(4)]
        for frame in sent:
            await session.send_audio(frame)
        old = h.providers["sarvam"].inners[0]
        old.queue.put_nowait(ev("interim", "what is the"))
        self.assertEqual((await next_event(events)).kind, "interim")
        old.queue.put_nowait(StreamingProviderError("connection lost"))
        notice = await next_event(events)
        self.assertEqual((notice.provider, notice.reason), ("elevenlabs", "fallback"))
        new = h.providers["elevenlabs"].inners[0]
        self.assertEqual(new.audio, sent)  # nothing lost, nothing sent twice
        await session.send_audio(FRAME)  # live audio continues on the new provider, in order
        self.assertEqual(new.audio, [*sent, FRAME])
        self.assertTrue(old.closed)
        new.queue.put_nowait(ev("final", "what is the weather", "en"))
        self.assertEqual((await next_event(events)).text, "what is the weather")
        await session.close()

    async def test_audio_sent_during_recovery_is_neither_lost_nor_duplicated(self) -> None:
        h = Harness()
        gate = asyncio.Event()
        original_sleep = h.router._sleep

        async def slow_sleep(seconds: float) -> None:
            await original_sleep(seconds)
            await gate.wait()

        h.router._sleep = slow_sleep
        session = await h.router.open_session(None)
        events = session.events()
        await next_event(events)
        await session.send_audio(b"\x01\x00" * 1600)
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        pending = asyncio.create_task(next_event(events))
        await asyncio.sleep(0.05)  # recovery is now blocked in its backoff
        late = b"\x02\x00" * 1600
        sender = asyncio.create_task(session.send_audio(late))
        await asyncio.sleep(0.05)
        gate.set()
        await pending
        await sender
        self.assertEqual(h.providers["elevenlabs"].inners[0].audio, [b"\x01\x00" * 1600, late])
        await session.close()

    async def test_replayed_duplicate_final_is_dropped_but_new_text_passes(self) -> None:
        h, session, events = await self._started()
        await session.send_audio(FRAME)
        old = h.providers["sarvam"].inners[0]
        old.queue.put_nowait(ev("final", "What is the weather today?", "en-IN"))
        self.assertEqual((await next_event(events)).kind, "final")
        await session.send_audio(FRAME)
        old.queue.put_nowait(StreamingProviderError("boom"))
        self.assertIsInstance(await next_event(events), StreamingProviderNotice)
        new = h.providers["elevenlabs"].inners[0]
        # The new provider re-produces finalized speech (different punctuation), then new speech.
        new.queue.put_nowait(ev("interim", "what is the weather"))
        new.queue.put_nowait(ev("final", "what is the weather today", "en"))
        new.queue.put_nowait(ev("final", "and tomorrow", "en"))
        out = await next_event(events)
        self.assertEqual((out.kind, out.text), ("final", "and tomorrow"))
        await session.close()

    async def test_distinct_indic_vowel_signs_are_not_deduplicated(self) -> None:
        pairs = (
            ("படி", "படு"),
            ("పడి", "పడు"),
            ("ಬಡಿ", "ಬಡು"),
            ("പടി", "പടു"),
        )
        for earlier, later in pairs:
            with self.subTest(earlier=earlier, later=later):
                h, session, events = await self._started()
                await session.send_audio(FRAME)
                old = h.providers["sarvam"].inners[0]
                old.queue.put_nowait(ev("final", earlier))
                self.assertEqual((await next_event(events)).text, earlier)
                await session.send_audio(FRAME)
                old.queue.put_nowait(StreamingProviderError("switch provider"))
                await next_event(events)  # fallback notice
                h.providers["elevenlabs"].inners[0].queue.put_nowait(ev("final", later))
                result = await next_event(events)
                self.assertEqual((result.kind, result.text), ("final", later))
                await session.close()

    async def test_short_word_is_not_dropped_as_a_substring(self) -> None:
        h, session, events = await self._started()
        await session.send_audio(FRAME)
        old = h.providers["sarvam"].inners[0]
        old.queue.put_nowait(ev("final", "nobody called"))
        self.assertEqual((await next_event(events)).text, "nobody called")
        await session.send_audio(FRAME)
        old.queue.put_nowait(StreamingProviderError("switch provider"))
        await next_event(events)  # fallback notice
        h.providers["elevenlabs"].inners[0].queue.put_nowait(ev("final", "no"))
        result = await next_event(events)
        self.assertEqual((result.kind, result.text), ("final", "no"))
        await session.close()

    async def test_stop_during_failure_still_ends_the_new_session(self) -> None:
        h, session, events = await self._started()
        h.providers["elevenlabs"].auto_end = False
        await session.send_audio(FRAME)
        # The provider fails while flushing after the user pressed stop.
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        await session.end_audio()
        self.assertIsInstance(await next_event(events), StreamingProviderNotice)
        new = h.providers["elevenlabs"].inners[0]
        self.assertTrue(new.ended)
        self.assertEqual(new.audio, [FRAME])
        new.queue.put_nowait(ev("final", "last words"))
        new.queue.put_nowait(None)  # the provider finishes flushing
        self.assertEqual((await next_event(events)).text, "last words")
        with self.assertRaises(StopAsyncIteration):
            await next_event(events)
        await session.close()

    async def test_send_failure_triggers_recovery(self) -> None:
        h, session, events = await self._started()
        h.providers["sarvam"].inners[0].fail_on_send = True
        await session.send_audio(FRAME)  # must not raise into the caller
        notice = await next_event(events)
        self.assertEqual((notice.provider, notice.reason), ("elevenlabs", "fallback"))
        self.assertEqual(h.providers["elevenlabs"].inners[0].audio, [FRAME])
        await session.close()

    async def test_truncated_replay_is_reported_as_partial(self) -> None:
        h, session, events = await self._started(replay_seconds=0.3)
        for i in range(6):  # 600 ms of unfinalized audio, only 300 ms can be kept
            await session.send_audio(bytes([i + 1, 0]) * 1600)
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        notice = await next_event(events)
        self.assertEqual(notice.reason, "fallback_partial")
        self.assertEqual(len(h.providers["elevenlabs"].inners[0].audio), 3)
        await session.close()

    async def test_failover_to_unhealthy_alternative_fails_clearly_not_silently(self) -> None:
        h, session, events = await self._started()
        h.providers["elevenlabs"].fail_opens = 99
        await session.send_audio(FRAME)
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        # No alternative can connect; the failed provider is retried last (it can reopen).
        notice = await next_event(events)
        self.assertEqual(notice.provider, "sarvam")
        self.assertEqual(h.providers["sarvam"].inners[1].audio, [FRAME])
        await session.close()

    async def test_all_providers_failing_ends_with_an_error(self) -> None:
        h, session, events = await self._started()
        await session.send_audio(FRAME)
        for provider in h.providers.values():
            provider.fail_opens = 99
        h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError("boom"))
        with self.assertRaises(StreamingProviderError):
            await next_event(events)
        await session.close()

    async def test_failover_limit_prevents_endless_switching(self) -> None:
        h, session, events = await self._started(max_failovers=2, breaker_threshold=99)
        failovers = 0
        with self.assertRaises(StreamingProviderError):
            while True:
                await session.send_audio(FRAME)
                inner = next(i for p in h.providers.values() for i in reversed(p.inners)
                             if not i.closed)
                inner.queue.put_nowait(StreamingProviderError("boom"))
                await next_event(events)
                failovers += 1
        self.assertEqual(failovers, 2)

    async def test_no_provider_detail_or_text_is_logged(self) -> None:
        h, session, events = await self._started()
        await session.send_audio(FRAME)
        secret = "sv-secret-key"
        with self.assertLogs("aura_api.speech.router", level="INFO") as logs:
            h.providers["sarvam"].inners[0].queue.put_nowait(
                ev("final", "private words " + secret))
            await next_event(events)
            h.providers["sarvam"].inners[0].queue.put_nowait(StreamingProviderError(secret))
            await next_event(events)
        joined = "\n".join(logs.output)
        self.assertNotIn(secret, joined)
        self.assertNotIn("private words", joined)
        self.assertIn("ASR failover: from=sarvam to=elevenlabs", joined)
        await session.close()

    async def test_session_stays_independent_of_reasoning(self) -> None:
        """The router only produces transcripts; chat/history live elsewhere (see route tests)."""
        h, session, events = await self._started()
        await session.close()
        self.assertTrue(h.providers["sarvam"].inners[0].closed)


if __name__ == "__main__":
    unittest.main()
