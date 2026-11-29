"""Conversión local a MP4 H.264 de 8 bits + AAC para macOS, Windows y Linux."""

from __future__ import annotations

from fractions import Fraction
import json
import platform
import shutil
import struct
import subprocess
import uuid
from pathlib import Path


def probe(path: Path, ffprobe: str) -> dict:
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
    )
    return json.loads(result.stdout)


def compatible_video(stream: dict) -> bool:
    return (
        stream.get("codec_name") == "h264"
        and stream.get("pix_fmt") == "yuv420p"
        and stream.get("profile") in {"Baseline", "Constrained Baseline", "Main", "High"}
    )


def has_faststart(path: Path) -> bool:
    """The MP4 index (moov) must precede the media data (mdat)."""
    with path.open("rb") as file:
        while header := file.read(8):
            if len(header) != 8:
                return False
            size, kind = struct.unpack(">I4s", header)
            header_size = 8
            if size == 1:
                extended = file.read(8)
                if len(extended) != 8:
                    return False
                size = struct.unpack(">Q", extended)[0]
                header_size = 16
            if kind == b"moov":
                return True
            if kind == b"mdat" or size < header_size:
                return False
            file.seek(size - header_size, 1)
    return False


def video_encoders(source_video: dict, video_ok: bool) -> list[tuple[str, list[str]]]:
    if video_ok:
        return [("copia de vídeo", ["-c:v", "copy"])]
    filters = ["-pix_fmt", "yuv420p", "-profile:v", "high",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-fps_mode:v", "passthrough"]
    software = ("libx264", ["-c:v", "libx264", "-preset", "fast", "-crf", "18", "-threads", "6", *filters])
    if platform.system() != "Darwin":
        return [software]
    if platform.machine() == "arm64":
        quality = ["-q:v", "68"]
    else:
        bitrate = source_video.get("bit_rate")
        default = "20M" if source_video["width"] >= 3840 else "8M"
        quality = ["-b:v", str(bitrate or default)]
    hardware = ("VideoToolbox", ["-c:v", "h264_videotoolbox", "-allow_sw", "0", *quality, *filters])
    return [hardware, software]


def verify_conversion(path: Path, ffprobe: str, original: dict, video: dict, audio_count: int) -> None:
    converted = probe(path, ffprobe)
    out_video = next((s for s in converted["streams"] if s["codec_type"] == "video"), None)
    out_audio = [s for s in converted["streams"] if s["codec_type"] == "audio"]
    if not out_video or not compatible_video(out_video) or not has_faststart(path):
        raise ValueError("El vídeo convertido debe ser H.264 de 8 bits con faststart")
    if len(out_audio) != audio_count or any(s.get("codec_name") != "aac" for s in out_audio):
        raise ValueError("No se han conservado las pistas de audio AAC")
    for dimension in ("width", "height"):
        if out_video[dimension] not in {video[dimension], video[dimension] + video[dimension] % 2}:
            raise ValueError("La resolución ha cambiado durante la conversión")
    duration = float(original["format"]["duration"])
    if abs(float(converted["format"]["duration"]) - duration) > max(0.3, duration * 0.002):
        raise ValueError("La duración ha cambiado durante la conversión")
    before = video.get("avg_frame_rate")
    after = out_video.get("avg_frame_rate")
    if before not in {None, "0/0", "0/1"} and after not in {None, "0/0", "0/1"}:
        if abs(Fraction(before) - Fraction(after)) > Fraction(1, 10):
            raise ValueError("La frecuencia media de fotogramas ha cambiado durante la conversión")


def ensure_mac_mp4(source: Path, ffmpeg: str, ffprobe: str, *, quiet: bool = False) -> Path:
    """Validate before replacing; preserve the source in .originales/."""
    source = source.resolve()
    original = probe(source, ffprobe)
    videos = [s for s in original["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in original["streams"] if s["codec_type"] == "audio"]
    if not videos:
        raise ValueError(f"No hay pista de vídeo en {source.name}")
    video = videos[0]
    video_ok = compatible_video(video)
    audio_ok = all(s.get("codec_name") == "aac" for s in audios)
    if source.suffix.lower() == ".mp4" and video_ok and audio_ok and has_faststart(source):
        if not quiet:
            print(f"MP4 ya compatible: {source.name}", flush=True)
        return source

    target = source.with_suffix(".mp4")
    if target != source and target.exists():
        raise FileExistsError(f"Ya existe el destino: {target}")
    temporary = source.with_name(f".{source.stem}.{uuid.uuid4().hex}.compatible.mp4")
    command = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-i", str(source),
               "-map", f"0:{video['index']}", "-map", "0:a?", "-map_metadata", "0"]
    audio_options = ["-c:a", "copy"]
    for index, audio in enumerate(audios):
        if audio.get("codec_name") != "aac":
            audio_options += [f"-c:a:{index}", "aac", f"-b:a:{index}", "192k"]
    try:
        encoders = video_encoders(video, video_ok)
        for index, (encoder, options) in enumerate(encoders):
            if not quiet:
                print(f"Preparando MP4 con {encoder}: {video['width']}×{video['height']}…", flush=True)
            try:
                result = subprocess.run(
                    [*command, *options, *audio_options, "-movflags", "+faststart", str(temporary)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                if result.returncode:
                    raise RuntimeError(f"ffmpeg falló para {source.name}: {result.stderr[-2000:]}")
                verify_conversion(temporary, ffprobe, original, video, len(audios))
            except (ValueError, RuntimeError, subprocess.SubprocessError):
                if index == len(encoders) - 1:
                    raise
                temporary.unlink(missing_ok=True)
                if not quiet:
                    print("VideoToolbox no pudo preparar el MP4. Continúo con libx264.", flush=True)
            else:
                break
        backup_dir = source.parent / ".originales"
        backup_dir.mkdir(exist_ok=True)
        backup = backup_dir / source.name
        if backup.exists():
            backup = backup.with_name(f"{backup.stem}.{uuid.uuid4().hex}{backup.suffix}")
        shutil.copy2(source, backup)
        temporary.replace(target)
        if target != source:
            source.unlink()
        if not quiet:
            print(f"MP4 compatible listo: {target.name}", flush=True)
        return target
    finally:
        temporary.unlink(missing_ok=True)
