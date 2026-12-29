"""FFmpeg-based Windows screen recorder with optional WASAPI system & mic audio."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PyQt5.QtCore import QObject, pyqtSignal

from audio_capture import DualAudioCapture


@dataclass
class RecordRegion:
    """Physical screen pixel region for FFmpeg gdigrab."""

    x: int
    y: int
    width: int
    height: int

    def normalized_even(self) -> "RecordRegion":
        """Ensure width and height are even and >= 2 (required by yuv420p)."""
        w = max(2, self.width - (self.width % 2))
        h = max(2, self.height - (self.height % 2))
        return RecordRegion(x=self.x, y=self.y, width=w, height=h)


class ScreenRecorder(QObject):
    """Manages an FFmpeg screen recording subprocess plus optional WASAPI audio capture."""

    started = pyqtSignal(str)
    stopped = pyqtSignal(str)
    error = pyqtSignal(str)
    warning = pyqtSignal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._process: Optional[subprocess.Popen] = None
        self._output_path: Optional[str] = None
        self._stopping = False
        self._lock = threading.Lock()
        self._audio_capture: Optional[DualAudioCapture] = None
        self._captured_wavs: Optional[List[str]] = None
        self._audio_stopped_event = threading.Event()

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @staticmethod
    def find_ffmpeg() -> Optional[str]:
        candidates = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "ffmpeg.exe"))
        if getattr(sys, "frozen", False):
            candidates.append(os.path.join(os.path.dirname(sys.executable), "ffmpeg.exe"))
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg.exe"))
        for path in candidates:
            if os.path.isfile(path):
                return path
        return shutil.which("ffmpeg")

    @staticmethod
    def _creation_flags() -> int:
        return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    def start(
        self,
        output_path: str,
        fps: int = 30,
        region: Optional[RecordRegion] = None,
        record_system_audio: bool = False,
        record_mic_audio: bool = False,
        system_device_index: Optional[int] = None,
        mic_device_index: Optional[int] = None,
    ) -> None:
        """Start recording the desktop or a region, optionally with system & mic audio."""
        if self.is_recording:
            self.error.emit("当前正在录制中。")
            return

        ffmpeg_bin = self.find_ffmpeg()
        if not ffmpeg_bin:
            self.error.emit("未找到 ffmpeg，请先安装并加入系统 PATH。")
            return

        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

        want_audio = record_system_audio or record_mic_audio
        temp_dir: Optional[str] = None
        audio_cap: Optional[DualAudioCapture] = None
        video_target = output_path

        anchor_time = time.perf_counter()
        if want_audio:
            temp_dir = tempfile.mkdtemp(prefix="qc_rec_")
            video_target = os.path.join(temp_dir, "video.mp4")
            audio_cap = DualAudioCapture()
            sys_ok, mic_ok = audio_cap.start(
                temp_dir=temp_dir,
                record_system=record_system_audio,
                record_mic=record_mic_audio,
                system_device_index=system_device_index,
                mic_device_index=mic_device_index,
                anchor_time=anchor_time,
            )
            if audio_cap.warnings:
                self.warning.emit("；".join(audio_cap.warnings))
            if not sys_ok and not mic_ok:
                # Fall back to direct video recording if no audio track started
                shutil.rmtree(temp_dir, ignore_errors=True)
                temp_dir = None
                audio_cap = None
                video_target = output_path

        cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "gdigrab",
            "-framerate",
            str(fps),
            "-draw_mouse",
            "1",
        ]

        if region is not None:
            even = region.normalized_even()
            cmd.extend(
                [
                    "-offset_x",
                    str(even.x),
                    "-offset_y",
                    str(even.y),
                    "-video_size",
                    f"{even.width}x{even.height}",
                ]
            )

        cmd.extend(
            [
                "-i",
                "desktop",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                video_target,
            ]
        )

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=self._creation_flags(),
            )
        except Exception as exc:
            if audio_cap is not None:
                audio_cap.stop()
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            self.error.emit(f"启动录屏失败：{exc}")
            return

        with self._lock:
            self._process = proc
            self._output_path = output_path
            self._stopping = False
            self._audio_capture = audio_cap
            self._captured_wavs = None
            self._audio_stopped_event.clear()

        self.started.emit(output_path)

        watcher = threading.Thread(
            target=self._watch_process,
            args=(proc, ffmpeg_bin, video_target, output_path, temp_dir),
            daemon=True,
        )
        watcher.start()

    def stop(self) -> None:
        """Gracefully stop FFmpeg and audio capture so tracks stay synchronized."""
        with self._lock:
            proc = self._process
            audio_cap = self._audio_capture
            if proc is None:
                return
            self._stopping = True

        stopper = threading.Thread(
            target=self._stop_worker,
            args=(proc, audio_cap),
            daemon=True,
        )
        stopper.start()

    def _stop_worker(
        self,
        proc: subprocess.Popen,
        audio_cap: Optional[DualAudioCapture],
    ) -> None:
        # Stop FFmpeg and audio together so their end timestamps match closely
        if proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write(b"q\n")
                proc.stdin.flush()
            except OSError:
                pass

        if audio_cap is not None:
            wavs = audio_cap.stop()
            with self._lock:
                self._captured_wavs = wavs
                self._audio_capture = None
            self._audio_stopped_event.set()
        else:
            self._audio_stopped_event.set()

        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            pass

    def _mux_audio_video(
        self,
        ffmpeg_bin: str,
        video_path: str,
        wav_files: List[str],
        output_path: str,
    ) -> Tuple[bool, str]:
        if not wav_files:
            shutil.move(video_path, output_path)
            return True, ""

        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-i", video_path]
        for wav in wav_files:
            cmd.extend(["-i", wav])

        if len(wav_files) == 1:
            cmd.extend(
                [
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-movflags",
                    "+faststart",
                    "-shortest",
                    output_path,
                ]
            )
        else:
            filter_complex = (
                "[1:a]aresample=48000,aformat=channel_layouts=stereo[a1];"
                "[2:a]aresample=48000,aformat=channel_layouts=stereo[a2];"
                "[a1][a2]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                "alimiter=limit=0.95[aout]"
            )
            cmd.extend(
                [
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "0:v:0",
                    "-map",
                    "[aout]",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-movflags",
                    "+faststart",
                    "-shortest",
                    output_path,
                ]
            )

        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=self._creation_flags(),
        )
        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return True, ""
        err_msg = res.stderr.decode("utf-8", errors="ignore").strip()
        return False, err_msg

    def _watch_process(
        self,
        proc: subprocess.Popen,
        ffmpeg_bin: str,
        video_target: str,
        output_path: str,
        temp_dir: Optional[str],
    ) -> None:
        stderr_data = b""
        try:
            if proc.stderr is not None:
                stderr_data = proc.stderr.read()
            retcode = proc.wait()
        except Exception as exc:
            with self._lock:
                self._process = None
                audio_cap = self._audio_capture
                self._audio_capture = None
            if audio_cap is not None:
                audio_cap.stop()
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            self.error.emit(f"录屏进程异常：{exc}")
            return

        # Ensure audio capture has stopped before muxing
        with self._lock:
            was_stopping = self._stopping
            audio_cap = self._audio_capture
            if audio_cap is not None:
                self._audio_capture = None

        if audio_cap is not None:
            wavs = audio_cap.stop()
            with self._lock:
                self._captured_wavs = wavs
            self._audio_stopped_event.set()
        elif temp_dir is not None:
            self._audio_stopped_event.wait(timeout=5)

        with self._lock:
            wav_files = list(self._captured_wavs or [])
            self._captured_wavs = None
            self._process = None
            self._stopping = False

        try:
            if was_stopping or retcode == 0:
                if not (os.path.exists(video_target) and os.path.getsize(video_target) > 0):
                    err_text = stderr_data.decode("utf-8", errors="ignore").strip()
                    self.error.emit(f"录屏文件未生成。{err_text}")
                    return

                if temp_dir is not None:
                    ok, mux_err = self._mux_audio_video(ffmpeg_bin, video_target, wav_files, output_path)
                    if ok:
                        self.stopped.emit(output_path)
                    else:
                        # Fall back to saving video-only rather than losing the recording
                        try:
                            shutil.move(video_target, output_path)
                            self.warning.emit(f"音轨合并失败，已保留纯视频：{mux_err}")
                            self.stopped.emit(output_path)
                        except Exception:
                            self.error.emit(f"音视频合并失败：{mux_err or '未知错误'}")
                else:
                    self.stopped.emit(output_path)
            else:
                err_text = stderr_data.decode("utf-8", errors="ignore").strip()
                self.error.emit(f"FFmpeg 异常退出（代码 {retcode}）：{err_text or '未知错误'}")
        finally:
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
