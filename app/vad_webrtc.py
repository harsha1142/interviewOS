"""
WebRTC VAD wrapper for livekit-agents.
Uses Google's WebRTC VAD (sub-1ms inference) instead of silero (~260ms).
"""

import time as _time
from typing import Optional

import webrtcvad
from livekit import rtc
from livekit.agents import vad as agent_vad


class WebRTCVADStream(agent_vad.VADStream):
    """Implements livekit-agents VADStream using webrtcvad."""

    def __init__(
        self,
        vad_instance: "WebRTCVAD",
        aggressiveness: int = 2,
        sample_rate: int = 16000,
        frame_ms: int = 20,
        speech_threshold: int = 2,   # consecutive speech frames to start
        silence_threshold: int = 12,  # consecutive silence frames to end (~240ms)
    ):
        super().__init__(vad_instance)
        self._wvad = webrtcvad.Vad(aggressiveness)
        self._sample_rate = sample_rate
        self._frame_ms = frame_ms
        self._frame_bytes = int(sample_rate * frame_ms / 1000) * 2  # 16-bit
        self._speech_threshold = speech_threshold
        self._silence_threshold = silence_threshold

        self._buffer = bytearray()
        self._is_speaking = False
        self._speech_count = 0
        self._silence_count = 0
        self._samples_index = 0
        self._speech_frames: list[rtc.AudioFrame] = []

    async def _main_task(self) -> None:
        async for input_frame in self._input_ch:
            if isinstance(input_frame, agent_vad.VADStream._FlushSentinel):
                continue

            # Accumulate raw PCM bytes
            raw = bytes(input_frame.data)
            self._buffer.extend(raw)
            self._samples_index += len(raw) // 2

            # Process complete 20ms chunks
            while len(self._buffer) >= self._frame_bytes:
                chunk = bytes(self._buffer[: self._frame_bytes])
                self._buffer = self._buffer[self._frame_bytes :]

                t0 = _time.perf_counter()
                try:
                    is_speech = self._wvad.is_speech(chunk, self._sample_rate)
                except Exception:
                    is_speech = False
                inf_dur = _time.perf_counter() - t0

                if is_speech:
                    self._speech_count += 1
                    self._silence_count = 0
                else:
                    self._silence_count += 1
                    self._speech_count = 0

                # Always emit INFERENCE_DONE for metrics
                self._event_ch.send_nowait(
                    agent_vad.VADEvent(
                        type=agent_vad.VADEventType.INFERENCE_DONE,
                        samples_index=self._samples_index,
                        timestamp=_time.time(),
                        speech_duration=0.0,
                        silence_duration=0.0,
                        frames=[input_frame],
                        probability=1.0 if is_speech else 0.0,
                        inference_duration=inf_dur,
                        speaking=self._is_speaking,
                    )
                )

                # State machine
                if not self._is_speaking and self._speech_count >= self._speech_threshold:
                    self._is_speaking = True
                    self._speech_frames = [input_frame]
                    self._event_ch.send_nowait(
                        agent_vad.VADEvent(
                            type=agent_vad.VADEventType.START_OF_SPEECH,
                            samples_index=self._samples_index,
                            timestamp=_time.time(),
                            speech_duration=0.0,
                            silence_duration=0.0,
                            frames=list(self._speech_frames),
                            probability=1.0,
                            speaking=True,
                        )
                    )

                elif self._is_speaking and self._silence_count >= self._silence_threshold:
                    speech_dur = len(self._speech_frames) * self._frame_ms / 1000
                    silence_dur = self._silence_count * self._frame_ms / 1000
                    self._is_speaking = False
                    self._event_ch.send_nowait(
                        agent_vad.VADEvent(
                            type=agent_vad.VADEventType.END_OF_SPEECH,
                            samples_index=self._samples_index,
                            timestamp=_time.time(),
                            speech_duration=speech_dur,
                            silence_duration=silence_dur,
                            frames=list(self._speech_frames),
                            probability=0.0,
                            speaking=False,
                        )
                    )
                    self._speech_frames = []

                elif self._is_speaking:
                    self._speech_frames.append(input_frame)


class WebRTCVAD(agent_vad.VAD):
    """livekit-agents VAD using Google's WebRTC VAD algorithm (< 1ms inference)."""

    def __init__(self, aggressiveness: int = 2, sample_rate: int = 16000):
        super().__init__(
            capabilities=agent_vad.VADCapabilities(update_interval=0.5)
        )
        self._aggressiveness = aggressiveness
        self._sample_rate = sample_rate

    def stream(self) -> WebRTCVADStream:
        return WebRTCVADStream(
            self,
            aggressiveness=self._aggressiveness,
            sample_rate=self._sample_rate,
        )
