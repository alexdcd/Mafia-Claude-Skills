#!/usr/bin/env python3
"""Descarga y verifica las piezas multimedia de una publicación."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import errno
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

from sources import Source, identify
from video_mac import ensure_mac_mp4, probe


STAGED_NAME = re.compile(r"(\d+)-([0-9]+(?:_[0-9]+)?)\.(\w+)", re.ASCII)
IMAGE_SUFFIX = {"mjpeg": "jpg", "png": "png", "webp": "webp", "gif": "gif", "av1": "avif", "hevc": "heic"}
VIDEO_SUFFIX = {"mp4", "m4v", "mov", "webm", "mkv", "avi"}
ITEM_FIELDS = ["post_shortcode", "num", "media_id", "width", "height", "width_original",
               "height_original", "video_url", "_ytdl_manifest_data"]
POST_FIELDS = ["post_shortcode", "sidecar_shortcode", "count", "description", "username", "post_date", "audio_title"]
STATUSES = {
    "rate_limited": "La plataforma ha limitado las peticiones (HTTP 429).",
    "restricted": "La plataforma ha denegado el acceso o ha solicitado una comprobación.",
    "missing": "La plataforma indica que la publicación no está disponible.",
    "login_required": "La plataforma requiere una sesión válida (HTTP 401 o redirección a inicio de sesión).",
    "network_unavailable": "El entorno no pudo resolver o alcanzar la plataforma.",
    "temporary_error": "La plataforma o el servidor multimedia no respondió a tiempo.",
    "extractor_error": "El extractor no pudo recuperar todos los archivos.",
    "incomplete_source": "El extractor indicó que faltaban elementos en la respuesta de la plataforma.",
    "browser_required": "Abre la publicación en el navegador e importa sus medios con --browser-bundle.",
    "ok": "El motor terminó sin errores de descarga.",
}


def run(command: list[str], timeout: int | None = 180, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_json(path: Path, value: dict) -> None:
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        staged.replace(path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def classify(result: subprocess.CompletedProcess) -> str:
    diagnostic = result.stderr.lower()
    if re.search(r"\b429\b|too many requests|rate.limit", diagnostic):
        return "rate_limited"
    if re.search(r"\b403\b|captcha|challenge_required|checkpoint_required|private account|login_or_private", diagnostic):
        return "restricted"
    if re.search(r"\b404\b|notfounderror|media not found|post not found", diagnostic):
        return "missing"
    if re.search(r"\b401\b|accounts/login|login required|log(?:ged)?[ -]in|sign in|login page|registered users|authenticationerror", diagnostic):
        return "login_required"
    if re.search(r"nameresolutionerror|name or service not known|nodename nor servname|failed to resolve|network is unreachable", diagnostic):
        return "network_unavailable"
    if re.search(r"\b50[0234]\b|timed? ?out|timeout|connection reset", diagnostic):
        return "temporary_error"
    if "missing media in post" in diagnostic or "media unavailable" in diagnostic:
        return "incomplete_source"
    return "ok" if result.returncode == 0 else "extractor_error"


def invoke(command: list[str], attempts: list[dict], engine: str, env: dict | None = None,
           *, timeout: int | None = 180) -> str:
    for attempt in range(2):
        try:
            state = classify(run(command, timeout=timeout, env=env))
        except subprocess.TimeoutExpired:
            state = "temporary_error"
        attempts.append({"engine": engine, "result": state})
        if state != "temporary_error" or attempt:
            return state
        time.sleep(2)


def gallery_environment() -> dict | None:
    # Homebrew isolates each formula in a virtualenv. Let Gallery-dl use the
    # installed yt-dlp module for DASH only when both use the same Python ABI.
    yt_binary = shutil.which("yt-dlp")
    if not yt_binary:
        return None
    gallery_root = Path(shutil.which("gallery-dl")).resolve().parents[1]
    yt_root = Path(yt_binary).resolve().parents[1]
    cellar = gallery_root.parent.parent
    if cellar.name != "Cellar" or yt_root.parent.parent != cellar:
        return None
    python_lib = yt_root / "libexec" / "lib"
    for gallery_lib in (gallery_root / "libexec" / "lib").glob("python3.*"):
        yt_packages = python_lib / gallery_lib.name / "site-packages"
        if (yt_packages / "yt_dlp" / "__init__.py").is_file():
            return {**os.environ, "PYTHONPATH": str(yt_packages)}
    return None


def gallery(args, source: Source, work: Path, info: Path, attempts: list[dict]) -> str:
    instagram = source.platform == "Instagram"
    options = (
        {"audio": False, "previews": False} if instagram else
        {"quoted": False, "retweets": False, "cards": False, "size": "orig"}
    )
    post_fields = POST_FIELDS if instagram else ["tweet_id", "count", "content", "author", "date"]
    item_fields = ITEM_FIELDS if instagram else ["tweet_id", "num", "filename", "duration", "type", "extension"]
    file_key = "media_id" if instagram else "tweet_id"
    base = "{num:02}-{" + file_key + "}"
    options["postprocessors"] = [
        {"name": "metadata", "event": "post", "directory": str(info),
         "filename": "post.json", "include": post_fields},
        {"name": "metadata", "event": "prepare", "directory": str(info),
         "filename": base + ".json", "include": item_fields},
    ]
    category = "instagram" if instagram else "twitter"
    config = {
        "extractor": {category: options},
        "downloader": {"ytdl": {"forward-cookies": False}},
    }
    config_path = info / "gallery-config.json"
    write_json(config_path, config)
    command = ["gallery-dl", "--config-ignore", "--config-json", str(config_path), "--cache-file", ":memory:",
               "--retries", "0", "--http-timeout", "25", "-D", str(work),
               "-f", base + ".{extension}"]
    if args.slide:
        command += ["--filter", f"num == {args.slide}"]
    return invoke([*command, "--", source.url], attempts, "gallery-dl", gallery_environment())


def source_audio(manifest: str | None) -> bool | None:
    if not manifest:
        return None
    try:
        adaptations = list(ElementTree.fromstring(manifest).iterfind(".//{*}AdaptationSet"))
    except ElementTree.ParseError:
        return None
    if not adaptations:
        return None
    return any(
        element.get("contentType") == "audio" or element.get("mimeType", "").startswith("audio/")
        or element.get("codecs", "").startswith(("mp4a", "opus", "ac-3", "ec-3"))
        for adaptation in adaptations for element in adaptation.iter()
    )


def validate(path: Path, kind: str, expected_audio: bool | None = None) -> dict:
    data = probe(path, "ffprobe")
    streams = data.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if not videos:
        raise ValueError("falta el medio visual")
    video = videos[0]
    width, height = video.get("width", 0), video.get("height", 0)
    if width < 1 or height < 1:
        raise ValueError("dimensiones inválidas")
    codec = video.get("codec_name")
    result = {"kind": kind, "width": width, "height": height, "codec": codec}
    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
               "-map", f"0:{video['index']}"]
    if kind == "image":
        if codec not in IMAGE_SUFFIX or audios or path.suffix.lower() in {f".{ext}" for ext in VIDEO_SUFFIX}:
            raise ValueError("el archivo no es una imagen del carrusel")
        result["extension"] = IMAGE_SUFFIX[codec]
    else:
        duration = float(data.get("format", {}).get("duration", 0))
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("duración de vídeo inválida")
        if expected_audio is True and not audios:
            raise ValueError("falta el audio indicado por la fuente")
        command += ["-map", "0:a?"]
        result.update(duration_seconds=duration, fps=video.get("avg_frame_rate"),
                      has_audio=bool(audios), audio_codecs=[a.get("codec_name") for a in audios],
                      source_audio_expected=expected_audio, pixel_format=video.get("pix_fmt"),
                      extension=path.suffix.lower().lstrip("."))
    if run([*command, "-f", "null", "-"], timeout=None).returncode:
        raise ValueError("el contenido no se puede decodificar")
    return result


def place(source: Path, target: Path, checksum: str, previous: dict[str, str]) -> None:
    if target.exists():
        existing = digest(target)
        if existing == checksum:
            return
        if previous.get(target.name) != existing:
            raise ValueError("colisión con un archivo existente o editado")
    with tempfile.NamedTemporaryFile(dir=target.parent) as temporary:
        staged = Path(temporary.name + ".media")
        try:
            shutil.copy2(source, staged)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)


def collect_gallery(work: Path, info: Path, source: Source) -> tuple[dict, dict, list]:
    post = read_json(info / "post.json")
    instagram = source.platform == "Instagram"
    id_key = "post_shortcode" if instagram else "tweet_id"
    if str(post.get(id_key)) != source.code:
        return {}, {}, []
    specs = {}
    for path in info.glob("[0-9]*.json"):
        meta = read_json(path)
        index = meta.get("num")
        if str(meta.get(id_key)) == source.code and type(index) is int and 1 <= index <= 100:
            specs[index] = meta
    candidates = []
    for path in sorted(work.iterdir()):
        match = STAGED_NAME.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        index = int(match[1])
        meta = specs.get(index)
        file_key = "media_id" if instagram else "tweet_id"
        if meta and str(meta.get(file_key)) == match[2]:
            is_video = bool(meta.get("video_url")) if instagram else match[3].lower() in VIDEO_SUFFIX
            kind = "video" if is_video else "image"
            if not instagram and meta.get("filename"):
                meta["media_id"] = meta["filename"]
            candidates.append((index, path, kind, source_audio(meta.get("_ytdl_manifest_data")), meta))
    if not instagram:
        author = post.get("author") or {}
        post.update(description=post.get("content"), username=author.get("name") or author.get("nick"),
                    post_date=post.get("date"))
    return post, specs, candidates


def yt_command(source: Source) -> list[str]:
    command = ["yt-dlp", "--ignore-config", "--no-cache-dir", "--no-playlist", "--no-progress",
               "--retries", "0", "--fragment-retries", "0", "--extractor-retries", "0",
               "--socket-timeout", "20", "--playlist-items", "1", "--match-filters", "!is_live"]
    if source.platform == "YouTube" and shutil.which("node"):
        command += ["--js-runtimes", "node"]
    return command


def yt_video(source: Source, work: Path, attempts: list[dict]) -> tuple[dict, list]:
    work.mkdir(exist_ok=True)
    code = source.code
    command = [*yt_command(source), "--write-info-json", "--format", "bv*+ba/b",
               "-o", str(work / "asset.%(ext)s"), "--", source.url]
    if invoke(command, attempts, "yt-dlp", timeout=None) != "ok":
        return {}, []
    info = read_json(work / "asset.info.json")
    extracted_id = info.get("display_id") if source.platform == "X" else info.get("id")
    if extracted_id != code or info.get("_type") in {"playlist", "multi_video"}:
        return {}, []
    paths = [p for p in work.glob("asset.*") if p.suffix.lower().lstrip(".") in VIDEO_SUFFIX]
    if len(paths) != 1:
        return {}, []
    expected_audio = any(
        fmt.get("acodec") not in {"none", None} for fmt in info.get("formats", [])
    ) or None
    # A LinkedIn video extractor cannot confirm the number of other attachments.
    count = None if source.platform == "LinkedIn" else 1
    post = {"count": count, "title": info.get("title"), "description": info.get("description"),
            "username": info.get("uploader_id") or info.get("uploader"), "post_date": info.get("upload_date")}
    duration = info.get("duration")
    tolerance = 1.0 if type(duration) is int else 0.3
    return post, [(1, paths[0], "video", expected_audio,
                   {"duration": duration, "duration_tolerance": tolerance})]


def expected_size(post: dict, specs: dict, verify_count: int | None) -> tuple[int | None, str | None]:
    if verify_count:
        return verify_count, "confirmed_source_count"
    count = post.get("count")
    if type(count) is not int or not 1 <= count <= 100:
        return None, None
    # Gallery-dl may count a separate Instagram soundtrack in addition to the slides.
    if post.get("audio_title") and count != len(specs):
        return None, None
    return count, "extractor_post_metadata"


def import_browser(bundle: Path, staging: Path, code: str) -> tuple[dict, list, list]:
    manifest = read_json(bundle.expanduser())
    if manifest.get("shortcode") != code or not isinstance(manifest.get("items"), list):
        raise ValueError("El manifiesto del navegador debe corresponder al código de la publicación.")
    count = manifest.get("expected_count")
    if count is not None and (type(count) is not int or not 1 <= count <= 100):
        raise ValueError("El recuento observado en el navegador debe estar entre 1 y 100.")
    post = {"count": count, "description": manifest.get("caption"), "username": manifest.get("author"),
            "post_date": manifest.get("published_at")}
    candidates, errors, seen = [], [], set()
    for item in manifest["items"]:
        if not isinstance(item, dict):
            raise ValueError("Cada elemento del manifiesto debe incluir su posición, tipo y ruta.")
        index, kind = item.get("index"), item.get("kind")
        if type(index) is not int or not 1 <= index <= 100 or index in seen or kind not in {"image", "video"}:
            raise ValueError("Cada posición del manifiesto debe ser única y contener una imagen o un vídeo.")
        seen.add(index)
        meta = {"duration": item.get("duration") if kind == "video" else None}
        try:
            local = Path(item["path"]).expanduser().resolve()
            if not local.is_file():
                raise ValueError("falta el archivo multimedia")
            if kind == "video" and item.get("audio_path"):
                audio = Path(item["audio_path"]).expanduser().resolve()
                if not audio.is_file():
                    raise ValueError("falta el archivo de audio")
                staged = staging / f"browser-{index:02}.mp4"
                command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(local), "-i", str(audio),
                           "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", str(staged)]
                if run(command).returncode:
                    raise ValueError("no se han podido unir las pistas originales")
                expected_audio = True
            else:
                staged = staging / f"browser-{index:02}{local.suffix}"
                shutil.copy2(local, staged)
                expected_audio = item.get("source_audio_expected")
        except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
            errors.append({"index": index, "reason": "browser_import_failed"})
            continue
        candidates.append((index, staged, kind, expected_audio, meta))
    return post, candidates, errors


def published_at(value: str | None) -> str | None:
    if not value:
        return None
    try:
        if len(value) == 8 and value.isdigit():
            return date.fromisoformat(value).isoformat()
        timestamp = datetime.fromisoformat(value)
        return timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def deliver(args, folder: Path, candidates: list, previous: dict) -> tuple[list[dict], list[dict]]:
    items, errors = [], []
    old_files = {item["file"]: item["sha256"] for item in previous.get("items", [])}
    for index, path, kind, expected_audio, meta in candidates:
        if args.slide and index != args.slide:
            continue
        try:
            properties = validate(path, kind, expected_audio)
            if expected_duration := meta.get("duration"):
                deviation = abs(properties["duration_seconds"] - expected_duration)
                if deviation > max(meta.get("duration_tolerance", 0.3), expected_duration * 0.002):
                    raise ValueError("la duración muestra que faltan fragmentos")
        except (ValueError, OSError, TypeError, subprocess.SubprocessError):
            # Discard a corrupt cache entry so a later run can fetch it again.
            # A downloaded clip missing its source audio is likewise incomplete.
            path.unlink(missing_ok=True)
            errors.append({"index": index, "reason": "invalid_media_or_missing_source_audio"})
            continue
        try:
            digest_source = digest(path)
            if kind == "video" and args.mac:
                with tempfile.TemporaryDirectory(dir=folder, prefix=".mac-") as staging:
                    local = Path(staging) / path.name
                    shutil.copy2(path, local)
                    ready = ensure_mac_mp4(local, "ffmpeg", "ffprobe")
                    if (Path(staging) / ".originales").exists():
                        backup = folder / ".originales"
                        backup.mkdir(mode=0o700, exist_ok=True)
                        original_name = f"{index:02}-{digest_source[:12]}{path.suffix}"
                        place(path, backup / original_name, digest_source, {})
                    # A compatible input has already been decoded above.
                    if (Path(staging) / ".originales").exists():
                        properties = validate(ready, kind, expected_audio)
                    checksum = digest(ready)
                    name = f"{index:02}.mp4"
                    place(ready, folder / name, checksum, old_files)
            else:
                checksum = digest_source
                name = f"{index:02}.{properties['extension']}"
                place(path, folder / name, checksum, old_files)
        except (ValueError, OSError, RuntimeError, TypeError, subprocess.SubprocessError):
            errors.append({"index": index, "reason": "delivery_failed"})
            continue
        items.append({**properties, "index": index, "file": name, "sha256": checksum,
                      "media_id": str(meta["media_id"]) if meta.get("media_id") is not None else None,
                      "source_original_width": meta.get("width_original") or None,
                      "source_original_height": meta.get("height_original") or None})
    return sorted(items, key=lambda item: item["index"]), errors


def summarize(result: dict) -> None:
    print(f"{result['output']} — {result['status']}")
    items = result["items"]
    images = sum(item["kind"] == "image" for item in items)
    print(f"{images} imágenes, {len(items) - images} vídeos")
    for item in items:
        detail = f", {item['duration_seconds']:.2f} s, audio {'sí' if item['has_audio'] else 'no'}" if "has_audio" in item else ""
        print(f"{item['file']} · {item['width']}×{item['height']}{detail}")
    if result.get("expected_count") is None:
        print("El número de elementos de origen sigue sin verificar.")
    if result["status"] not in {"complete", "selection_complete"}:
        if result["missing_indices"]:
            print("Posiciones pendientes: " + ", ".join(map(str, result["missing_indices"])))
        if result["attempts"] and result["attempts"][-1]["result"] != "ok":
            print(STATUSES[result["attempts"][-1]["result"]])


def download(args, folder: Path, cache: Path, source: Source) -> int:
    code = source.code
    manifest = folder / "metadata.json"
    previous = read_json(manifest)
    previous_items = previous.get("items", [])
    valid_names = isinstance(previous_items, list) and all(isinstance(item, dict) and re.fullmatch(r"[0-9]{2,3}\.[a-z0-9]{2,5}", item.get("file", ""))
                      for item in previous_items)
    if manifest.exists() and (previous.get("shortcode") != code or previous.get("schema") != 1
                              or previous.get("platform", "Instagram") != source.platform
                              or not valid_names):
        raise ValueError("El destino ya contiene otro metadata.json. Elige una carpeta distinta.")
    if previous_items and previous.get("requested_slide") != args.slide:
        raise ValueError("Usa otro destino para cambiar entre la publicación completa y una lámina.")
    fully_verified = (not args.browser_bundle and bool(previous_items)
                      and previous.get("status") in {"complete", "selection_complete"})
    if (fully_verified and previous.get("requested_slide") == args.slide and previous.get("mac") == args.mac
            and (args.expected_count is None or args.expected_count == previous.get("expected_count"))
            and all((folder / item["file"]).is_file() and digest(folder / item["file"]) == item["sha256"]
                    for item in previous["items"])):
        if previous.get("output") != str(folder):
            previous["output"] = str(folder)
            write_json(manifest, previous)
        summarize(previous)
        return 0

    attempts = []
    engine = source.engine
    if cache.is_symlink():
        raise ValueError("La carpeta de descarga temporal no puede ser un enlace simbólico.")
    cache.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="media-downloader-") as metadata_dir:
        info = Path(metadata_dir)
        if args.browser_bundle:
            engine = "browser"
            post, candidates, import_errors = import_browser(args.browser_bundle, info, code)
            specs, state = {}, "ok"
            attempts.append({"engine": engine, "result": state})
        else:
            post, specs, candidates, import_errors = {}, {}, [], []
            if engine == "gallery-dl":
                state = gallery(args, source, cache, info, attempts)
                post, specs, candidates = collect_gallery(cache, info, source)
                single_video = ((source.kind in {"reel", "tv"} and args.expected_count in {None, 1})
                                or (source.platform == "X" and args.expected_count == 1))
                if (not post and state in {"ok", "extractor_error"} and single_video
                        and args.slide in {None, 1} and shutil.which("yt-dlp")):
                    engine = "yt-dlp"
                    post, candidates = yt_video(source, info / "yt-dlp", attempts)
                    state = attempts[-1]["result"]
            elif engine == "yt-dlp":
                post, candidates = yt_video(source, info / "yt-dlp", attempts)
                state = attempts[-1]["result"]
            else:
                state = "browser_required"
                attempts.append({"engine": engine, "result": state})
        items, errors = deliver(args, folder, candidates, previous)
        errors.extend(import_errors)

    count, count_source = expected_size(post, specs, args.expected_count)
    if engine == "browser" and args.expected_count is None and count is not None:
        count_source = "browser_carousel_navigation"
    if (engine == "browser" and previous.get("engine") == "browser" and previous.get("status") == "partial"
            and count is not None and previous.get("expected_count") == count and previous.get("mac") == args.mac):
        imported_positions = {item["index"] for item in items} | {item["index"] for item in errors}
        for item in previous_items:
            existing = folder / item["file"]
            if item["index"] not in imported_positions and existing.is_file() and digest(existing) == item["sha256"]:
                items.append(item)
        items.sort(key=lambda item: item["index"])
    positions = [item["index"] for item in items]
    ids = [item["media_id"] for item in items if item["media_id"] is not None]
    target = [args.slide] if args.slide else list(range(1, count + 1)) if count else []
    same_order = positions == target and len(ids) == len(set(ids))
    if items and same_order and state == "ok" and not errors:
        status = "selection_complete" if args.slide else "complete"
    elif not items:
        status = "blocked" if state != "ok" else "failed"
    else:
        status = "partial" if target or errors or state != "ok" else "unverified"

    # Keep a verified result if a later request (for example a slide selection) could not replace it.
    if status in {"blocked", "failed"} and previous.get("items"):
        print(f"{folder} — {status}\n{STATUSES[attempts[-1]['result']]}")
        return 2
    retained = {item["file"] for item in items}
    if status in {"complete", "selection_complete"}:
        for item in previous.get("items", []):
            old = folder / item["file"]
            if old.name not in retained and old.is_file() and digest(old) == item["sha256"]:
                old.unlink()
    result = {
        "schema": 1, "shortcode": code, "platform": source.platform, "url": source.url,
        "original_url": args.url if source.platform == "Instagram" else source.url,
        "output": str(folder), "status": status, "engine": engine, "requested_slide": args.slide,
        "expected_count": count, "count_source": count_source, "missing_indices": sorted(set(target) - set(positions)),
        "title": post.get("title"), "caption": post.get("description"), "author": post.get("username"), "published_at": published_at(post.get("post_date")),
        "mac": args.mac, "attempts": attempts, "items": items, "errors": errors,
    }
    write_json(manifest, result)
    if status in {"complete", "selection_complete"}:
        for staged in cache.iterdir():
            if STAGED_NAME.fullmatch(staged.name.removesuffix(".part")) and staged.is_file():
                staged.unlink()
        if not any(cache.iterdir()):
            cache.rmdir()
    summarize(result)
    return 0 if status in {"complete", "selection_complete"} else 2


def positive(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("indica un valor de 1 a 100")
    return number


@contextmanager
def lock_destination(path: Path):
    with path.open("a+b") as lock:
        try:
            if sys.platform == "win32":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise ValueError("Ya hay una descarga en curso para este destino") from None
            raise
        # Closing the handle releases the lock. Keep the lock file in place so
        # another process cannot acquire a lock on a different file.
        yield


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output", type=Path, help="directorio exacto de salida")
    parser.add_argument("--slide", type=positive, help="índice de la única lámina solicitada")
    parser.add_argument("--expected-count", type=positive, help="recuento comprobado en la publicación")
    parser.add_argument("--browser-bundle", type=Path, help="manifiesto local de medios obtenidos en el navegador")
    parser.add_argument("--compatible-mp4", "--mac", dest="mac", action="store_true",
                        help="prepara MP4 H.264/AAC para macOS y Windows y conserva el original")
    parser.add_argument("--identify", action="store_true", help="muestra plataforma, identificador y URL sin descargar")
    args = parser.parse_args()
    if args.slide and args.expected_count and args.slide > args.expected_count:
        parser.error("--slide supera el recuento verificado")
    try:
        source = identify(args.url)
        if args.identify:
            print(json.dumps(vars(source), ensure_ascii=False))
            return 0
        if source.platform == "LinkedIn" and args.slide and not args.browser_bundle and args.expected_count != 1:
            raise ValueError("Verifica la posición de LinkedIn en el navegador e importa la lámina con --browser-bundle.")
        required = ["ffmpeg", "ffprobe"]
        if not args.browser_bundle and source.engine != "browser":
            required.append(source.engine)
        missing = [tool for tool in required if not shutil.which(tool)]
        if missing:
            raise ValueError(f"Faltan dependencias: {', '.join(missing)}")
        base = args.output or (Path.home() / "Downloads" / source.platform / source.code)
        # Selections use a subfolder by default so they cannot replace a full package.
        folder = (base / f"lamina-{args.slide:02}" if args.slide and args.output is None else base).expanduser().resolve()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        namespace = "instagram" if source.platform == "Instagram" else "media"
        with lock_destination(folder / f".{namespace}.lock"):
            return download(args, folder, folder / f".{namespace}-cache", source)
    except (ValueError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
