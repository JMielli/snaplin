"""GStreamer 1.0 MP4 screen recorder (X11 + Wayland PipeWire) + FFmpeg trim & Video-to-GIF."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from snaplin.models.frame import CaptureFrame, Rect

if TYPE_CHECKING:
    from snaplin.models.scene import Scene


def disable_unstable_vaapi_plugins() -> None:
    """Disable gstreamer1.0-vaapi / va plugins in-process to avoid Mesa/libva heap corruption in GTK4."""
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        reg = Gst.Registry.get()
        if reg is None:
            return
        for plugin_name in ("vaapi", "va"):
            for feat in reg.get_feature_list_by_plugin(plugin_name):
                feat.set_rank(Gst.Rank.NONE)
    except Exception:
        pass


@dataclass(frozen=True)
class RecordingSpec:
    output_path: Path
    backend: str = "x11"  # x11 | wayland
    region: Optional[Rect] = None
    fps: int = 30
    include_cursor: bool = True
    record_mic: bool = True
    pipewire_fd: Optional[int] = None
    pipewire_node_id: Optional[int] = None


def probe_gstreamer_element(name: str) -> bool:
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        return Gst.ElementFactory.find(name) is not None
    except Exception:
        return False


def select_video_encoder() -> str:
    if probe_gstreamer_element("x264enc"):
        enc = (
            "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=4000 ! "
            "video/x-h264,profile=constrained-baseline"
        )
        if probe_gstreamer_element("h264parse"):
            enc += " ! h264parse"
        return enc
    if probe_gstreamer_element("openh264enc"):
        return "openh264enc bitrate=4000000"
    if probe_gstreamer_element("avenc_mpeg4"):
        return "avenc_mpeg4 bitrate=4000000"
    raise RuntimeError(
        "Nenhum codificador H.264/MPEG4 GStreamer encontrado (instale gstreamer1.0-plugins-ugly ou libav)."
    )


def select_audio_encoder() -> Optional[str]:
    if probe_gstreamer_element("avenc_aac"):
        return "avenc_aac bitrate=128000 ! aacparse"
    if probe_gstreamer_element("voaacenc"):
        return "voaacenc bitrate=128000 ! aacparse"
    return None


def build_gst_pipeline_description(
    spec: RecordingSpec,
    *,
    include_audio: Optional[bool] = None,
    mic_muted: bool = False,
) -> str:
    """Build a reliable GStreamer launch pipeline string for X11 or Wayland PipeWire recording.

    Design details avoiding 0-byte MP4 files:
    - `do-timestamp=true` on live `ximagesrc` so timestamps align with live audio.
    - Explicit named sources (`vsrc`, `asrc`) so `stop()` can send EOS directly to each source.
    - Dedicated `queue` both before encoders and before `mux.` to prevent aggregator deadlocks.
    - Plain `mp4mux name=mux` (streams mdat directly to filesink, finalizes moov on EOS)
      instead of `faststart=true` which leaves filesink at 0 bytes on any interruption.
    """
    venc = select_video_encoder()
    fps = max(5, min(60, int(spec.fps)))
    want_audio = spec.record_mic if include_audio is None else include_audio

    if spec.backend == "wayland":
        if spec.pipewire_fd is None or spec.pipewire_node_id is None:
            raise ValueError("Wayland recording requires pipewire_fd and pipewire_node_id.")
        pw_fd = int(spec.pipewire_fd)
        pw_node = int(spec.pipewire_node_id)
        if pw_fd < 0 or pw_node < 0:
            raise ValueError("Wayland pipewire_fd and pipewire_node_id must be non-negative integers.")
        vsrc = f"pipewiresrc name=vsrc fd={pw_fd} path={pw_node} do-timestamp=true"
        video_branch = (
            f"{vsrc} ! videorate ! video/x-raw,framerate={fps}/1 ! "
            f"videoconvert ! video/x-raw,format=I420 ! queue ! {venc} ! queue ! mux."
        )
    else:
        cursor = "true" if spec.include_cursor else "false"
        parts = [f"ximagesrc name=vsrc use-damage=false do-timestamp=true show-pointer={cursor}"]
        if spec.region is not None and not spec.region.is_empty():
            r = spec.region.normalized()
            # Ensure even width/height >= 16 for YUV420 / H.264 compatibility
            w = max(16, r.width - (r.width % 2))
            h = max(16, r.height - (r.height % 2))
            parts.append(f"startx={r.x} starty={r.y} endx={r.x + w - 1} endy={r.y + h - 1}")
        vsrc = " ".join(parts)
        video_branch = (
            f"{vsrc} ! video/x-raw,framerate={fps}/1 ! "
            f"videoconvert ! video/x-raw,format=I420 ! queue ! {venc} ! queue ! mux."
        )

    audio_branch = ""
    if want_audio and probe_gstreamer_element("pulsesrc"):
        aenc = select_audio_encoder()
        if aenc:
            vol_stage = ""
            if probe_gstreamer_element("volume"):
                mute_val = "true" if mic_muted else "false"
                vol_stage = f"volume name=micvol mute={mute_val} ! "
            audio_branch = (
                f" pulsesrc name=asrc do-timestamp=true ! {vol_stage}audioconvert ! audioresample ! "
                f"audio/x-raw,rate=44100,channels=2 ! queue ! {aenc} ! queue ! mux."
            )

    return f"mp4mux name=mux ! filesink name=fsink {video_branch}{audio_branch}"


def _drain_bus_error(bus) -> Optional[str]:
    from gi.repository import Gst

    while True:
        msg = bus.pop_filtered(Gst.MessageType.ERROR)
        if msg is None:
            return None
        err, dbg = msg.parse_error()
        return f"{err.message} ({dbg})" if dbg else str(err.message)


class _InProcessRecorder:
    """In-process GStreamer screen recording session (executed inside the isolated worker process)."""

    def __init__(self, output_path: Path) -> None:
        self.output_path = output_path
        self._pipeline = None
        self._state = "idle"  # idle | recording | paused | stopped
        self.last_pipeline_desc: str = ""

    def try_start_pipeline(self, desc: str) -> Optional[str]:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        disable_unstable_vaapi_plugins()
        self.output_path.unlink(missing_ok=True)
        pipeline = Gst.parse_launch(desc)
        fsink = pipeline.get_by_name("fsink")
        if fsink is not None:
            fsink.set_property("location", str(self.output_path))
        bus = pipeline.get_bus()
        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            err = _drain_bus_error(bus) or "set_state(PLAYING) returned FAILURE"
            pipeline.set_state(Gst.State.NULL)
            pipeline.get_state(2 * Gst.SECOND)
            return err

        # Wait for live pipeline preroll/playing state (up to 3s) so broken mics/sources fail fast
        state_ret, _cur, _pend = pipeline.get_state(3 * Gst.SECOND)
        bus_err = _drain_bus_error(bus)
        if bus_err or state_ret == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            pipeline.get_state(2 * Gst.SECOND)
            return bus_err or f"Pipeline failed to enter PLAYING state ({state_ret.value_nick})"

        self._pipeline = pipeline
        self.last_pipeline_desc = desc
        self._state = "recording"
        return None

    def pause(self) -> None:
        if self._pipeline and self._state == "recording":
            from gi.repository import Gst

            self._pipeline.set_state(Gst.State.PAUSED)
            self._state = "paused"

    def resume(self) -> None:
        if self._pipeline and self._state == "paused":
            from gi.repository import Gst

            self._pipeline.set_state(Gst.State.PLAYING)
            self._state = "recording"

    def set_mic_muted(self, muted: bool) -> bool:
        if self._pipeline is None:
            return False
        el = self._pipeline.get_by_name("micvol")
        if el is None:
            return False
        el.set_property("mute", bool(muted))
        return True

    def stop(self, timeout_sec: float = 8.0) -> Path:
        if self._pipeline is None:
            return self.output_path
        from gi.repository import Gst

        bus = self._pipeline.get_bus()
        pre_err = _drain_bus_error(bus)
        if pre_err:
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline.get_state(2 * Gst.SECOND)
            self._pipeline = None
            self._state = "stopped"
            raise RuntimeError(f"Erro durante a gravação: {pre_err}")

        if self._state == "paused":
            self._pipeline.set_state(Gst.State.PLAYING)

        # Send EOS directly to live source elements so mp4mux finalizes moov atom cleanly
        sent_to_source = False
        for src_name in ("vsrc", "asrc"):
            el = self._pipeline.get_by_name(src_name)
            if el is not None:
                el.send_event(Gst.Event.new_eos())
                sent_to_source = True
        if not sent_to_source:
            self._pipeline.send_event(Gst.Event.new_eos())

        msg = bus.timed_pop_filtered(
            int(timeout_sec * Gst.SECOND),
            Gst.MessageType.EOS | Gst.MessageType.ERROR,
        )
        stop_err = None
        if msg is not None and msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            stop_err = f"{err.message} ({dbg})" if dbg else str(err.message)

        self._pipeline.set_state(Gst.State.NULL)
        self._pipeline.get_state(2 * Gst.SECOND)
        self._pipeline = None
        self._state = "stopped"

        if stop_err:
            raise RuntimeError(f"Erro ao finalizar gravação MP4: {stop_err}")

        out = self.output_path
        if not out.exists() or out.stat().st_size < 1024:
            sz = out.stat().st_size if out.exists() else 0
            raise RuntimeError(
                f"Arquivo MP4 gerado está vazio ({sz} bytes). Verifique se o display/região é válido."
            )
        return out


def _run_worker_main() -> int:
    """Run an isolated GStreamer recording subprocess controlled over JSON stdin/stdout."""
    try:
        os.umask(0o077)
    except OSError:
        pass
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    proto_out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)

    def send_reply(payload: dict) -> None:
        proto_out.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proto_out.flush()

    rec: Optional[_InProcessRecorder] = None
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as exc:
                send_reply({"ok": False, "error": f"Invalid worker command: {exc}"})
                continue

            cmd = req.get("cmd")
            if cmd == "start":
                out_path = Path(req["output_path"])
                descs = list(req.get("descs") or [])
                if not descs:
                    send_reply({"ok": False, "error": "No GStreamer pipeline description supplied."})
                    return 1
                rec = _InProcessRecorder(out_path)
                err0 = rec.try_start_pipeline(descs[0])
                if err0 and len(descs) > 1:
                    err1 = rec.try_start_pipeline(descs[1])
                    if err1:
                        send_reply(
                            {
                                "ok": False,
                                "error": f"Falha ao iniciar gravação (com áudio: {err0} | sem áudio: {err1})",
                            }
                        )
                        return 1
                    send_reply(
                        {
                            "ok": True,
                            "used_fallback": True,
                            "fallback_reason": err0,
                            "pipeline_desc": rec.last_pipeline_desc,
                        }
                    )
                elif err0:
                    send_reply({"ok": False, "error": f"Falha ao iniciar gravação GStreamer: {err0}"})
                    return 1
                else:
                    send_reply(
                        {
                            "ok": True,
                            "used_fallback": False,
                            "fallback_reason": None,
                            "pipeline_desc": rec.last_pipeline_desc,
                        }
                    )
            elif cmd == "pause":
                if rec is not None:
                    rec.pause()
                send_reply({"ok": True})
            elif cmd == "resume":
                if rec is not None:
                    rec.resume()
                send_reply({"ok": True})
            elif cmd == "set_mic_muted":
                muted = bool(req.get("muted", False))
                applied = rec.set_mic_muted(muted) if rec is not None else False
                send_reply({"ok": True, "muted": muted, "applied": applied})
            elif cmd == "stop":
                timeout_sec = float(req.get("timeout_sec", 8.0))
                if rec is None:
                    send_reply({"ok": False, "error": "Recorder not started."})
                    return 1
                try:
                    out = rec.stop(timeout_sec=timeout_sec)
                    send_reply({"ok": True, "path": str(out)})
                except Exception as exc:
                    send_reply({"ok": False, "error": str(exc)})
                return 0
            else:
                send_reply({"ok": False, "error": f"Unknown command: {cmd!r}"})
    finally:
        try:
            proto_out.flush()
        except Exception:
            pass
    return 0


class ScreenVideoRecorder:
    """Manages a live GStreamer screen recording session in a dedicated worker subprocess.

    Isolating GStreamer/X11/PulseAudio recording inside a child process guarantees that
    native encoder/driver heap allocations can never corrupt the GTK4 main process.
    """

    def __init__(self, spec: RecordingSpec, *, custom_pipeline_desc: Optional[str] = None) -> None:
        self.spec = spec
        self._custom_pipeline_desc = custom_pipeline_desc
        self._proc: Optional[subprocess.Popen[str]] = None
        self._stderr_lines: deque[str] = deque(maxlen=50)
        self._stderr_thread: Optional[threading.Thread] = None
        self._state = "idle"  # idle | recording | paused | stopped
        self.audio_fallback_reason: Optional[str] = None
        self.last_pipeline_desc: str = ""
        self.has_audio_track: bool = False
        self.mic_muted: bool = not bool(spec.record_mic)

    @property
    def state(self) -> str:
        return self._state

    def _drain_stderr(self, pipe) -> None:
        try:
            for line in pipe:
                clean = line.rstrip()
                if clean:
                    self._stderr_lines.append(clean)
        except Exception:
            pass

    def _send_cmd(self, payload: dict) -> dict:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Recording worker process is not running.")
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            rc = proc.poll()
            tail = " | ".join(self._stderr_lines)
            raise RuntimeError(
                f"Worker de gravação encerrou inesperadamente (código {rc})"
                + (f": {tail}" if tail else ".")
            )
        return json.loads(line)

    def _cleanup_worker(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except Exception:
                pass
        if proc.stdout:
            try:
                proc.stdout.close()
            except Exception:
                pass
        if proc.stderr:
            try:
                proc.stderr.close()
            except Exception:
                pass

    def start(self) -> None:
        self.spec.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.spec.output_path.unlink(missing_ok=True)

        if self._custom_pipeline_desc is not None:
            descs = [self._custom_pipeline_desc]
        else:
            # Always try including the mic branch (started muted if record_mic=False) so the HUD can unmute live.
            desc = build_gst_pipeline_description(
                self.spec,
                include_audio=True,
                mic_muted=not bool(self.spec.record_mic),
            )
            descs = [desc]
            no_audio_desc = build_gst_pipeline_description(self.spec, include_audio=False)
            if no_audio_desc != desc:
                descs.append(no_audio_desc)

        env = os.environ.copy()
        pkg_root = str(Path(__file__).resolve().parents[2])
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{existing_pp}" if existing_pp else pkg_root

        pass_fds = (self.spec.pipewire_fd,) if self.spec.pipewire_fd is not None else ()
        self._stderr_lines.clear()
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "snaplin.video.recorder", "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            pass_fds=pass_fds,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self._proc.stderr,),
            daemon=True,
            name="snaplin-rec-stderr",
        )
        self._stderr_thread.start()

        try:
            resp = self._send_cmd(
                {
                    "cmd": "start",
                    "output_path": str(self.spec.output_path),
                    "descs": descs,
                    "record_mic": bool(self.spec.record_mic),
                }
            )
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error") or "Falha ao iniciar gravação GStreamer.")
            used_fb = bool(resp.get("used_fallback"))
            self.last_pipeline_desc = str(resp.get("pipeline_desc") or descs[0])
            self.has_audio_track = (not used_fb) and (
                "pulsesrc" in self.last_pipeline_desc or "audiotestsrc" in self.last_pipeline_desc
            )
            self.mic_muted = (not bool(self.spec.record_mic)) or (not self.has_audio_track)
            self.audio_fallback_reason = (
                resp.get("fallback_reason") if (used_fb and self.spec.record_mic) else None
            )
            self._state = "recording"
        except Exception:
            self._cleanup_worker()
            self._state = "idle"
            raise

    def pause(self) -> None:
        if self._proc is not None and self._state == "recording":
            resp = self._send_cmd({"cmd": "pause"})
            if resp.get("ok"):
                self._state = "paused"

    def resume(self) -> None:
        if self._proc is not None and self._state == "paused":
            resp = self._send_cmd({"cmd": "resume"})
            if resp.get("ok"):
                self._state = "recording"

    def set_mic_muted(self, muted: bool) -> bool:
        if self._proc is None or self._state not in ("recording", "paused") or not self.has_audio_track:
            return False
        resp = self._send_cmd({"cmd": "set_mic_muted", "muted": bool(muted)})
        applied = bool(resp.get("ok") and resp.get("applied", True))
        if applied:
            self.mic_muted = bool(muted)
        return applied

    def stop(self, timeout_sec: float = 8.0) -> Path:
        if self._proc is None:
            self._state = "stopped"
            return self.spec.output_path

        out = self.spec.output_path
        resp: Optional[dict] = None
        comm_err: Optional[Exception] = None
        try:
            resp = self._send_cmd({"cmd": "stop", "timeout_sec": float(timeout_sec)})
        except Exception as exc:
            comm_err = exc
        finally:
            self._cleanup_worker()
            self._state = "stopped"

        if resp is not None:
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error") or "Erro ao finalizar gravação MP4.")
            if not out.exists() or out.stat().st_size < 1024:
                sz = out.stat().st_size if out.exists() else 0
                raise RuntimeError(
                    f"Arquivo MP4 gerado está vazio ({sz} bytes). Verifique se o display/região é válido."
                )
            return remux_mp4_faststart(out)

        # Last-resort recovery if worker finalized the MP4 right before exiting abnormally
        if out.exists() and out.stat().st_size >= 1024:
            try:
                if probe_video_info(out).width > 0:
                    return remux_mp4_faststart(out)
            except Exception:
                pass
        raise RuntimeError(str(comm_err or "Erro desconhecido ao finalizar gravação MP4."))


def remux_mp4_faststart(mp4_path: Path) -> Path:
    """Losslessly remux MP4 in-place with `+faststart` and guaranteed AAC-LC audio track.

    Moves the `moov` atom to the beginning of the file, standardizes the MP4 brand (`isom`),
    normalizes track start timestamps, and injects a silent 32 kbps AAC-LC stereo track when
    the recording has no audio stream so WhatsApp/Discord/web parsers always accept the file.
    """
    if not mp4_path.exists() or not shutil.which("ffmpeg"):
        return mp4_path
    has_audio = True
    try:
        has_audio = probe_video_info(mp4_path).has_audio
    except Exception:
        has_audio = True

    resolved_in = mp4_path.resolve()
    with tempfile.NamedTemporaryFile(
        dir=mp4_path.parent,
        prefix=f".{mp4_path.stem}.",
        suffix=".faststart.mp4",
        delete=False,
    ) as tf:
        tmp_out = Path(tf.name)
    resolved_tmp = tmp_out.resolve()
    if has_audio:
        cmd = [
            "ffmpeg", "-y",
            "-protocol_whitelist", "file",
            "-i", str(resolved_in),
            "-map", "0:v:0",
            "-map", "0:a:0?",
            "-c", "copy",
            "-movflags", "+faststart",
            "-avoid_negative_ts", "make_zero",
            str(resolved_tmp),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-protocol_whitelist", "file",
            "-i", str(resolved_in),
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac",
            "-profile:a", "aac_low",
            "-ar", "44100",
            "-ac", "2",
            "-b:a", "32k",
            "-shortest",
            "-movflags", "+faststart",
            "-avoid_negative_ts", "make_zero",
            str(resolved_tmp),
        ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        if tmp_out.exists() and tmp_out.stat().st_size >= 1024:
            os.replace(tmp_out, mp4_path)
    except Exception:
        pass
    finally:
        try:
            tmp_out.unlink(missing_ok=True)
        except OSError:
            pass
    return mp4_path


@dataclass(frozen=True)
class VideoInfo:
    duration_sec: float
    width: int
    height: int
    has_audio: bool


@dataclass(frozen=True)
class CompressionPreset:
    id: str
    label: str
    description: str
    bitrate_ratio: float  # fraction of source total bitrate (1.0 = lossless copy)
    max_height: Optional[int]
    audio_kbps: int
    min_video_kbps: int
    max_video_kbps: int


VIDEO_COMPRESSION_PRESETS: list[CompressionPreset] = [
    CompressionPreset(
        id="original",
        label="Original (Sem compressão)",
        description="Cópia direta sem reencode — instantâneo, mesma qualidade e peso.",
        bitrate_ratio=1.0,
        max_height=None,
        audio_kbps=128,
        min_video_kbps=0,
        max_video_kbps=0,
    ),
    CompressionPreset(
        id="high",
        label="Alta qualidade (Compressão leve)",
        description="Mantém resolução original reduzindo o tamanho em ~40%.",
        bitrate_ratio=0.58,
        max_height=None,
        audio_kbps=128,
        min_video_kbps=600,
        max_video_kbps=3500,
    ),
    CompressionPreset(
        id="medium",
        label="Equilibrado / Web (Compressão média)",
        description="Até 1080p, ótimo equilíbrio entre nitidez e peso (~65% menor).",
        bitrate_ratio=0.34,
        max_height=1080,
        audio_kbps=112,
        min_video_kbps=350,
        max_video_kbps=1800,
    ),
    CompressionPreset(
        id="compact",
        label="Compacto / WhatsApp e E-mail (Compressão forte)",
        description="Reduz para até 720p e áudio 96 kbps (~80% menor).",
        bitrate_ratio=0.18,
        max_height=720,
        audio_kbps=96,
        min_video_kbps=200,
        max_video_kbps=900,
    ),
]


def format_file_size(num_bytes: int) -> str:
    val = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(val)} B"
            return f"{val:.2f} {unit}".replace(".", ",")
        val /= 1024.0
    return f"{val:.2f} GB"


def get_compression_preset(preset_id: str) -> CompressionPreset:
    for p in VIDEO_COMPRESSION_PRESETS:
        if p.id == preset_id:
            return p
    raise ValueError(f"Unknown compression preset: {preset_id!r}")


def _compute_target_bitrates(
    src_bytes: int, info: VideoInfo, preset: CompressionPreset
) -> tuple[int, int]:
    """Return (target_video_kbps, target_audio_kbps) calibrated to source size and duration."""
    if preset.id == "original" or info.duration_sec <= 0.1 or src_bytes <= 0:
        return (0, 0)
    src_total_kbps = (src_bytes * 8.0) / (info.duration_sec * 1000.0)
    akbps = preset.audio_kbps if info.has_audio else 0
    # Leave ~3% container overhead
    desired_total_kbps = src_total_kbps * preset.bitrate_ratio
    vkbps = int(round(desired_total_kbps - akbps))
    vkbps = max(preset.min_video_kbps, min(preset.max_video_kbps, vkbps))
    # Never inflate bitrate above source
    max_sensible_v = max(120, int(src_total_kbps * 0.92) - akbps)
    vkbps = min(vkbps, max_sensible_v)
    return (vkbps, akbps)


def estimate_compressed_size_bytes(
    input_mp4: Path,
    preset_id: str,
    info: Optional[VideoInfo] = None,
) -> tuple[int, int]:
    """Return (current_size_bytes, estimated_final_size_bytes) for the chosen compression preset."""
    current_bytes = input_mp4.stat().st_size if input_mp4.exists() else 0
    preset = get_compression_preset(preset_id)
    if preset.id == "original" or current_bytes == 0:
        return (current_bytes, current_bytes)
    vinfo = info or probe_video_info(input_mp4)
    if vinfo.duration_sec <= 0.1:
        return (current_bytes, max(1024, int(current_bytes * preset.bitrate_ratio)))
    vkbps, akbps = _compute_target_bitrates(current_bytes, vinfo, preset)
    # 1.03x factor accounts for MP4 container moov/mdat framing overhead
    est = int(((vkbps + akbps) * 1000.0 / 8.0) * vinfo.duration_sec * 1.03)
    est = max(4096, min(current_bytes, est))
    return (current_bytes, est)


def compress_video(input_mp4: Path, output_mp4: Path, preset_id: str) -> tuple[Path, int, int]:
    """Save or compress input_mp4 into output_mp4 using preset_id. Returns (path, orig_bytes, final_bytes)."""
    preset = get_compression_preset(preset_id)
    orig_bytes = input_mp4.stat().st_size
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    if preset.id == "original":
        shutil.copy2(input_mp4, output_mp4)
        remux_mp4_faststart(output_mp4)
        return (output_mp4, orig_bytes, output_mp4.stat().st_size)

    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg é necessário para comprimir vídeos.")

    info = probe_video_info(input_mp4)
    vkbps, akbps = _compute_target_bitrates(orig_bytes, info, preset)
    if preset.max_height == 720:
        vf = (
            r"scale=min(1280\,iw):min(720\,ih):force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
        h264_level = "3.1"
    elif preset.max_height == 1080:
        vf = (
            r"scale=min(1920\,iw):min(1080\,ih):force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        )
        h264_level = "4.0"
    else:
        vf = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        h264_level = "4.0" if (info.width <= 1920 and info.height <= 1080) else "4.1"

    resolved_in = input_mp4.resolve()
    resolved_out = output_mp4.resolve()
    cmd = ["ffmpeg", "-y", "-protocol_whitelist", "file", "-i", str(resolved_in)]
    use_src_audio = info.has_audio and akbps > 0
    if not use_src_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

    cmd += [
        "-map", "0:v:0",
        "-map", "0:a:0" if use_src_audio else "1:a:0",
        "-vf", vf,
        "-c:v", "libx264",
        "-profile:v", "baseline",
        "-level:v", h264_level,
        "-refs", "1",
        "-g", "60",
        "-preset", "medium",
        "-pix_fmt", "yuv420p",
        "-vsync", "cfr",
        "-r", "30",
        "-b:v", f"{vkbps}k",
        "-maxrate", f"{int(vkbps * 1.35)}k",
        "-bufsize", f"{int(vkbps * 2.0)}k",
    ]
    if use_src_audio:
        cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", f"{akbps}k"]
    else:
        cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", "32k", "-shortest"]
    cmd += ["-movflags", "+faststart", str(resolved_out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return (output_mp4, orig_bytes, output_mp4.stat().st_size)


def probe_video_info(input_mp4: Path) -> VideoInfo:
    """Query video duration, dimensions, and audio presence via ffprobe."""
    if not shutil.which("ffprobe"):
        return VideoInfo(duration_sec=0.0, width=0, height=0, has_audio=False)
    import json

    resolved = input_mp4.resolve()
    cmd = [
        "ffprobe",
        "-v", "error",
        "-protocol_whitelist", "file",
        "-show_format",
        "-show_streams",
        "-of", "json",
        "-i", str(resolved),
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    data = json.loads(proc.stdout or "{}")
    duration = float((data.get("format") or {}).get("duration") or 0.0)
    w, h, has_audio = 0, 0, False
    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        if ctype == "video" and w == 0:
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            if duration <= 0.0 and st.get("duration"):
                duration = float(st["duration"])
        elif ctype == "audio":
            has_audio = True
    return VideoInfo(duration_sec=max(0.0, duration), width=w, height=h, has_audio=has_audio)


def trim_video(input_mp4: Path, output_mp4: Path, start_sec: float, end_sec: float) -> Path:
    """Keep only [start_sec, end_sec] from a recorded video using ffmpeg."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required for video trimming.")
    if end_sec <= start_sec:
        raise ValueError("end_sec must be greater than start_sec.")
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    info = probe_video_info(input_mp4)
    h264_level = "4.0" if (info.width <= 1920 and info.height <= 1080) else "4.1"
    resolved_in = input_mp4.resolve()
    resolved_out = output_mp4.resolve()
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{max(0.0, start_sec):.3f}",
        "-to", f"{end_sec:.3f}",
        "-protocol_whitelist", "file",
        "-i", str(resolved_in),
    ]
    if not info.has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
    cmd += [
        "-map", "0:v:0",
        "-map", "0:a:0" if info.has_audio else "1:a:0",
        "-c:v", "libx264",
        "-profile:v", "baseline",
        "-level:v", h264_level,
        "-refs", "1",
        "-g", "60",
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
        "-vsync", "cfr",
        "-crf", "20",
    ]
    if info.has_audio:
        cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2"]
    else:
        cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", "32k", "-shortest"]
    cmd += ["-movflags", "+faststart", str(resolved_out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return output_mp4


def cut_video_segment(input_mp4: Path, output_mp4: Path, cut_start: float, cut_end: float) -> Path:
    """Remove the middle segment [cut_start, cut_end] and splice the remaining video (Cut tool)."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required for cutting video segments.")
    info = probe_video_info(input_mp4)
    dur = info.duration_sec
    cs = max(0.0, float(cut_start))
    ce = min(dur, float(cut_end)) if dur > 0 else float(cut_end)
    if ce <= cs + 0.05:
        raise ValueError("Selecione um trecho válido para remover.")
    if dur > 0 and cs <= 0.05 and ce >= dur - 0.05:
        raise ValueError("Não é possível remover o vídeo inteiro.")

    # Edge cuts degrade cleanly to trim_video
    if cs <= 0.05 and dur > 0:
        return trim_video(input_mp4, output_mp4, ce, dur)
    if dur > 0 and ce >= dur - 0.05:
        return trim_video(input_mp4, output_mp4, 0.0, cs)

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    resolved_in = input_mp4.resolve()
    resolved_out = output_mp4.resolve()
    h264_level = "4.0" if (info.width <= 1920 and info.height <= 1080) else "4.1"
    if info.has_audio:
        fc = (
            f"[0:v]trim=start=0:end={cs:.3f},setpts=PTS-STARTPTS[v0];"
            f"[0:v]trim=start={ce:.3f},setpts=PTS-STARTPTS[v1];"
            f"[0:a]atrim=start=0:end={cs:.3f},asetpts=PTS-STARTPTS[a0];"
            f"[0:a]atrim=start={ce:.3f},asetpts=PTS-STARTPTS[a1];"
            f"[v0][a0][v1][a1]concat=n=2:v=1:a=1[outv][outa]"
        )
        cmd = [
            "ffmpeg", "-y", "-protocol_whitelist", "file", "-i", str(resolved_in),
            "-filter_complex", fc,
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264",
            "-profile:v", "baseline",
            "-level:v", h264_level,
            "-refs", "1",
            "-g", "60",
            "-preset", "veryfast",
            "-pix_fmt", "yuv420p",
            "-vsync", "cfr",
            "-crf", "20",
            "-c:a", "aac",
            "-profile:a", "aac_low",
            "-ar", "44100",
            "-ac", "2",
            "-movflags", "+faststart",
            str(resolved_out),
        ]
    else:
        fc = (
            f"[0:v]trim=start=0:end={cs:.3f},setpts=PTS-STARTPTS[v0];"
            f"[0:v]trim=start={ce:.3f},setpts=PTS-STARTPTS[v1];"
            f"[v0][v1]concat=n=2:v=1:a=0[outv]"
        )
        cmd = [
            "ffmpeg", "-y", "-protocol_whitelist", "file", "-i", str(resolved_in),
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-filter_complex", fc,
            "-map", "[outv]", "-map", "1:a:0",
            "-c:v", "libx264",
            "-profile:v", "baseline",
            "-level:v", h264_level,
            "-refs", "1",
            "-g", "60",
            "-preset", "veryfast",
            "-pix_fmt", "yuv420p",
            "-vsync", "cfr",
            "-crf", "20",
            "-c:a", "aac",
            "-profile:a", "aac_low",
            "-ar", "44100",
            "-ac", "2",
            "-b:a", "32k",
            "-shortest",
            "-movflags", "+faststart",
            str(resolved_out),
        ]
    subprocess.run(cmd, check=True, capture_output=True)
    return output_mp4


def extract_video_frame(input_mp4: Path, timestamp_sec: float = 0.2) -> CaptureFrame:
    """Grab a single still frame from an MP4 into a CaptureFrame for the Editor."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required for frame extraction.")
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_png = Path(tf.name)
    try:
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{max(0.0, timestamp_sec):.3f}",
            "-protocol_whitelist", "file",
            "-i", str(input_mp4.resolve()),
            "-frames:v", "1",
            str(tmp_png.resolve()),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        return CaptureFrame.from_png_bytes(tmp_png.read_bytes(), source_kind="video-frame")
    finally:
        tmp_png.unlink(missing_ok=True)


def _annotation_enable_expr(start_s: Optional[float], end_s: Optional[float]) -> str:
    if start_s is None and end_s is None:
        return ""
    s = max(0.0, float(start_s or 0.0))
    if end_s is None:
        return f":enable='gte(t,{s:.3f})'"
    e = max(s, float(end_s))
    return f":enable='between(t,{s:.3f},{e:.3f})'"


def _build_scale_vf_and_level(info: VideoInfo, preset: CompressionPreset) -> tuple[str, str]:
    if preset.max_height == 720:
        return (
            r"scale=min(1280\,iw):min(720\,ih):force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "3.1",
        )
    if preset.max_height == 1080:
        return (
            r"scale=min(1920\,iw):min(1080\,ih):force_original_aspect_ratio=decrease,"
            "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "4.0",
        )
    return (
        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "4.0" if (info.width <= 1920 and info.height <= 1080) else "4.1",
    )


def render_annotated_video(
    input_mp4: Path,
    output_mp4: Path,
    scene: "Scene",
    *,
    preset_id: str = "original",
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> tuple[Path, int, int]:
    """Burn temporal vector annotations into output_mp4 (with optional trim and compression preset)."""
    if not scene.annotations and start_sec is None and end_sec is None:
        return compress_video(input_mp4, output_mp4, preset_id)
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg é necessário para renderizar anotações no vídeo.")

    from snaplin.editor.renderer import render_annotations_overlay_to_pil

    preset = get_compression_preset(preset_id)
    orig_bytes = input_mp4.stat().st_size
    info = probe_video_info(input_mp4)
    vid_w = max(2, info.width - (info.width % 2)) if info.width > 0 else 1280
    vid_h = max(2, info.height - (info.height % 2)) if info.height > 0 else 720
    trim_off = max(0.0, float(start_sec)) if start_sec is not None else 0.0
    trim_dur = (max(0.05, float(end_sec) - trim_off) if end_sec is not None else None)

    vf_scale, h264_level = _build_scale_vf_and_level(info, preset)
    vkbps, akbps = _compute_target_bitrates(orig_bytes, info, preset)
    if preset.id != "original" and vkbps <= 0:
        vkbps = max(400, preset.min_video_kbps or 800)

    resolved_in = input_mp4.resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    resolved_out = output_mp4.resolve()

    # Partition annotations into dynamic blur regions vs static-per-interval PNG overlays
    blur_anns = []
    overlay_groups: dict[tuple[Optional[float], Optional[float]], list] = {}
    for ann in scene.annotations:
        s = ann.start_sec
        e = ann.end_sec
        if start_sec is not None and e is not None and e < trim_off:
            continue
        if end_sec is not None and s is not None and s > float(end_sec):
            continue
        adj_s = max(0.0, s - trim_off) if s is not None else None
        adj_e = max(0.0, e - trim_off) if e is not None else None
        if trim_dur is not None and adj_e is not None:
            adj_e = min(trim_dur, adj_e)
        if adj_s is not None and adj_e is not None and adj_e < adj_s:
            continue

        if ann.kind == "blur" and ann.variant in ("pixelate", "smooth"):
            blur_anns.append((ann, adj_s, adj_e))
        else:
            key = (
                None if adj_s is None else round(adj_s, 3),
                None if adj_e is None else round(adj_e, 3),
            )
            overlay_groups.setdefault(key, []).append(ann)

    with tempfile.TemporaryDirectory(prefix="snaplin_vid_ann_") as td:
        td_path = Path(td)
        cmd: list[str] = ["ffmpeg", "-y"]
        if start_sec is not None:
            cmd += ["-ss", f"{trim_off:.3f}"]
        if end_sec is not None:
            cmd += ["-to", f"{float(end_sec):.3f}"]
        cmd += ["-protocol_whitelist", "file", "-i", str(resolved_in)]

        overlay_inputs: list[tuple[int, Optional[float], Optional[float]]] = []
        next_input_idx = 1
        for idx, ((s_key, e_key), group_anns) in enumerate(overlay_groups.items()):
            png_path = td_path / f"ov_{idx}.png"
            ov_pil = render_annotations_overlay_to_pil(vid_w, vid_h, group_anns)
            ov_pil.save(png_path, format="PNG")
            cmd += ["-protocol_whitelist", "file", "-i", str(png_path.resolve())]
            overlay_inputs.append((next_input_idx, s_key, e_key))
            next_input_idx += 1

        use_src_audio = info.has_audio and (preset.id == "original" or akbps > 0)
        anull_idx: Optional[int] = None
        if not use_src_audio:
            anull_idx = next_input_idx
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

        filter_parts: list[str] = []
        cur_v = "0:v"
        stage_n = 0

        for ann, b_s, b_e in blur_anns:
            x = int(round(min(ann.x, ann.x2)))
            y = int(round(min(ann.y, ann.y2)))
            w = int(round(abs(ann.x2 - ann.x)))
            h = int(round(abs(ann.y2 - ann.y)))
            bx = max(0, min(vid_w - 4, x))
            by = max(0, min(vid_h - 4, y))
            bw = max(4, min(vid_w - bx, w))
            bh = max(4, min(vid_h - by, h))
            blk = max(3, int(ann.block_px))
            en = _annotation_enable_expr(b_s, b_e)
            main_lbl = f"bm{stage_n}"
            src_lbl = f"bs{stage_n}"
            flt_lbl = f"bf{stage_n}"
            out_lbl = f"bv{stage_n}"
            if ann.variant == "smooth":
                blur_op = "boxblur=8:2"
            else:
                pw = max(2, bw // blk)
                ph = max(2, bh // blk)
                blur_op = f"scale={pw}:{ph}:flags=neighbor,scale={bw}:{bh}:flags=neighbor"
            filter_parts.append(f"[{cur_v}]split[{main_lbl}][{src_lbl}]")
            filter_parts.append(f"[{src_lbl}]crop={bw}:{bh}:{bx}:{by},{blur_op}[{flt_lbl}]")
            filter_parts.append(f"[{main_lbl}][{flt_lbl}]overlay={bx}:{by}{en}[{out_lbl}]")
            cur_v = out_lbl
            stage_n += 1

        for inp_idx, o_s, o_e in overlay_inputs:
            en = _annotation_enable_expr(o_s, o_e)
            out_lbl = f"ov{stage_n}"
            filter_parts.append(f"[{cur_v}][{inp_idx}:v]overlay=0:0{en}[{out_lbl}]")
            cur_v = out_lbl
            stage_n += 1

        filter_parts.append(f"[{cur_v}]{vf_scale}[outv]")
        cmd += [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[outv]",
            "-map",
            "0:a:0" if use_src_audio else f"{anull_idx}:a:0",
            "-c:v",
            "libx264",
            "-profile:v",
            "baseline",
            "-level:v",
            h264_level,
            "-refs",
            "1",
            "-g",
            "60",
            "-preset",
            "veryfast" if preset.id == "original" else "medium",
            "-pix_fmt",
            "yuv420p",
            "-vsync",
            "cfr",
            "-r",
            "30",
        ]
        if preset.id == "original":
            cmd += ["-crf", "18"]
        else:
            cmd += [
                "-b:v",
                f"{vkbps}k",
                "-maxrate",
                f"{int(vkbps * 1.35)}k",
                "-bufsize",
                f"{int(vkbps * 2.0)}k",
            ]
        if use_src_audio:
            target_a = 128 if preset.id == "original" else akbps
            cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", f"{target_a}k"]
        else:
            cmd += ["-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", "32k", "-shortest"]
        cmd += ["-movflags", "+faststart", str(resolved_out)]
        subprocess.run(cmd, check=True, capture_output=True)
    return (output_mp4, orig_bytes, output_mp4.stat().st_size)


def export_video_to_gif(
    input_mp4: Path,
    output_gif: Path,
    *,
    fps: int = 12,
    width: int = 800,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
    scene: Optional["Scene"] = None,
) -> Path:
    """Convert a video (or segment) to an adaptive-palette animated GIF, burning scene annotations if given."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required for Video-to-GIF export.")
    output_gif.parent.mkdir(parents=True, exist_ok=True)
    if scene is not None and scene.annotations:
        with tempfile.TemporaryDirectory(prefix="snaplin_gif_ann_") as td:
            tmp_mp4 = Path(td) / "annotated.mp4"
            render_annotated_video(
                input_mp4,
                tmp_mp4,
                scene,
                preset_id="original",
                start_sec=start_sec,
                end_sec=end_sec,
            )
            return export_video_to_gif(
                tmp_mp4,
                output_gif,
                fps=fps,
                width=width,
                start_sec=None,
                end_sec=None,
                scene=None,
            )

    cmd = ["ffmpeg", "-y"]
    if start_sec is not None:
        cmd += ["-ss", f"{max(0.0, start_sec):.3f}"]
    if end_sec is not None:
        cmd += ["-to", f"{end_sec:.3f}"]
    vf = (
        f"fps={max(2, min(30, fps))},scale={max(160, width)}:-1:flags=lanczos,"
        "split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer"
    )
    cmd += [
        "-protocol_whitelist", "file",
        "-i", str(input_mp4.resolve()),
        "-vf", vf,
        "-loop", "0",
        str(output_gif.resolve()),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return output_gif


if __name__ == "__main__":
    if "--worker" in sys.argv:
        raise SystemExit(_run_worker_main())
