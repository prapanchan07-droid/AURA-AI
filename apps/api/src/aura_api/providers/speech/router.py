"""Streaming ASR provider router: language-aware selection, fallback and recovery.

``AsrRouter`` is itself a ``StreamingSpeechRecognitionProvider``, so the voice-session route and
the web client use it exactly like a single provider.

Selection is a transparent, configurable policy over *documented* capabilities and current
availability. It makes no accuracy claims: until benchmark results are supplied through a
preferences file (see ``load_language_preferences``), the order is the configured default order.

Recovery is best-effort and never silent:
* the router keeps the audio not yet covered by a final transcript (capped), and replays it to
  the next provider after a mid-session failure. Providers report no audio positions, so when a
  final arrives the boundary is taken to be the last pause in the buffered audio (signal level);
* if the new provider re-produces the last final (same words, three or more), it is dropped.
  Shorter repeats are delivered, because people really do say "no" twice;
* a ``StreamingProviderNotice`` tells the client which provider is serving, and whether the
  replay may be incomplete (``fallback_partial``);
* when every option is exhausted the session ends with ``StreamingProviderError``.

Logs contain provider names, reason codes and counts only: never keys, audio or transcripts.
"""

import asyncio
import json
import logging
import time
import unicodedata
from array import array
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from aura_api.providers.speech.capabilities import (
    INDIC_LANGUAGES,
    ProviderCapabilities,
    primary_language,
)
from aura_api.providers.speech.streaming import (
    StreamingProviderError,
    StreamingProviderNotice,
    StreamingRecognitionSession,
    StreamingSpeechRecognitionProvider,
    StreamingTranscriptEvent,
)

logger = logging.getLogger("aura_api.speech.router")

STRATEGIES = ("auto", "elevenlabs_preferred", "sarvam_preferred")
KNOWN_PROVIDERS = ("sarvam", "elevenlabs", "gemini")
#: Initial default order: Sarvam's realtime Indic support is documented. This is a starting
#: preference, not a ranking of accuracy, and is overridden by explicit settings or benchmarks.
DEFAULT_ORDER = ("sarvam", "elevenlabs", "gemini")

BYTES_PER_SECOND = 32_000  # PCM16 mono 16 kHz
_WINDOW_BYTES = BYTES_PER_SECOND // 10  # 100 ms analysis window
_MIN_PAUSE_BYTES = BYTES_PER_SECOND * 3 // 10  # 300 ms of quiet separates utterances
_SILENCE_FLOOR_RMS = 150.0
_SILENCE_PEAK_FRACTION = 0.15  # relative to the loudest buffered window, for noisy rooms
_MIN_DUPLICATE_WORDS = 3
_JOINERS = "‌‍"  # meaningful inside Indic words


@dataclass(frozen=True, slots=True)
class RoutingPolicy:
    strategy: str = "auto"
    primary: str | None = None
    fallback: str | None = None
    default_order: tuple[str, ...] = DEFAULT_ORDER
    #: Per primary-language ordering, normally produced from benchmark results. Empty by default.
    language_preferences: Mapping[str, tuple[str, ...]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {', '.join(STRATEGIES)}")
        for name in (self.primary, self.fallback, *self.default_order):
            if name is not None and name not in KNOWN_PROVIDERS:
                raise ValueError(f"unknown speech provider '{name}'")
        if self.language_preferences is None:
            object.__setattr__(self, "language_preferences", {})

    def order(self, language: str | None, available: Sequence[str]) -> tuple[list[str], str]:
        """Return provider names (best first) limited to ``available``, plus the basis used."""
        if self.primary or self.fallback:
            head: list[str] = [name for name in (self.primary, self.fallback) if name]
            basis = "explicit_primary" if self.primary else "explicit_fallback"
        elif self.strategy == "elevenlabs_preferred":
            head, basis = ["elevenlabs"], "strategy"
        elif self.strategy == "sarvam_preferred":
            head, basis = ["sarvam"], "strategy"
        elif language is not None and language in self.language_preferences:
            head, basis = list(self.language_preferences[language]), "language_preference"
        elif language is not None and language not in INDIC_LANGUAGES:
            head, basis = ["elevenlabs"], "non_indic_language"
        else:
            head, basis = [], "default_order"
        ordered: list[str] = []
        for name in (*head, *self.default_order, *available):
            if name in available and name not in ordered:
                ordered.append(name)
        return ordered, basis


def load_language_preferences(path: str) -> dict[str, tuple[str, ...]]:
    """Load benchmark-derived ordering: ``{"language_preferences": {"ta": ["sarvam", ...]}}``.

    Raises ``RuntimeError`` (never echoing file contents) when the file is unreadable or invalid.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        raw = data["language_preferences"]
        result: dict[str, tuple[str, ...]] = {}
        for language, names in raw.items():
            if not isinstance(language, str) or not isinstance(names, list):
                raise ValueError
            if any(name not in KNOWN_PROVIDERS for name in names):
                raise ValueError
            result[language.lower()] = tuple(names)
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("AURA_SPEECH_ROUTING_PREFERENCES_FILE is not a valid preferences file") from None


@dataclass(frozen=True, slots=True)
class Candidate:
    name: str
    provider: StreamingSpeechRecognitionProvider
    capabilities: ProviderCapabilities


class _Health:
    __slots__ = ("failures", "open_until")

    def __init__(self) -> None:
        self.failures = 0
        self.open_until = 0.0


def _normalize(text: str) -> str:
    """Case- and punctuation-insensitive form that keeps combining marks (Indic vowel signs)."""
    folded = unicodedata.normalize("NFC", text).casefold()
    kept = "".join(
        char if unicodedata.category(char)[0] in "LMN" or char in _JOINERS else " "
        for char in folded
    )
    return " ".join(kept.split())


def _levels(pcm: bytes) -> list[tuple[int, int, float]]:
    """``(offset, size, rms)`` for each window of little-endian PCM16."""
    levels: list[tuple[int, int, float]] = []
    for offset in range(0, len(pcm) - 1, _WINDOW_BYTES):
        window = pcm[offset : offset + _WINDOW_BYTES]
        samples = array("h", window[: len(window) // 2 * 2])
        rms = (sum(value * value for value in samples) / len(samples)) ** 0.5 if samples else 0.0
        levels.append((offset, len(window), rms))
    return levels


class AsrRouter:
    provider_name = "router"

    def __init__(
        self,
        candidates: Sequence[Candidate],
        policy: RoutingPolicy | None = None,
        *,
        max_failovers: int = 3,
        connect_attempts: int = 2,
        backoff_base_seconds: float = 0.25,
        backoff_cap_seconds: float = 2.0,
        breaker_threshold: int = 3,
        breaker_cooldown_seconds: float = 30.0,
        replay_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not candidates:
            raise ValueError("at least one speech provider is required")
        self._candidates = {c.name: c for c in candidates}
        self.policy = policy or RoutingPolicy()
        self.max_failovers = max_failovers
        self.connect_attempts = max(1, connect_attempts)
        self.backoff_base_seconds = backoff_base_seconds
        self.backoff_cap_seconds = backoff_cap_seconds
        self.breaker_threshold = max(1, breaker_threshold)
        self.breaker_cooldown_seconds = breaker_cooldown_seconds
        self.replay_bytes = int(replay_seconds * BYTES_PER_SECOND)
        self._clock = clock
        self._sleep = sleep
        self._health = {name: _Health() for name in self._candidates}

    # --- selection -----------------------------------------------------------------------

    def candidate_order(self, locale: str | None) -> tuple[list[Candidate], str]:
        """Eligible candidates (documented support + adapter agreement), best first."""
        language = primary_language(locale)
        eligible = [
            name
            for name, c in self._candidates.items()
            if c.capabilities.documents(language) and c.provider.supports_locale(locale)
        ]
        names, basis = self.policy.order(language, eligible)
        return [self._candidates[name] for name in names], basis

    def supports_locale(self, locale: str | None) -> bool:
        return bool(self.candidate_order(locale)[0])

    def describe(self) -> dict[str, object]:
        """Names only, for the status endpoint (no keys, no settings values)."""
        order, basis = self.candidate_order(None)
        now = self._clock()
        return {
            "strategy": self.policy.strategy,
            "basis": basis,
            "order": [c.name for c in order],
            "unhealthy": [n for n, h in self._health.items() if h.open_until > now],
        }

    # --- health --------------------------------------------------------------------------

    def _available(self, name: str) -> bool:
        return self._health[name].open_until <= self._clock()

    def record_failure(self, name: str) -> None:
        health = self._health[name]
        health.failures += 1
        if health.failures >= self.breaker_threshold:
            health.open_until = self._clock() + self.breaker_cooldown_seconds
            logger.warning("ASR provider %s marked unavailable for %.0fs", name,
                           self.breaker_cooldown_seconds)

    def record_success(self, name: str) -> None:
        health = self._health[name]
        health.failures = 0
        health.open_until = 0.0

    def backoff_seconds(self, attempt: int) -> float:
        return min(self.backoff_base_seconds * (2 ** max(attempt, 0)), self.backoff_cap_seconds)

    # --- sessions ------------------------------------------------------------------------

    async def open_session(
        self, locale: str | None, preferred: str | None = None
    ) -> "RoutedSession":
        order, basis = self.candidate_order(locale)
        if not order:
            raise StreamingProviderError("No speech provider supports this language")
        # A user preference only reorders eligible providers; unknown names are ignored.
        if preferred and any(c.name == preferred for c in order):
            order = sorted(order, key=lambda c: c.name != preferred)
            basis = "user_preference"
        session = RoutedSession(self, locale, order)
        await session.connect_initial(basis)
        return session


class RoutedSession:
    def __init__(self, router: AsrRouter, locale: str | None, order: list[Candidate]) -> None:
        self._router = router
        self._locale = locale
        self._order = order
        self._inner: StreamingRecognitionSession | None = None
        self._active: Candidate | None = None
        self._lock = asyncio.Lock()
        self._buffer: deque[tuple[int, bytes]] = deque()
        self._buffer_bytes = 0
        self._truncated = False
        self._seq = 0
        self._sent_seq = 0
        self._audio_ended = False
        self._closed = False
        self._failed = False
        self._failovers = 0
        self._last_final = ""
        self._dedup_armed = False
        self._first_event_seen = False
        self.route_log: list[tuple[str, str]] = []  # (provider, reason): names/codes only

    # --- connecting ----------------------------------------------------------------------

    async def _open_one(self, candidate: Candidate, replay: bool) -> StreamingRecognitionSession:
        inner = await candidate.provider.open_session(self._locale)
        try:
            if replay:
                for seq, pcm in list(self._buffer):
                    await inner.send_audio(pcm)
                    self._sent_seq = max(self._sent_seq, seq)
                if self._audio_ended:
                    await inner.end_audio()
        except BaseException:
            await inner.close()
            raise
        return inner

    async def _connect(
        self, candidates: list[Candidate], replay: bool, first_reason: str
    ) -> Candidate:
        """Try candidates in order, with bounded retries and exponential backoff."""
        router = self._router
        for candidate in candidates:
            if not router._available(candidate.name):
                self.route_log.append((candidate.name, "skipped_unhealthy"))
                continue
            for attempt in range(router.connect_attempts):
                if attempt > 0:  # retry of the same provider: exponential, capped backoff
                    await router._sleep(router.backoff_seconds(attempt - 1))
                try:
                    self._inner = await self._open_one(candidate, replay)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    router.record_failure(candidate.name)
                    self.route_log.append((candidate.name, "connect_failed"))
                    logger.warning(
                        "ASR connect failed: provider=%s attempt=%d error=%s",
                        candidate.name, attempt + 1, type(error).__name__,
                    )
                    if not router._available(candidate.name):
                        break  # breaker opened mid-way; move on
                    continue
                self._active = candidate
                reason = first_reason if len(self.route_log) == 0 else "fallback_after_failure"
                self.route_log.append((candidate.name, reason))
                logger.info(
                    "ASR route: language=%s chosen=%s reason=%s",
                    primary_language(self._locale) or "auto", candidate.name, reason,
                )
                return candidate
        raise StreamingProviderError("No speech provider is available")

    async def connect_initial(self, basis: str) -> None:
        async with self._lock:
            await self._connect(self._order, replay=False, first_reason=basis)

    # --- protocol ------------------------------------------------------------------------

    async def send_audio(self, pcm: bytes) -> None:
        self._seq += 1
        seq = self._seq
        self._buffer.append((seq, pcm))
        self._buffer_bytes += len(pcm)
        while self._buffer_bytes > self._router.replay_bytes and len(self._buffer) > 1:
            _, dropped = self._buffer.popleft()
            self._buffer_bytes -= len(dropped)
            self._truncated = True
        async with self._lock:
            if self._inner is None or self._failed or seq <= self._sent_seq:
                return
            try:
                await self._inner.send_audio(pcm)
                self._sent_seq = seq
            except Exception:
                await self._mark_failed()

    async def end_audio(self) -> None:
        self._audio_ended = True
        async with self._lock:
            if self._inner is None or self._failed:
                return
            try:
                await self._inner.end_audio()
            except Exception:
                await self._mark_failed()

    async def _mark_failed(self) -> None:
        """A send failed: stop the inner session so ``events`` notices and recovers."""
        self._failed = True
        inner = self._inner
        if inner is not None:
            await inner.close()

    async def events(self) -> AsyncIterator[StreamingTranscriptEvent | StreamingProviderNotice]:
        assert self._active is not None
        yield StreamingProviderNotice(self._active.name, "selected")
        while True:
            inner = self._inner
            assert inner is not None and self._active is not None
            failed = False
            try:
                async for event in inner.events():
                    if not self._first_event_seen:
                        self._first_event_seen = True
                        self._router.record_success(self._active.name)
                    out = self._filter(event)
                    if out is not None:
                        yield out
            except asyncio.CancelledError:
                raise
            except Exception:
                failed = True
            if self._closed:
                return
            if self._audio_ended and not failed and not self._failed:
                self._router.record_success(self._active.name)
                return
            yield await self._recover()

    async def _recover(self) -> StreamingProviderNotice:
        router = self._router
        async with self._lock:
            previous = self._active
            assert previous is not None
            self._failed = False
            self._failovers += 1
            router.record_failure(previous.name)
            if self._inner is not None:
                await self._inner.close()
            if self._failovers > router.max_failovers:
                logger.warning("ASR recovery limit reached after %d failovers", self._failovers - 1)
                raise StreamingProviderError("Speech recognition failed repeatedly")
            # Other providers first; the failed one only as a last resort, after backoff.
            others = [c for c in self._order if c.name != previous.name]
            order = others + [previous]
            await router._sleep(router.backoff_seconds(self._failovers - 1))
            partial = self._truncated
            replaying = bool(self._buffer)
            try:
                await self._connect(order, replay=True, first_reason="fallback_after_failure")
            except StreamingProviderError:
                logger.warning("ASR recovery failed: no provider accepted the session")
                raise
            self._first_event_seen = False
            self._dedup_armed = replaying and bool(self._last_final)
            # _truncated stays set until a final: another failover would be just as incomplete.
            assert self._active is not None
            reason = "fallback_partial" if partial else "fallback"
            logger.warning(
                "ASR failover: from=%s to=%s reason=%s failovers=%d",
                previous.name, self._active.name, reason, self._failovers,
            )
            return StreamingProviderNotice(self._active.name, reason, previous.name)

    # --- duplicate protection ------------------------------------------------------------

    def _is_duplicate(self, text: str, *, preview: bool = False) -> bool:
        """Whole-word match against the last final; a preview may match its opening words."""
        words = _normalize(text).split()
        if not words:
            return True
        if len(words) < _MIN_DUPLICATE_WORDS:
            return False
        last = self._last_final.split()
        return words == (last[: len(words)] if preview else last)

    def _filter(self, event: StreamingTranscriptEvent) -> StreamingTranscriptEvent | None:
        if event.kind == "interim":
            if self._dedup_armed and self._is_duplicate(event.text, preview=True):
                return None  # stale preview of speech that was already finalized
            return event
        duplicate = self._dedup_armed and self._is_duplicate(event.text)
        self._dedup_armed = False  # only the first final after a replay can be a repeat
        self._discard_finalized_audio()
        if duplicate:
            logger.info("ASR duplicate final dropped after failover")
            return None
        self._last_final = _normalize(event.text)
        return event

    def _discard_finalized_audio(self) -> None:
        """Drop audio covered by a final, keeping speech that started after the last pause."""
        windows = [
            (index, offset, size, rms)
            for index, (_, pcm) in enumerate(self._buffer)
            for offset, size, rms in _levels(pcm)
        ]
        peak = max((w[3] for w in windows), default=0.0)
        threshold = max(_SILENCE_FLOOR_RMS, peak * _SILENCE_PEAK_FRACTION)
        voiced = [w[3] > threshold for w in windows]
        quiet = 0
        after_pause: int | None = None
        for position, window in enumerate(windows):
            quiet = 0 if voiced[position] else quiet + window[2]
            if quiet >= _MIN_PAUSE_BYTES:
                after_pause = position + 1
        onset = None
        if after_pause is not None:
            onset = next((i for i in range(after_pause, len(windows)) if voiced[i]), None)
        # Speech with no pause: the boundary is unknown, so a later replay may miss words.
        self._truncated = after_pause is None and any(voiced)
        if onset is None:
            self._buffer.clear()
            self._buffer_bytes = 0
            return
        index, offset = windows[onset - 1][:2]  # keep one quiet window as lead-in
        for _ in range(index):
            self._buffer.popleft()
        seq, pcm = self._buffer[0]
        self._buffer[0] = (seq, pcm[offset:])
        self._buffer_bytes = sum(len(chunk) for _, chunk in self._buffer)

    async def close(self) -> None:
        self._closed = True
        inner = self._inner
        if inner is not None:
            await inner.close()
