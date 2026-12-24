"""Uncompressed copy of a song for the editor, plus the waveform peaks drawn from it.

Browsers can't seek precisely in compressed audio: in a VBR MP3 Chrome lands up
to half a second away from the time it reports, so a selection picked by ear did
not match the saved cut. In a WAV file every seek is exact, and because ffmpeg
decodes it the same way audiocrop does, both share one timeline.

The copies live in the preview dir and `cleanup` removes them once they have not
been used for YTL_PREVIEW_TTL; they are rendered again on demand.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from array import array
from pathlib import Path

from . import library, ytdl
from .config import Config

PEAKS_PER_SEC = 100
_PEAK_RATE = 8000   # the waveform is drawn from a small mono copy
_TIMEOUT = 600
_lock = threading.Lock()  # one render at a time


class RenderError(Exception):
    pass


def get(cfg: Config, song_id: int, src: Path) -> tuple[Path, Path]:
    """(WAV path, JSON path with duration and peaks), rendered when not there yet."""
    wav = cfg.preview_dir / f"editor-{song_id}.wav"
    info = wav.with_suffix(".json")
    with _lock:
        mtime = src.stat().st_mtime_ns
        if not (_fresh(wav, mtime) and _fresh(info, mtime)):
            _render(src, wav, info)
        # atime = last use (for cleanup). mtime = the source's, so that the ETag stays
        # the same between the range requests of one playback, even after a re-render.
        for p in (wav, info):
            os.utime(p, ns=(time.time_ns(), mtime))
    return wav, info


def _fresh(path: Path, mtime: int) -> bool:
    try:
        return path.stat().st_mtime_ns == mtime
    except FileNotFoundError:
        return False


def _render(src: Path, wav: Path, info: Path) -> None:
    wav.parent.mkdir(parents=True, exist_ok=True)
    base = wav.with_name(f"{wav.stem}-{uuid.uuid4().hex}")
    tmp_wav, tmp_pcm, tmp_info = (base.with_suffix(s) for s in (".wav", ".pcm", ".json"))
    try:
        res = ytdl.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src,
                        "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "pcm_s16le", tmp_wav,
                        "-map", "0:a:0", "-ac", "1", "-ar", str(_PEAK_RATE), "-f", "s16le", tmp_pcm],
                       timeout=_TIMEOUT)
        if res.returncode != 0:
            raise RenderError("timed out" if res.timed_out else ytdl.last_error(res.stderr, "ffmpeg failed"))
        duration = tmp_pcm.stat().st_size / 2 / _PEAK_RATE
        tmp_info.write_text(json.dumps({"duration": duration, "peaks": _peaks(tmp_pcm)}))
        os.replace(tmp_wav, wav)
        os.replace(tmp_info, info)
    finally:
        for p in (tmp_wav, tmp_pcm, tmp_info):
            library.remove_quietly(p)


def _peaks(pcm: Path) -> list[float]:
    step = _PEAK_RATE // PEAKS_PER_SEC
    out = []
    with pcm.open("rb") as f:
        while chunk := f.read(step * 2):
            a = array("h", chunk)
            if sys.byteorder == "big":
                a.byteswap()
            out.append(round(max(max(a), -min(a)) / 32768, 4))
    return out
