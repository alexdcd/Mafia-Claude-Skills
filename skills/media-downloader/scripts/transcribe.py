#!/usr/bin/env python3
"""Obtén subtítulos de una publicación o transcribe su audio en local."""

from __future__ import annotations

import argparse
from html import unescape
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

from download import STATUSES, classify, digest, read_json, run, write_json, yt_command
from sources import Source, identify
from video_mac import probe


LANGUAGE = re.compile(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*")
TIMESTAMP = re.compile(r"(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}")
TAG = re.compile(r"<[^>]*>")
STOP_REMOTE = {"login_required", "restricted", "rate_limited"}
NATIVE_PLATFORMS = {"YouTube", "LinkedIn", "TikTok", "Vimeo"}


def timestamp(value: str) -> str:
    return value.replace(",", ".") if value.count(":") == 2 else ("00:" + value).replace(",", ".")


def cues(path: Path) -> list[tuple[str, str, str]]:
    """Read VTT or SRT cues, ignoring WebVTT headers, comments and styles."""
    result = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        if not lines or lines[0].split(maxsplit=1)[0] in {"NOTE", "STYLE", "REGION", "WEBVTT"}:
            continue
        for i, line in enumerate(lines):
            match = re.match(rf"^({TIMESTAMP.pattern})\s+-->\s+({TIMESTAMP.pattern})(?:\s|$)", line.strip())
            if match:
                text = " ".join(unescape(TAG.sub("", " ".join(lines[i + 1:]))).split())
                start, end = (timestamp(t) for t in match.groups())
                if text and start < end:
                    result.append((start, end, text))
                break
    return result


def timed_text(entries: list[tuple[str, str, str]]) -> str:
    lines = []
    previous = None
    for start, end, text in entries:
        previous_text, previous_end = previous or ("", "")
        previous = (text, end)
        # Live-style WebVTT may repeat words while the preceding cue is still visible.
        if start <= previous_end:
            old, new = previous_text.split(), text.split()
            for size in range(min(len(old), len(new)), 0, -1):
                if old[-size:] == new[:size]:
                    text = " ".join(new[size:])
                    break
        if text:
            lines.append(f"[{start}] {text}")
    return "\n".join(lines) + "\n"


def emit(track: Path, out: Path, index: int, origin: str, language: str | None) -> dict:
    entries = cues(track)
    if not entries:
        raise ValueError("La pista no contiene líneas de transcripción válidas.")
    stem = f"{index:02}.{language or 'auto'}"
    vtt = out / f"{stem}.vtt"
    txt = out / f"{stem}.txt"
    vtt_text = "WEBVTT\n\n" + "\n\n".join(
        f"{a} --> {b}\n{t.replace('&', '&amp;').replace('<', '&lt;')}" for a, b, t in entries
    ) + "\n"
    if track.suffix.lower() == ".vtt":
        vtt_text = track.read_text(encoding="utf-8-sig")
    outputs = ((vtt, vtt_text), (txt, timed_text(entries)))
    if any(path.exists() and path.read_text(encoding="utf-8") != content for path, content in outputs):
        raise ValueError("Ya hay una transcripción distinta en el destino. Elige otra carpeta con --output.")
    for path, content in outputs:
        with tempfile.NamedTemporaryFile(mode="w", dir=out, encoding="utf-8", delete=False) as handle:
            staged = Path(handle.name)
            try:
                handle.write(content)
                handle.close()
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    return {"index": index, "status": "complete", "origin": origin, "language": language,
            "segments": len(entries), "files": [txt.name, vtt.name]}


def original_language(info: dict) -> str | None:
    auto = info.get("automatic_captions") or {}
    original = next((tag.removesuffix("-orig") for tag in auto
                     if tag.endswith("-orig") and LANGUAGE.fullmatch(tag)), None)
    if original or info.get("language"):
        return original or info.get("language")
    # Some YouTube clients omit the -orig tag on the only non-translated track.
    original_tags = set()
    for tag, formats in auto.items():
        if not LANGUAGE.fullmatch(tag):
            continue
        for fmt in formats:
            query = parse_qs(urlsplit(fmt.get("url") or "").query)
            if query.get("lang") == [tag] and "tlang" not in query:
                original_tags.add(tag)
    return next(iter(original_tags)) if len(original_tags) == 1 else None


def choose_track(info: dict, language: str | None) -> tuple[str, str] | None:
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    candidates = [
        (tag, origin)
        for tracks, origin in ((manual, "platform_manual"), (auto, "platform_auto"))
        for tag, formats in tracks.items()
        if LANGUAGE.fullmatch(tag) and any(fmt.get("ext") in {"vtt", "srt"} for fmt in formats)
    ]
    original = original_language(info)
    wanted = (language or original or "").lower()

    def rank(track):
        tag, origin = track
        lowered = tag.lower().removesuffix("-orig")
        match = 0 if lowered == wanted else 1 if lowered.split("-")[0] == wanted.split("-")[0] else 2
        return match, origin != "platform_manual", not tag.endswith("-orig"), tag

    eligible = [track for track in candidates if not wanted or rank(track)[0] < 2]
    # A single published track is useful when the extractor does not identify
    # the audio language. With several tracks, use the audio instead of guessing.
    if not wanted:
        eligible = [t for t in eligible if t[1] == "platform_manual"]
        if len(eligible) != 1:
            return None
    return min(eligible, key=rank, default=None)


def source_info(source: Source, folder: Path) -> tuple[Path | None, dict, str]:
    command = yt_command(source)
    if source.platform == "YouTube":
        command += ["--extractor-args", "youtube:skip=translated_subs"]
    result = run([*command, "--skip-download", "--dump-single-json", "--", source.url], timeout=90)
    state = classify(result)
    if state != "ok":
        return None, {}, state
    try:
        info = json.loads(result.stdout)
    except ValueError:
        return None, {}, "extractor_error"
    if info.get("id") != source.code or info.get("_type") in {"playlist", "multi_video"}:
        return None, {}, "extractor_error"
    path = folder / "info.json"
    path.write_text(result.stdout, encoding="utf-8")
    return path, info, state


def source_captions(source: Source, stage: Path, info_path: Path, selected: tuple[str, str]) -> tuple[Path | None, str]:
    tag, origin = selected
    option = "--write-subs" if origin == "platform_manual" else "--write-auto-subs"
    result = run([*yt_command(source), "--load-info-json", str(info_path), "--skip-download", option,
                  "--sub-langs", f"^{re.escape(tag)}$", "--sub-format", "vtt/srt",
                  "-o", str(stage / "caption.%(ext)s")], timeout=90)
    state = classify(result)
    paths = [stage / f"caption.{tag}.{ext}" for ext in ("vtt", "srt")]
    return next((p for p in paths if state == "ok" and p.is_file() and cues(p)), None), state


def model_path(explicit: Path | None) -> Path:
    configured = explicit or os.environ.get("MEDIA_WHISPER_MODEL")
    if configured:
        candidates = [Path(configured).expanduser()]
    else:
        candidates = [Path.home() / ".cache" / parent / model
                      for parent in ("whisper.cpp/models", "hyperframes/whisper/models")
                      for model in ("ggml-small.bin", "ggml-base.bin", "ggml-medium.bin", "ggml-large-v3.bin")]
    path = next((p for p in candidates if p.is_file() and p.stat().st_size > 0), None)
    if not path or not shutil.which("whisper-cli") or not shutil.which("ffmpeg"):
        raise ValueError("Para transcribir el audio necesitas whisper-cli, FFmpeg y un modelo local con --model.")
    return path.resolve()


def local_track(media: Path, stage: Path, model: Path, language: str | None) -> Path:
    wav = stage / "audio.wav"
    target = stage / "whisper"
    ffmpeg = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(media), "-map", "0:a:0",
              "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)]
    if run(ffmpeg, timeout=900).returncode:
        raise ValueError("FFmpeg no pudo preparar la pista de audio.")
    command = ["whisper-cli", "-m", str(model), "-f", str(wav), "-l", language.split("-")[0].lower() if language else "auto",
               "-ovtt", "-of", str(target), "-np"]
    result = run(command, timeout=3600)
    if result.returncode:
        raise ValueError("Whisper no pudo transcribir la pista de audio.")
    return target.with_suffix(".vtt")


def archive_videos(folder: Path, source: Source) -> tuple[list[tuple[int, Path, bool]], str]:
    manifest = read_json(folder / "metadata.json")
    if manifest.get("shortcode") != source.code or manifest.get("platform", "Instagram") != source.platform:
        raise ValueError("La carpeta de medios no corresponde a la URL indicada.")
    videos = []
    for item in manifest.get("items", []):
        if item.get("kind") != "video":
            continue
        name, index = item.get("file"), item.get("index")
        if not isinstance(name, str) or Path(name).name != name or type(index) is not int or not 1 <= index <= 100:
            raise ValueError("El manifiesto contiene una ruta o posición de vídeo inválida.")
        file = folder / name
        if not file.is_file() or digest(file) != item.get("sha256"):
            raise ValueError("Repite la descarga para verificar los archivos de la carpeta.")
        videos.append((index, file.resolve(), bool(item.get("has_audio"))))
    return sorted(videos), manifest.get("status", "unverified")


def from_local(videos: list[tuple[int, Path, bool]], stage: Path, out: Path, args) -> list[dict]:
    results = []
    model = None
    for index, file, audio in videos:
        if not audio:
            results.append({"index": index, "status": "no_audio"})
            continue
        try:
            model = model or model_path(args.model)
            track = local_track(file, stage, model, args.lang)
            results.append(emit(track, out, index, "local_whisper", args.lang))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            message = str(error) if isinstance(error, ValueError) else "No se pudo transcribir el audio local."
            results.append({"index": index, "status": "failed", "reason": message})
    return results


def from_platform(source: Source, stage: Path, out: Path, args, videos: list[tuple[int, Path, bool]]) -> list[dict]:
    if args.local or source.platform not in NATIVE_PLATFORMS or len(videos) > 1 or source.engine == "browser":
        if videos:
            return from_local(videos, stage, out, args)
        return [{"status": "media_required", "reason": "Descarga los medios de la publicación y pasa --media-dir."}]
    info_path, info, state = None, {}, "extractor_error"
    if shutil.which("yt-dlp"):
        try:
            info_path, info, state = source_info(source, stage)
            selected = choose_track(info, args.lang)
            if info_path and selected:
                track, state = source_captions(source, stage, info_path, selected)
                if track:
                    index = videos[0][0] if videos else 1
                    return [emit(track, out, index, selected[1], selected[0])]
        except subprocess.TimeoutExpired:
            state = "temporary_error"
    if args.lang and (spoken := original_language(info)):
        if args.lang.lower().split("-")[0] != spoken.lower().split("-")[0]:
            return [{"status": "language_unavailable",
                     "reason": "No se pudo obtener una pista en ese idioma. El audio está en otro idioma."}]
    if videos:
        return from_local(videos, stage, out, args)
    if not info_path or state in STOP_REMOTE:
        return [{"status": state, "reason": STATUSES[state]}]
    model = model_path(args.model)
    result = run([*yt_command(source), "--load-info-json", str(info_path), "--format", "ba/b",
                  "-o", str(stage / "source.%(ext)s")], timeout=900)
    state = classify(result)
    files = [p for p in stage.glob("source.*") if p.is_file() and p.suffix not in {".part", ".ytdl"}]
    if state != "ok" or len(files) != 1:
        return [{"status": "failed", "reason": STATUSES[state] if state != "ok" else "No se obtuvo una pista de audio."}]
    track = local_track(files[0], stage, model, args.lang)
    return [emit(track, out, 1, "local_whisper", args.lang)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="URL de una publicación o archivo local de audio o vídeo")
    parser.add_argument("--output", type=Path, help="carpeta exacta de transcripciones")
    parser.add_argument("--media-dir", type=Path, help="carpeta con metadata.json y los medios de la publicación")
    parser.add_argument("--captions", type=Path, help="archivo local .vtt o .srt obtenido en el navegador")
    parser.add_argument("--lang", help="idioma, por ejemplo es, en o pt-BR; por defecto se detecta")
    parser.add_argument("--model", type=Path, help="modelo multilingüe de whisper.cpp en formato GGML")
    parser.add_argument("--local", action="store_true", help="produce el texto desde el audio ya descargado")
    args = parser.parse_args()
    if args.lang and not LANGUAGE.fullmatch(args.lang):
        parser.error("--lang debe ser un código de idioma")
    if args.local and args.captions:
        parser.error("elige entre --local y --captions")
    try:
        url = args.source.strip().startswith(("http://", "https://"))
        source = identify(args.source) if url else None
        if args.media_dir and not source:
            raise ValueError("--media-dir requiere la URL de la publicación.")
        local_file = None if source else Path(args.source).expanduser().resolve()
        if local_file is not None and not local_file.is_file():
            raise ValueError("El archivo local no existe.")
        home = Path.home() / "Downloads"
        default = ((args.media_dir or home / source.platform / source.code) / "transcripciones"
                   if source else local_file.with_suffix(".transcripciones"))
        out = (args.output or default).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        videos, media_status = archive_videos(args.media_dir.expanduser(), source) if args.media_dir else ([], None)
        with tempfile.TemporaryDirectory(prefix="media-transcript-") as temporary:
            stage = Path(temporary)
            if args.captions:
                captions = args.captions.expanduser().resolve()
                if captions.suffix.lower() not in {".vtt", ".srt"} or not captions.is_file():
                    raise ValueError("Selecciona un archivo local .vtt o .srt.")
                if len(videos) > 1:
                    raise ValueError("Importa las pistas de un solo vídeo cada vez.")
                items = [emit(captions, out, videos[0][0] if videos else 1, "imported_captions", args.lang)]
            elif local_file is not None:
                info = probe(local_file, "ffprobe")
                audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
                items = from_local([(1, local_file, audio)], stage, out, args)
            elif args.media_dir and not videos:
                items = [{"status": "no_video", "reason": "La carpeta verificada no contiene vídeos."}]
            else:
                items = from_platform(source, stage, out, args, videos)
        complete = sum(i["status"] == "complete" for i in items)
        pending = [i for i in items if i["status"] not in {"complete", "no_audio"}]
        media_verified = media_status in {None, "complete", "selection_complete"}
        status = "complete" if complete and not pending and media_verified else "partial" if complete else "unavailable"
        write_json(out / "transcript.json", {
            "platform": source.platform if source else "local",
            "id": source.code if source else None,
            "status": status, "media_status": media_status, "items": items,
        })
        print(f"{out} — {status} · {complete} transcripciones")
        for item in items:
            print(", ".join(item.get("files", [])) or item.get("reason") or item["status"])
        return 0 if status == "complete" else 2
    except (ValueError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except subprocess.SubprocessError:
        print("Error: falló el proceso de subtítulos o transcripción.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
