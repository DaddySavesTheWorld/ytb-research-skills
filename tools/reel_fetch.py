"""Download Instagram/TikTok clips into a checked cache and fresh analysis folders."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit, urlunsplit

if __package__:
    from .safety import atomic_write, ensure_dir, new_run_dir, safe_path
else:
    from safety import atomic_write, ensure_dir, new_run_dir, safe_path


ROOT = Path(__file__).absolute().parent.parent
REEL_HOSTS = frozenset({
    'instagram.com', 'www.instagram.com', 'm.instagram.com',
    'tiktok.com', 'www.tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com',
})


def reel_url(value):
    if not isinstance(value, str) or not value or re.search(r'%(?![0-9A-Fa-f]{2})', value):
        raise ValueError('invalid reel URL')
    try:
        decoded = unquote(value, errors='strict')
        parts = urlsplit(value)
    except (ValueError, UnicodeError) as error:
        raise ValueError('invalid reel URL') from error
    if any(ord(character) < 32 or 127 <= ord(character) <= 159
           or character.isspace() or character == '\\' for character in decoded):
        raise ValueError('invalid reel URL')
    if (parts.scheme not in ('http', 'https') or parts.netloc.lower() not in REEL_HOSTS
            or not parts.path or parts.path == '/'):
        raise ValueError('use an Instagram or TikTok clip URL without credentials or a port')
    return urlunsplit(('https', parts.netloc.lower(), parts.path, '', ''))


def _metadata_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value, re.ASCII):
        raise ValueError('invalid clip ID in remote metadata')
    return value


def _regular_file_or_missing(path):
    if path.exists() and not path.is_file():
        raise ValueError(f'cached video is not a regular file: {path}')


def fetch(link, root):
    # Reject a redirected output tree even before looking up metadata.
    output_root = safe_path(root, 'research', 'reels')
    if output_root.exists() and not output_root.is_dir():
        raise ValueError('reel output is not a directory')
    result = subprocess.run(
        [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist',
         '-J', '--no-warnings', '--', link],
        capture_output=True, text=True, encoding='utf8', check=True,
    )
    info = json.loads(result.stdout)
    if not isinstance(info, dict):
        raise ValueError('invalid clip metadata')
    identifier = _metadata_id(info.get('id'))
    output = safe_path(root, output_root, identifier)
    video = safe_path(root, output, 'video.mp4')
    _regular_file_or_missing(video)
    run = new_run_dir(root, output, 'runs', prefix='reel-')
    frames = ensure_dir(root, run, 'frames')

    if not video.exists():
        # A unique destination also prevents reuse of attacker-created .part files.
        pending = safe_path(root, run, 'video.mp4')
        subprocess.run(
            [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist',
             '-q', '--no-warnings', '--no-overwrites', '-f', 'mp4/best',
             '-o', str(pending), '--', link],
            check=True,
        )
        pending = safe_path(root, run, 'video.mp4')
        _regular_file_or_missing(pending)
        if not pending.is_file():
            raise ValueError('downloader did not produce a regular video file')
        video = safe_path(root, output, 'video.mp4')
        _regular_file_or_missing(video)
        os.replace(pending, video)

    video = safe_path(root, output, 'video.mp4')
    _regular_file_or_missing(video)
    audio = safe_path(root, run, 'audio.mp3')
    frame_pattern = safe_path(root, frames, '%03d.jpg')
    contact = safe_path(root, run, 'contact.jpg')
    base = ['ffmpeg', '-v', 'error', '-nostdin', '-n', '-i', str(video)]
    subprocess.run(base + ['-vn', str(audio)], check=True)
    subprocess.run(base + ['-vf', 'fps=1,scale=360:-2', str(frame_pattern)], check=True)
    subprocess.run(base + ['-vf', 'fps=1,scale=180:-2,tile=6x5', '-frames:v', '1', str(contact)], check=True)
    metadata = {key: info.get(key) for key in (
        'id', 'uploader', 'channel', 'upload_date', 'duration', 'view_count',
        'like_count', 'comment_count', 'description',
    )}
    metadata['url'] = link
    atomic_write(root, safe_path(root, run, 'meta.json'), json.dumps(metadata, indent=1, ensure_ascii=False))
    print(f'OK {identifier} -> {run}\nvideo: {video}')
    return run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('links', nargs='+', help='Instagram or TikTok clip URLs')
    args = parser.parse_args(argv)
    try:
        links = [reel_url(link) for link in args.links]
    except ValueError as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    failed = False
    for link in links:
        try:
            fetch(link, ROOT)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f'ERROR: {error}', file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
