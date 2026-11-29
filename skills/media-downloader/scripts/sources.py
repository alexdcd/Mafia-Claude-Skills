"""Identify a single publication and choose its downloader."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import re
from urllib.parse import parse_qs, urlsplit, urlunsplit


@dataclass(frozen=True)
class Source:
    url: str
    platform: str
    code: str
    engine: str
    kind: str = "post"


def identify(url: str) -> Source:
    parts = urlsplit(url.strip())
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.netloc.lower() != parts.hostname.lower()):
        raise ValueError("Usa una URL HTTP(S) de publicación sin credenciales ni puerto.")
    host = parts.hostname.lower()
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in host.split(".")):
        raise ValueError("El dominio de la publicación no es válido.")
    path = parts.path.rstrip("/")

    if host in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        match = re.fullmatch(r"/(?:[\w.]+/)?(p|reels?|tv)/([A-Za-z0-9_-]{5,28})", path, re.ASCII)
        if not match:
            raise ValueError("Indica una publicación /p/, /reel/ o /tv/ de Instagram.")
        kind, code = match.groups()
        kind = "reel" if kind == "reels" else kind
        return Source(f"https://www.instagram.com/{kind}/{code}/", "Instagram", code, "gallery-dl", kind)

    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com", "mobile.x.com"}:
        match = re.fullmatch(r"/(?:[A-Za-z0-9_]+|i/web)/status/(\d{1,22})(?:/(?:photo|video)/\d+)?", path, re.ASCII)
        if not match:
            raise ValueError("Indica el enlace a una publicación individual de X (/status/).")
        code = match[1]
        return Source(f"https://x.com/i/web/status/{code}", "X", code, "gallery-dl")

    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        if path == "/watch" and host != "youtu.be":
            codes = parse_qs(parts.query).get("v", [])
            code = codes[0] if len(codes) == 1 else ""
        else:
            pattern = r"/([\w-]+)" if host == "youtu.be" else r"/(?:shorts|live|embed)/([\w-]+)"
            match = re.fullmatch(pattern, path, re.ASCII)
            code = match[1] if match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", code):
            raise ValueError("Indica un vídeo o Short individual de YouTube.")
        return Source(f"https://www.youtube.com/watch?v={code}", "YouTube", code, "yt-dlp", "video")

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        match = re.fullmatch(r"/(?:feed/update/urn:li:(?:activity|ugcPost|share):|posts/[^/]+-)(\d{1,22})(?:-[\w-]{4})?", path)
        if not match:
            raise ValueError("Abre el enlace compartido y usa la URL /posts/ o /feed/update/ de LinkedIn.")
        # The post slug and its suffix are needed for some public pages.
        return Source(f"https://www.linkedin.com{path}/", "LinkedIn", match[1], "yt-dlp")

    if host in {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}:
        match = re.fullmatch(r"/@[\w.-]+/(video|photo)/(\d{1,22})", path, re.ASCII)
        if match:
            engine = "yt-dlp" if match[1] == "video" else "browser"
            return Source(f"https://www.tiktok.com{path}", "TikTok", match[2], engine, match[1])

    if host in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"}:
        match = re.fullmatch(r"/(?:video/)?(\d{1,22})", path, re.ASCII)
        if match and not parts.query:
            return Source(f"https://vimeo.com/{match[1]}", "Vimeo", match[1], "yt-dlp", "video")

    # Other platforms use a local browser bundle. Keep their query string for page
    # identity, but do not send unknown URLs to a generic command-line extractor.
    canonical = urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))
    code = sha256(canonical.encode()).hexdigest()[:16]
    return Source(canonical, host, code, "browser")
