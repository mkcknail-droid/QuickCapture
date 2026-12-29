"""Windows WASAPI audio capture for system loopback and microphone/headset input.

Uses PyAudioWPatch so system audio works on speakers, HDMI monitors, wired headsets,
USB headsets, and Bluetooth headphones without requiring Realtek Stereo Mix.
"""

from __future__ import annotations

import os
import threading
import time
import wave
from dataclasses import dataclass
from typing import List, Optional, Tuple

try:
    import pyaudiowpatch as pyaudio

    PYAUDIO_AVAILABLE = True
except Exception:
    pyaudio = None  # type: ignore[assignment]
    PYAUDIO_AVAILABLE = False


@dataclass
class AudioDeviceInfo:
    index: int
    name: str
    sample_rate: int
    channels: int
    is_loopback: bool


def list_audio_devices() -> Tuple[List[AudioDeviceInfo], List[AudioDeviceInfo]]:
    """Return (loopback_devices, input_mic_devices) for Windows WASAPI."""
    if not PYAUDIO_AVAILABLE:
        return [], []

    loopbacks: List[AudioDeviceInfo] = []
    mics: List[AudioDeviceInfo] = []
    try:
        with pyaudio.PyAudio() as p:
            wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            wasapi_idx = wasapi["index"]

            for lb in p.get_loopback_device_info_generator():
                ch = int(lb.get("maxInputChannels", 2)) or 2
                sr = int(lb.get("defaultSampleRate", 48000)) or 48000
                loopbacks.append(
                    AudioDeviceInfo(
                        index=int(lb["index"]),
                        name=str(lb["name"]),
                        sample_rate=sr,
                        channels=min(ch, 2),
                        is_loopback=True,
                    )
                )

            for i in range(p.get_device_count()):
                d = p.get_device_info_by_index(i)
                if (
                    d.get("hostApi") == wasapi_idx
                    and int(d.get("maxInputChannels", 0)) > 0
                    and not d.get("isLoopbackDevice", False)
                ):
                    ch = int(d["maxInputChannels"])
                    sr = int(d.get("defaultSampleRate", 48000)) or 48000
                    mics.append(
                        AudioDeviceInfo(
                            index=int(d["index"]),
                            name=str(d["name"]),
                            sample_rate=sr,
                            channels=min(ch, 2),
                            is_loopback=False,
                        )
                    )
    except Exception:
        return [], []

    return loopbacks, mics


def get_default_loopback_device(p) -> Optional[dict]:
    """Return the WASAPI loopback device matching the current default Windows output."""
    try:
        return p.get_default_wasapi_loopback()
    except Exception:
        try:
            for lb in p.get_loopback_device_info_generator():
                return lb
        except Exception:
            return None
    return None


def get_default_mic_device(p) -> Optional[dict]:
    """Return the WASAPI default input device (headset mic / system mic)."""
    try:
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        idx = int(wasapi.get("defaultInputDevice", -1))
        if idx >= 0:
            info = p.get_device_info_by_index(idx)
            if int(info.get("maxInputChannels", 0)) > 0:
                return info
    except Exception:
        pass
    try:
        return p.get_default_input_device_info()
    except Exception:
        return None


class _SingleTrackRecorder:
    """Captures one WASAPI stream into a wall-clock-aligned 16-bit PCM WAV file.

    Pads silence automatically whenever WASAPI loopback pauses during desktop silence,
    keeping the WAV track strictly synchronized with video capture duration.
    """

    SAMPLE_WIDTH = 2  # paInt16
    GAP_TOLERANCE_SEC = 0.08

    def __init__(
        self,
        pa_instance,
        device_info: dict,
        output_wav: str,
        anchor_time: float,
    ) -> None:
        self._pa = pa_instance
        self._device_info = device_info
        self.output_wav = output_wav
        self._anchor_time = anchor_time

        self._sample_rate = int(device_info.get("defaultSampleRate", 48000)) or 48000
        max_ch = int(device_info.get("maxInputChannels", 2))
        self._channels = max(1, min(max_ch, 2))
        self._frame_bytes = self._channels * self.SAMPLE_WIDTH

        self._lock = threading.Lock()
        self._written_frames = 0
        self._active = False
        self._wf: Optional[wave.Wave_write] = None
        self._stream = None
        self.error: Optional[str] = None

    def start(self) -> bool:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.output_wav)), exist_ok=True)
            wf = wave.open(self.output_wav, "wb")
            wf.setnchannels(self._channels)
            wf.setsampwidth(self.SAMPLE_WIDTH)
            wf.setframerate(self._sample_rate)
            self._wf = wf
            self._active = True

            frames_per_buffer = max(256, int(self._sample_rate * 0.02))
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=self._channels,
                rate=self._sample_rate,
                frames_per_buffer=frames_per_buffer,
                input=True,
                input_device_index=int(self._device_info["index"]),
                stream_callback=self._callback,
            )
            self._stream.start_stream()
            return True
        except Exception as exc:
            self.error = str(exc)
            self._cleanup_handles()
            return False

    def _callback(self, in_data, frame_count, _time_info, _status):
        now = time.perf_counter()
        with self._lock:
            if not self._active or self._wf is None:
                return (None, pyaudio.paComplete)
            try:
                elapsed = max(0.0, now - self._anchor_time)
                expected_frames = int(elapsed * self._sample_rate)
                # Account for the chunk currently being delivered
                gap = (expected_frames - frame_count) - self._written_frames
                tolerance = int(self._sample_rate * self.GAP_TOLERANCE_SEC)
                if gap > tolerance:
                    self._write_silence(gap)
                self._wf.writeframes(in_data)
                self._written_frames += frame_count
            except Exception as exc:
                self.error = str(exc)
                return (None, pyaudio.paAbort)
        return (None, pyaudio.paContinue)

    def _write_silence(self, frame_count: int) -> None:
        if self._wf is None or frame_count <= 0:
            return
        chunk_frames = self._sample_rate  # 1 second chunks to cap memory usage
        zero_chunk = b"\x00" * (chunk_frames * self._frame_bytes)
        remaining = frame_count
        while remaining > 0:
            n = min(remaining, chunk_frames)
            if n == chunk_frames:
                self._wf.writeframes(zero_chunk)
            else:
                self._wf.writeframes(b"\x00" * (n * self._frame_bytes))
            self._written_frames += n
            remaining -= n

    def stop(self, end_time: Optional[float] = None) -> Optional[str]:
        stop_ts = end_time if end_time is not None else time.perf_counter()
        with self._lock:
            self._active = False
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None

        with self._lock:
            if self._wf is not None:
                try:
                    target_frames = int(max(0.0, stop_ts - self._anchor_time) * self._sample_rate)
                    trailing = target_frames - self._written_frames
                    if trailing > 0:
                        self._write_silence(trailing)
                except Exception:
                    pass
                try:
                    self._wf.close()
                except Exception:
                    pass
                self._wf = None

        if os.path.isfile(self.output_wav) and os.path.getsize(self.output_wav) > 44:
            return self.output_wav
        return None

    def _cleanup_handles(self) -> None:
        with self._lock:
            self._active = False
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._wf is not None:
            try:
                self._wf.close()
            except Exception:
                pass
            self._wf = None


class DualAudioCapture:
    """Manages simultaneous Windows system loopback + microphone/headset capture."""

    def __init__(self) -> None:
        self._pa = None
        self._sys_rec: Optional[_SingleTrackRecorder] = None
        self._mic_rec: Optional[_SingleTrackRecorder] = None
        self.warnings: List[str] = []

    def start(
        self,
        temp_dir: str,
        record_system: bool = False,
        record_mic: bool = False,
        system_device_index: Optional[int] = None,
        mic_device_index: Optional[int] = None,
        anchor_time: Optional[float] = None,
    ) -> Tuple[bool, bool]:
        """Start requested audio tracks. Returns (system_started, mic_started)."""
        self.warnings.clear()
        if not (record_system or record_mic):
            return (False, False)
        if not PYAUDIO_AVAILABLE:
            self.warnings.append("音频采集模块 PyAudioWPatch 未安装。")
            return (False, False)

        start_ts = anchor_time if anchor_time is not None else time.perf_counter()
        try:
            self._pa = pyaudio.PyAudio()
        except Exception as exc:
            self.warnings.append(f"初始化音频引擎失败：{exc}")
            return (False, False)

        sys_ok = False
        mic_ok = False

        if record_system:
            dev = None
            if system_device_index is not None:
                try:
                    dev = self._pa.get_device_info_by_index(system_device_index)
                except Exception:
                    dev = None
            if dev is None:
                dev = get_default_loopback_device(self._pa)

            if dev is not None:
                rec = _SingleTrackRecorder(
                    self._pa,
                    dev,
                    os.path.join(temp_dir, "sys_audio.wav"),
                    start_ts,
                )
                if rec.start():
                    self._sys_rec = rec
                    sys_ok = True
                else:
                    self.warnings.append(f"系统声音启动失败：{rec.error or '未知错误'}")
            else:
                self.warnings.append("未找到可用的系统声音回环设备。")

        if record_mic:
            dev = None
            if mic_device_index is not None:
                try:
                    dev = self._pa.get_device_info_by_index(mic_device_index)
                except Exception:
                    dev = None
            if dev is None:
                dev = get_default_mic_device(self._pa)

            if dev is not None:
                rec = _SingleTrackRecorder(
                    self._pa,
                    dev,
                    os.path.join(temp_dir, "mic_audio.wav"),
                    start_ts,
                )
                if rec.start():
                    self._mic_rec = rec
                    mic_ok = True
                else:
                    self.warnings.append(f"麦克风启动失败：{rec.error or '未知错误'}")
            else:
                self.warnings.append("未找到可用的麦克风/耳机输入设备。")

        if not sys_ok and not mic_ok:
            self._terminate_pa()

        return (sys_ok, mic_ok)

    def stop(self) -> List[str]:
        """Stop all active audio tracks and return paths to recorded WAV files."""
        end_ts = time.perf_counter()
        wav_files: List[str] = []

        if self._sys_rec is not None:
            path = self._sys_rec.stop(end_time=end_ts)
            if path:
                wav_files.append(path)
            self._sys_rec = None

        if self._mic_rec is not None:
            path = self._mic_rec.stop(end_time=end_ts)
            if path:
                wav_files.append(path)
            self._mic_rec = None

        self._terminate_pa()
        return wav_files

    def _terminate_pa(self) -> None:
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
