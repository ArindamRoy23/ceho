"""Pipecat construction and per-source lifecycle for one direct audio source.

The run accepts ordered 16 kHz 16-bit mono PCM and emits final transcript
candidates. Interim text stays on the run. This module does not write the
database, publish events, or produce talkback audio.

The processors in front of the candidate sink are injected. The live path
uses Deepgram speech-to-text. Speaker numbers on a final are split only when
the direct-source config names Deepgram. There is no voice activity detector,
language model, or speech synthesizer.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ceho.hot.config import (
    DIRECT_SOURCE_PIPELINE,
    ConfigurationError,
    DirectSourcePipelineConfig,
)
from ceho.logging import get_logger

logger = get_logger(__name__)


class PipelineRunError(RuntimeError):
    """Raised when a pipeline run is used outside its lifecycle."""


class DirectSourceRecorder(Protocol):
    """PCM sink for one direct source. The run does not import storage."""

    async def accept(self, pcm: bytes, *, timestamp_ms: int) -> None:
        """Queue one chunk. Raise when recording must stop the source."""

    async def finish(self) -> None:
        """Flush the recording and persist its terminal state."""


class RunState(Enum):
    """Lifecycle of one direct-source pipeline run."""

    IDLE = "idle"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class DirectSourceContext:
    """Session and voice a direct source is allowed to attribute.

    ``session_speaker_id`` is the expected session speaker for this source. It
    is not a platform user and it is not proof that nobody else used the microphone.
    """

    tenant_id: int
    session_id: int
    source_id: str
    session_speaker_id: int | None


@dataclass(frozen=True)
class TranscriptCandidate:
    """One final, non-empty transcript ready for a later persistence step."""

    context: DirectSourceContext
    text: str
    start_ms: int
    end_ms: int
    speaker_label: str | None = None

    def __post_init__(self) -> None:
        if not self.text or self.text != self.text.strip():
            raise ValueError("transcript text must be non-empty and stripped")
        if self.end_ms < self.start_ms:
            raise ValueError("end_ms must not precede start_ms")


@dataclass(frozen=True)
class PipelineFailure:
    """A provider or pipeline error observed while a run was active."""

    context: DirectSourceContext
    message: str
    fatal: bool


@dataclass(frozen=True)
class RunStopped:
    """The source closed and the pipeline run finished.

    Closing a run does not end the durable session. ``ends_session`` is
    therefore always false.
    """

    context: DirectSourceContext
    state: RunState

    @property
    def ends_session(self) -> bool:
        return False


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _field(obj: object, name: str) -> object:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _speaker_label(value: object) -> str | None:
    """Return a Deepgram speaker number as a session-speaker label."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():
            return str(int(value))
        return format(value, "g")
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            number = float(stripped)
        except ValueError:
            return None
        if not math.isfinite(number):
            return None
        if number.is_integer():
            return str(int(number))
        return format(number, "g")
    return None


def _words(result: object) -> list[object] | None:
    if result is None:
        return None
    channel = _field(result, "channel")
    alternatives = _field(channel, "alternatives") if channel is not None else None
    if not isinstance(alternatives, list) or not alternatives:
        return None
    words = _field(alternatives[0], "words")
    if not isinstance(words, list) or not words:
        return None
    return words


def _word_text(word: object) -> str:
    punctuated = _field(word, "punctuated_word")
    if isinstance(punctuated, str) and punctuated.strip():
        return punctuated.strip()
    raw = _field(word, "word")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


def _word_bounds(words: Sequence[object]) -> tuple[float, float] | None:
    start = _as_float(_field(words[0], "start"))
    end = _as_float(_field(words[-1], "end"))
    if start is None or end is None:
        return None
    return start, end


def _join_words(words: Sequence[object]) -> str:
    return " ".join(part for part in (_word_text(word) for word in words) if part).strip()


def _speaker_pieces(
    text: str, result: object
) -> list[tuple[str, str | None, tuple[float, float] | None]]:
    """Split one final where the Deepgram speaker number changes.

    A result with no speaker number stays one piece and keeps the provider
    text. One speaker number also keeps that text. A change of number keeps
    each piece's words and their speech interval.
    """
    stripped = text.strip()
    words = _words(result)
    if not words:
        if not stripped:
            return []
        return [(stripped, None, None)]
    labels = [_speaker_label(_field(word, "speaker")) for word in words]
    if all(label is None for label in labels):
        if not stripped:
            return []
        return [(stripped, None, None)]
    groups: list[tuple[str | None, list[object]]] = []
    for word, label in zip(words, labels, strict=True):
        if groups and groups[-1][0] == label:
            groups[-1][1].append(word)
        else:
            groups.append((label, [word]))
    if len(groups) == 1:
        label, group = groups[0]
        piece = stripped or _join_words(group)
        if not piece:
            return []
        return [(piece, label, _word_bounds(group))]
    pieces: list[tuple[str, str | None, tuple[float, float] | None]] = []
    for label, group in groups:
        piece = _join_words(group)
        if not piece:
            continue
        pieces.append((piece, label, _word_bounds(group)))
    return pieces


def _speech_bounds_seconds(result: object) -> tuple[float, float] | None:
    """Read a provider result's speech interval, in seconds from audio start."""
    if result is None:
        return None
    channel = _field(result, "channel")
    alternatives = _field(channel, "alternatives") if channel is not None else None
    words = None
    if isinstance(alternatives, list) and alternatives:
        words = _field(alternatives[0], "words")
    if isinstance(words, list) and words:
        start = _as_float(_field(words[0], "start"))
        end = _as_float(_field(words[-1], "end"))
        if start is not None and end is not None:
            return start, end
    start = _as_float(_field(result, "start"))
    duration = _as_float(_field(result, "duration"))
    if start is not None and duration is not None:
        return start, start + duration
    return None


class _FinalCandidateSink(FrameProcessor):
    """Turn final transcription frames into CEHO candidates.

    Interim frames update in-memory partial text and are not candidates.
    """

    def __init__(self, run: DirectSourceRun) -> None:
        super().__init__()
        self._run = run

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InterimTranscriptionFrame):
            self._run._note_partial(frame.text)
        elif isinstance(frame, TranscriptionFrame):
            self._run._note_final(frame)
        await self.push_frame(frame, direction)


class DirectSourceRun:
    """Start, feed, and stop one Pipecat task for a single direct source."""

    def __init__(
        self,
        context: DirectSourceContext,
        processors: Sequence[FrameProcessor],
        *,
        config: DirectSourcePipelineConfig = DIRECT_SOURCE_PIPELINE,
        recorder: DirectSourceRecorder | None = None,
    ) -> None:
        self._context = context
        self._config = config
        self._recorder = recorder
        self._processors = tuple(processors)
        self._state = RunState.IDLE
        self._accepting_candidates = True
        self._close_started = False
        self._cancel_sent = False
        self._failure_count = 0
        self._origin_ms: int | None = None
        self._partial_text = ""
        self._seen: set[tuple[int, int, str, str | None]] = set()
        self._candidates: list[TranscriptCandidate] = []
        self._failures: list[PipelineFailure] = []
        self._task: PipelineTask | None = None
        self._run_task: asyncio.Task[None] | None = None

    @property
    def context(self) -> DirectSourceContext:
        return self._context

    @property
    def state(self) -> RunState:
        return self._state

    @property
    def partial_text(self) -> str:
        """Latest interim hypothesis. This is not a final candidate."""
        return self._partial_text

    @property
    def candidates(self) -> tuple[TranscriptCandidate, ...]:
        return tuple(self._candidates)

    @property
    def failures(self) -> tuple[PipelineFailure, ...]:
        return tuple(self._failures)

    async def start(self, *, handle_signals: bool = False) -> None:
        """Construct the task and start supervising it.

        Signal handling stays off unless a standalone process owns the
        terminal. The hot server owns its own shutdown.
        """
        if self._state is not RunState.IDLE or self._close_started:
            logger.error(
                "pipeline run rejected",
                source_id=self._context.source_id,
                error="pipeline run cannot start",
            )
            raise PipelineRunError("pipeline run cannot start")
        pipeline = Pipeline([*self._processors, _FinalCandidateSink(self)])
        task = PipelineTask(
            pipeline,
            params=PipelineParams(
                audio_in_sample_rate=self._config.sample_rate,
                audio_out_sample_rate=self._config.sample_rate,
                enable_heartbeats=False,
                enable_metrics=False,
                enable_usage_metrics=False,
            ),
            cancel_on_idle_timeout=False,
            check_dangling_tasks=False,
            conversation_id=self._context.source_id,
            enable_rtvi=False,
            enable_tracing=False,
            enable_turn_tracking=False,
            idle_timeout_secs=None,
        )

        @task.event_handler("on_pipeline_error")
        async def on_pipeline_error(_task: object, frame: ErrorFrame) -> None:
            await self._on_provider_error(frame)

        self._task = task
        runner = PipelineRunner(handle_sigint=handle_signals, handle_sigterm=False)
        self._run_task = asyncio.create_task(
            runner.run(task),
            name=f"direct-source-{self._context.source_id}",
        )
        self._state = RunState.RUNNING
        logger.info(
            "pipeline run started",
            tenant_id=self._context.tenant_id,
            session_id=self._context.session_id,
            source_id=self._context.source_id,
        )

    async def push_audio(self, pcm: bytes, *, timestamp_ms: int) -> None:
        """Queue one contiguous chunk of 16 kHz 16-bit mono PCM.

        ``timestamp_ms`` is the session time of the first sample. The first
        chunk's timestamp is the origin for provider-relative speech intervals.
        """
        if self._state is not RunState.RUNNING or self._close_started or self._task is None:
            logger.error(
                "audio frame rejected",
                source_id=self._context.source_id,
                error="pipeline run is not accepting audio",
            )
            raise PipelineRunError("pipeline run is not accepting audio")
        if not pcm:
            return
        if len(pcm) % self._config.sample_width != 0:
            logger.error(
                "audio frame rejected",
                source_id=self._context.source_id,
                error="PCM length must cover whole samples",
            )
            raise PipelineRunError("PCM length must cover whole samples")
        if self._origin_ms is None:
            self._origin_ms = timestamp_ms
        if self._recorder is not None:
            try:
                await self._recorder.accept(pcm, timestamp_ms=timestamp_ms)
            except Exception as error:
                message = str(error) or "recording failed"
                self._record_fatal(message)
                if self._task is not None and not self._cancel_sent:
                    self._cancel_sent = True
                    await self._task.cancel(reason=message)
                raise PipelineRunError("recording failed") from error
        await self._task.queue_frame(
            InputAudioRawFrame(
                audio=pcm,
                sample_rate=self._config.sample_rate,
                num_channels=self._config.channels,
            )
        )
        logger.debug(
            "audio frame accepted",
            source_id=self._context.source_id,
            timestamp_ms=timestamp_ms,
            byte_count=len(pcm),
        )

    async def close(self) -> RunStopped:
        """Stop the run after queued audio has been processed.

        The durable session stays active. A run that already failed stays
        failed and is not reported as a clean stop.
        """
        if not self._close_started:
            self._close_started = True
            if self._recorder is not None:
                try:
                    await self._recorder.finish()
                except Exception as error:
                    self._record_fatal(str(error) or "recording failed")
            if self._state is RunState.RUNNING and self._task is not None:
                await self._task.stop_when_done()
            await self._finish_run_task()
            if self._state is RunState.RUNNING:
                self._state = RunState.STOPPED
            self._accepting_candidates = False
            if self._state is not RunState.IDLE:
                logger.info(
                    "pipeline run stopped",
                    tenant_id=self._context.tenant_id,
                    session_id=self._context.session_id,
                    source_id=self._context.source_id,
                    state=self._state.value,
                )
        else:
            await self._finish_run_task()
        return RunStopped(self._context, self._state)

    def _note_partial(self, text: str) -> None:
        if self._accepting_candidates:
            self._partial_text = text

    def _note_final(self, frame: TranscriptionFrame) -> None:
        if not self._accepting_candidates:
            return
        if self._config.stt_provider == "deepgram":
            pieces = _speaker_pieces(frame.text, frame.result)
        else:
            text = frame.text.strip()
            pieces = [(text, None, None)] if text else []
        if len(pieces) > 1:
            logger.debug(
                "final split",
                source_id=self._context.source_id,
                piece_count=len(pieces),
            )
        for text, speaker_label, bounds in pieces:
            start_ms, end_ms = self._interval_ms(frame.result, bounds)
            key = (start_ms, end_ms, text, speaker_label)
            if key in self._seen:
                continue
            self._seen.add(key)
            self._candidates.append(
                TranscriptCandidate(
                    self._context,
                    text,
                    start_ms,
                    end_ms,
                    speaker_label=speaker_label,
                )
            )

    def _interval_ms(
        self,
        result: object,
        bounds: tuple[float, float] | None = None,
    ) -> tuple[int, int]:
        origin = 0 if self._origin_ms is None else self._origin_ms
        if bounds is None:
            bounds = _speech_bounds_seconds(result)
        if bounds is None:
            return origin, origin
        start_ms = origin + int(bounds[0] * 1000)
        end_ms = origin + int(bounds[1] * 1000)
        if end_ms < start_ms:
            end_ms = start_ms
        return start_ms, end_ms

    async def _on_provider_error(self, frame: ErrorFrame) -> None:
        if self._state is RunState.FAILED:
            return
        message = frame.error.strip() if isinstance(frame.error, str) else ""
        if not message:
            message = "STT provider error"
        self._failure_count += 1
        fatal = bool(frame.fatal) or self._failure_count >= self._config.max_provider_failures
        if fatal:
            self._accepting_candidates = False
            self._state = RunState.FAILED
        self._failures.append(PipelineFailure(self._context, message, fatal))
        logger.warning(
            "stt provider error",
            source_id=self._context.source_id,
            error=message,
            fatal=fatal,
        )
        if fatal:
            logger.error(
                "pipeline run failed",
                source_id=self._context.source_id,
                error=message,
            )
        if fatal and self._task is not None and not self._cancel_sent:
            self._cancel_sent = True
            await self._task.cancel(reason=message)

    async def _finish_run_task(self) -> None:
        task = self._run_task
        if task is None:
            return
        try:
            await task
        except Exception as error:
            self._record_fatal(str(error) or "pipeline run failed")

    def _record_fatal(self, message: str) -> None:
        if self._state is RunState.FAILED:
            return
        self._accepting_candidates = False
        self._state = RunState.FAILED
        self._failures.append(PipelineFailure(self._context, message, True))
        logger.exception("pipeline run failed", source_id=self._context.source_id)


def deepgram_stt(
    api_key: str,
    *,
    config: DirectSourcePipelineConfig = DIRECT_SOURCE_PIPELINE,
) -> FrameProcessor:
    """Build the Deepgram speech-to-text processor for one direct source.

    The processor emits interim and final transcriptions. It does not speak
    and it does not call a language model. Diarization is on: each word can
    carry a speaker number, and the run splits a final where that number changes.
    """
    key = api_key.strip()
    if not key:
        raise ConfigurationError("DEEPGRAM_API_KEY must be configured")
    from pipecat.services.deepgram.stt import DeepgramSTTService

    class _DeepgramSTT(DeepgramSTTService):
        """Send the language tag's value. ``str()`` of the enum is its name."""

        def _build_connect_kwargs(self) -> dict[str, Any]:
            kwargs = super()._build_connect_kwargs()
            language = getattr(self._settings, "language", None)
            tag = getattr(language, "value", language)
            if isinstance(tag, str):
                kwargs["language"] = tag
            return kwargs

    return _DeepgramSTT(
        api_key=key,
        encoding="linear16",
        channels=config.channels,
        sample_rate=config.sample_rate,
        settings=DeepgramSTTService.Settings(
            language="en",
            interim_results=True,
            punctuate=True,
            diarize=True,
            endpointing=300,
            extra={"vad_events": False},
        ),
    )
