"""Download YouTube thumbnails into a checked, repository-local directory."""

import argparse
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request

if __package__:
    from .safety import atomic_write, ensure_dir, raw_video_id, safe_path, video_id, youtube_collection_url
else:
    from safety import atomic_write, ensure_dir, raw_video_id, safe_path, video_id, youtube_collection_url


ROOT = Path(__file__).absolute().parent.parent
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def _maximum(value):
    number = int(value)
    if not 1 <= number <= 1000:
        raise argparse.ArgumentTypeError('--max must be between 1 and 1000')
    return number


def _input(value):
    try:
        return 'collection', youtube_collection_url(value)
    except ValueError:
        return 'video', video_id(value)


def _regular_file_or_missing(path):
    if path.exists() and not path.is_file():
        raise ValueError(f'output is not a regular file: {path}')


def _spreadsheet_text(value):
    """Keep remote titles as text when index.csv is opened in a spreadsheet."""
    if not isinstance(value, str):
        raise ValueError('thumbnail title must be text')
    if value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def download(inputs, maximum, root):
    output = safe_path(root, 'research', 'thumbnails')
    if output.exists() and not output.is_dir():
        raise ValueError('thumbnail output is not a directory')
    index = safe_path(root, output, 'index.csv')
    _regular_file_or_missing(index)
    # Check direct targets before contacting either yt-dlp or the image host.
    for kind, value in inputs:
        if kind == 'video':
            _regular_file_or_missing(safe_path(root, output, f'{value}.jpg'))

    videos = []
    for kind, value in inputs:
        if kind == 'video':
            videos.append((value, ''))
            continue
        result = subprocess.run(
            [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist', '--flat-playlist',
             '-J', '--playlist-end', str(maximum), '--no-warnings', '--', value],
            capture_output=True, text=True, encoding='utf8', check=True,
        )
        info = json.loads(result.stdout)
        if not isinstance(info, dict) or not isinstance(info.get('entries'), list):
            raise ValueError('invalid playlist metadata')
        for entry in info['entries'][:maximum]:
            if not isinstance(entry, dict):
                raise ValueError('invalid playlist entry')
            if entry.get('id') is None:
                continue
            identifier = raw_video_id(entry['id'])
            videos.append((identifier, _spreadsheet_text(entry.get('title') or '')))

    # Validate every metadata-derived filename before creating or downloading any file.
    targets = []
    for identifier, title in videos:
        destination = safe_path(root, output, f'{identifier}.jpg')
        _regular_file_or_missing(destination)
        targets.append((identifier, title, destination))
    ensure_dir(root, output)

    rows = []
    for identifier, title, destination in targets:
        for size in ('maxresdefault', 'sddefault', 'hqdefault'):
            try:
                with urllib.request.urlopen(
                    f'https://i.ytimg.com/vi/{identifier}/{size}.jpg', timeout=20,
                ) as response:
                    data = response.read(MAX_IMAGE_BYTES + 1)
            except (urllib.error.URLError, OSError):
                continue
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError('thumbnail exceeds the size limit')
            if len(data) > 2000:
                atomic_write(root, destination, data)
                rows.append((identifier, title, f'https://youtu.be/{identifier}', size))
                break
        else:
            print(f'no thumbnail for {identifier}')

    # Replace the index atomically instead of following a symlink or modifying a hardlink.
    index = safe_path(root, output, 'index.csv')
    _regular_file_or_missing(index)
    previous = index.read_text(encoding='utf8') if index.exists() else ''
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    if not previous:
        writer.writerow(['id', 'title', 'url', 'size'])
    elif not previous.endswith(('\n', '\r')):
        previous += '\n'
    writer.writerows(rows)
    atomic_write(root, index, previous + buffer.getvalue())
    print(f'{len(rows)} thumbnails saved in {output}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('links', nargs='+', help='YouTube video ID, video, playlist or channel URL')
    parser.add_argument('--max', type=_maximum, default=30, help='maximum entries per collection (1–1000)')
    args = parser.parse_args(argv)
    try:
        # Validate the entire command before network access or directory creation.
        inputs = [_input(link) for link in args.links]
        download(inputs, args.max, ROOT)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
