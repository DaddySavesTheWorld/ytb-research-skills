"""Validate downloader inputs and keep generated files inside their output root.

Path checks reject existing links, including dangling links and Windows reparse
points. They assume another process is not concurrently replacing directories.
"""

import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlsplit


class SafetyError(ValueError):
    """An input or output path is unsafe or unsupported."""


_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}\Z")
_LANGUAGE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\Z")
_PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_CHANNEL_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
_CHANNEL_TABS = {"videos", "shorts", "streams"}


def _bad_characters(value):
    return any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)


def raw_video_id(value):
    """Return an exact 11-character ASCII YouTube video ID."""
    if not isinstance(value, str) or not _VIDEO_ID.fullmatch(value):
        raise SafetyError("Video ID must contain exactly 11 ASCII letters, digits, '-' or '_'.")
    return value


def language_tag(value):
    """Accept a language tag, never a path or yt-dlp language pattern."""
    if (not isinstance(value, str) or len(value) > 64 or not _LANGUAGE.fullmatch(value)
            or value.lower() == 'all'):
        raise SafetyError("Language must be a tag such as en, en-US or zh-Hans.")
    return value


def _youtube_url(value):
    if not isinstance(value, str) or not value:
        raise SafetyError("Expected an explicit HTTP or HTTPS YouTube URL.")
    if _bad_characters(value) or any(c.isspace() for c in value) or "\\" in value:
        raise SafetyError("URL must not contain whitespace, control characters or backslashes.")
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        raise SafetyError("URL contains an invalid percent escape.")
    try:
        decoded = unquote(value, errors="strict")
        parsed = urlsplit(value)
    except (ValueError, UnicodeError) as exc:
        raise SafetyError("Malformed YouTube URL.") from exc
    if _bad_characters(decoded) or "\\" in decoded:
        raise SafetyError("URL contains an encoded control character or backslash.")
    if parsed.scheme.lower() not in {"http", "https"}:
        raise SafetyError("YouTube URLs must use explicit http:// or https://.")
    # Exact netloc matching also rejects credentials, ports and trailing dots.
    host = parsed.netloc.lower()
    if host not in _CHANNEL_HOSTS | _SHORT_HOSTS:
        raise SafetyError("URL host must be YouTube, without credentials or a port.")
    if re.search(r"%(?:2f|5c)", parsed.path, re.IGNORECASE):
        raise SafetyError("URL path must not contain encoded path separators.")
    try:
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=100)
    except ValueError as exc:
        raise SafetyError("Malformed or excessively large URL query.") from exc
    return host, unquote(parsed.path, errors="strict"), query


def _one_query(query, key):
    values = query.get(key, [])
    if len(values) != 1:
        raise SafetyError(f"YouTube URL must have exactly one '{key}' parameter.")
    return values[0]


def video_id(value):
    """Extract a video ID only from a raw ID or an allowlisted YouTube URL."""
    if isinstance(value, str) and _VIDEO_ID.fullmatch(value):
        return value
    host, path, query = _youtube_url(value)
    if host in _SHORT_HOSTS:
        match = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", path)
        if match:
            return raw_video_id(match[1])
    elif path == "/watch":
        return raw_video_id(_one_query(query, "v"))
    else:
        match = re.fullmatch(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})/?", path)
        if match:
            return raw_video_id(match[1])
    raise SafetyError("Unsupported YouTube video URL path.")


def _channel_name(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 100 or value in {".", ".."}
            or any(c not in "._-" and unicodedata.category(c)[0] not in "LMN" for c in value)):
        raise SafetyError("Channel name must contain only letters, marks, numbers, '.', '_' or '-'.")
    return value


def _channel_route(path):
    """Return route kind, validated name and optional channel tab."""
    path = path[:-1] if path.endswith("/") else path
    parts = path.split("/")
    if not parts or parts[0] != "":
        raise SafetyError("Unsupported YouTube channel URL path.")
    parts = parts[1:]
    if parts and parts[0].startswith("@") and len(parts) in {1, 2}:
        kind, name, suffix = "handle", _channel_name(parts[0][1:]), parts[1:]
    elif len(parts) in {2, 3} and parts[0] in {"channel", "c", "user"}:
        kind, name, suffix = parts[0], parts[1], parts[2:]
        if kind == "channel":
            if not _CHANNEL_ID.fullmatch(name):
                raise SafetyError("Channel ID must be 'UC' followed by 22 ASCII ID characters.")
        else:
            _channel_name(name)
    else:
        raise SafetyError("Unsupported YouTube channel URL path.")
    if suffix and suffix[0] not in _CHANNEL_TABS:
        raise SafetyError("Unsupported YouTube channel tab.")
    return kind, name, suffix[0] if suffix else None


def channel_selector(value):
    """Return validated channels.list parameters for an ID, handle or URL."""
    if not isinstance(value, str) or not value:
        raise SafetyError("Expected a channel ID, handle or explicit YouTube channel URL.")
    if _CHANNEL_ID.fullmatch(value):
        return {"id": value}
    if "://" in value or value.startswith("//"):
        host, path, _ = _youtube_url(value)
        if host not in _CHANNEL_HOSTS:
            raise SafetyError("Channel URLs must use a youtube.com host.")
        kind, name, _ = _channel_route(path)
        if kind == "channel":
            return {"id": name}
        if kind != "handle":
            raise SafetyError("Channel API URLs must use /@handle or /channel/UC... .")
    else:
        name = value[1:] if value.startswith("@") else value
    return {"forHandle": "@" + _channel_name(name)}


def youtube_collection_url(value):
    """Canonicalize an allowlisted channel or playlist URL for yt-dlp."""
    host, path, query = _youtube_url(value)
    if host not in _CHANNEL_HOSTS:
        raise SafetyError("Collection URLs must use a youtube.com host.")
    if path in {"/playlist", "/watch"}:
        playlist = _one_query(query, "list")
        if not _PLAYLIST_ID.fullmatch(playlist):
            raise SafetyError("Playlist ID must be 1-128 ASCII letters, digits, '-' or '_'.")
        if path == "/watch":
            raw_video_id(_one_query(query, "v"))
        return f"https://www.youtube.com/playlist?list={playlist}"
    kind, name, suffix = _channel_route(path)
    path = "/@" + name if kind == "handle" else f"/{kind}/{name}"
    if suffix:
        path += "/" + suffix
    return "https://www.youtube.com" + quote(path, safe="/@")


def _path(value):
    try:
        text = os.fspath(value)
    except TypeError as exc:
        raise SafetyError("Output paths must be strings or Path objects.") from exc
    if not isinstance(text, str) or not text or _bad_characters(text):
        raise SafetyError("Output path is empty or contains control characters.")
    if os.name != "nt" and "\\" in text:
        raise SafetyError("Output paths must not contain backslashes.")
    path = Path(text)
    if ".." in path.parts:
        raise SafetyError("Output paths must not contain '..'.")
    if any(":" in part for part in path.parts if part != path.anchor):
        raise SafetyError("Output paths must not contain colon characters.")
    return path


def _reject_links(path):
    # Check ancestors before descendants so lstat never traverses a known link.
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SafetyError(f"Cannot inspect output path: {item}") from exc
        reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if stat.S_ISLNK(info.st_mode) or reparse:
            raise SafetyError(f"Output path must not use a symlink or junction: {item}")


def safe_path(root, *parts):
    """Return an absolute contained path without creating anything.

    Absolute arguments are allowed only when contained in root. All '..'
    components and existing symlinks/junctions are rejected before resolution.
    """
    base = Path(os.path.abspath(_path(root)))
    target = base.joinpath(*(_path(part) for part in parts))
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise SafetyError("Output path must stay inside its output root.") from exc
    _reject_links(base)
    _reject_links(target)
    if base.exists() and not base.is_dir():
        raise SafetyError("Output root must be a directory.")
    try:
        resolved_base = base.resolve()
        resolved_target = target.resolve()
        resolved_target.relative_to(resolved_base)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SafetyError("Resolved output path must stay inside its output root.") from exc
    return resolved_target


def ensure_dir(root, *parts):
    """Create a validated output directory and return its absolute path."""
    path = safe_path(root, *parts)
    if path.exists() and not path.is_dir():
        raise SafetyError(f"Output directory is not a directory: {path}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SafetyError(f"Cannot create output directory: {path}") from exc
    return safe_path(root, path)


def new_run_dir(root, *parts, prefix="run-"):
    """Create a unique, validated per-run directory below the given parent."""
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", prefix):
        raise SafetyError("Run prefix must contain only ASCII letters, digits, '-' or '_'.")
    parent = ensure_dir(root, *parts)
    try:
        path = tempfile.mkdtemp(prefix=prefix, dir=parent)
    except OSError as exc:
        raise SafetyError("Cannot create a unique output directory.") from exc
    return safe_path(root, path)


def atomic_write(root, path, data):
    """Atomically replace a contained file, without writing through hardlinks."""
    if not isinstance(data, (str, bytes)):
        raise SafetyError("File contents must be text or bytes.")
    payload = data.encode("utf-8") if isinstance(data, str) else data
    target = safe_path(root, path)
    if target.exists() and not target.is_file():
        raise SafetyError(f"Output file is not a regular file: {target}")
    parent = ensure_dir(root, target.parent)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".write-", dir=parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
        safe_path(root, target)
        os.replace(temporary, target)
        temporary = None
    except OSError as exc:
        raise SafetyError(f"Cannot write output file: {target}") from exc
    finally:
        if temporary is not None:
            os.unlink(temporary)
    return target
