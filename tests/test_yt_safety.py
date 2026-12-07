import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import safety, yt


VIDEO = 'dQw4w9WgXcQ'


class InputValidationTests(unittest.TestCase):
    def test_supported_video_links(self):
        values = [VIDEO, f'https://youtu.be/{VIDEO}?t=30',
                  f'https://www.youtube.com/watch?v={VIDEO}&list=PL123',
                  f'http://youtube.com/watch?feature=share&v={VIDEO}',
                  f'https://m.youtube.com/shorts/{VIDEO}',
                  f'https://music.youtube.com/watch?v={VIDEO}',
                  f'https://youtube.com/embed/{VIDEO}',
                  f'https://youtube.com/live/{VIDEO}#t=10']
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(safety.video_id(value), VIDEO)

    def test_malformed_inputs_and_lookalike_hosts(self):
        values = ['', '../outside', '/tmp/outside', r'C:\photos', VIDEO + 'extra',
                  'é' * 11, f'https://example.com/?v={VIDEO}',
                  f'https://youtube.com.attacker.example/watch?v={VIDEO}',
                  f'https://www.youtube.com@attacker.example/watch?v={VIDEO}',
                  f'https://user@youtube.com/watch?v={VIDEO}',
                  f'https://youtube.com:443/watch?v={VIDEO}',
                  f'file://youtube.com/watch?v={VIDEO}',
                  f'//youtube.com/watch?v={VIDEO}',
                  f'https://youtube.com/watch?v={VIDEO}&v={VIDEO}',
                  f'https://youtu.be/{VIDEO}/extra',
                  'https://youtube.com/watch?v=%2e%2e%2foutside',
                  f'https://you\ntube.com/watch?v={VIDEO}',
                  f'https://youtube.com\\@evil.example/watch?v={VIDEO}']
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                safety.video_id(value)

    def test_language_tags_are_not_paths_or_downloader_patterns(self):
        for value in ['en', 'es', 'pt-BR', 'zh-Hans', 'en-US']:
            with self.subTest(value=value):
                self.assertEqual(safety.language_tag(value), value)
        for value in ['', '..', '../en', 'en/../../other', r'en\other', 'en.*',
                      'en,all', 'all', 'ALL', '--exec', 'en\n', 'en us', 'en_US']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                safety.language_tag(value)

    def test_international_channel_handles_are_canonicalized(self):
        examples = [('https://www.youtube.com/@日本語/videos',
                     'https://www.youtube.com/@%E6%97%A5%E6%9C%AC%E8%AA%9E/videos'),
                    ('https://youtube.com/@caf%C3%A9', 'https://www.youtube.com/@caf%C3%A9')]
        for original, expected in examples:
            with self.subTest(original=original):
                self.assertEqual(safety.youtube_collection_url(original), expected)
        for value in ['@日本語', 'https://youtube.com/@%E6%97%A5%E6%9C%AC%E8%AA%9E/videos']:
            self.assertEqual(safety.channel_selector(value), {'forHandle': '@日本語'})


class FilesystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'research'

    def test_containment_rejects_absolute_and_relative_escape_without_creating_root(self):
        for value in ['../outside', self.base / 'outside', 'nested/../../outside']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                safety.safe_path(self.root, value)
        self.assertFalse(self.root.exists())

    def symlink(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError):
            self.skipTest('Symlink creation is unavailable')

    def test_rejects_symlinked_root_and_output_ancestors(self):
        outside = self.base / 'outside'; outside.mkdir()
        self.symlink(self.root, outside, directory=True)
        with self.assertRaises(ValueError):
            safety.ensure_dir(self.root, VIDEO)
        self.assertEqual(list(outside.iterdir()), [])
        self.root.unlink(); self.root.mkdir()
        self.symlink(self.root / VIDEO, outside, directory=True)
        with self.assertRaises(ValueError):
            safety.safe_path(self.root, VIDEO, 'video.mp4')

    def test_dangling_and_internal_symlinks_are_rejected(self):
        self.root.mkdir()
        self.symlink(self.root / 'dangling.txt', self.base / 'missing.txt')
        with self.assertRaises(ValueError):
            safety.atomic_write(self.root, self.root / 'dangling.txt', 'bad')
        self.assertFalse((self.base / 'missing.txt').exists())
        target = self.root / 'real'; target.mkdir()
        self.symlink(self.root / VIDEO, target, directory=True)
        with self.assertRaises(ValueError):
            safety.new_run_dir(self.root, VIDEO, 'runs')

    def test_atomic_replace_does_not_write_through_existing_hardlink(self):
        self.root.mkdir()
        outside = self.base / 'outside.txt'; outside.write_text('keep')
        dest = self.root / 'transcript_en.txt'
        try:
            os.link(outside, dest)
        except OSError:
            self.skipTest('Hardlinks are unavailable')
        safety.atomic_write(self.root, dest, 'new')
        self.assertEqual(outside.read_text(), 'keep')
        self.assertEqual(dest.read_text(), 'new')


class YouTubeCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'research'
        self.addCleanup(patch.stopall)
        patch.object(yt, 'REFS', self.root).start()

    def test_invalid_arguments_fail_before_network_or_filesystem_mutation(self):
        commands = [['watch', '../outside'], ['transcript', '/tmp/outside'],
                    ['video', VIDEO, '../outside'], ['comments', '../outside'],
                    ['watch', VIDEO, '--lang', '../../en'],
                    ['transcript', VIDEO, '--lang', 'en,all'],
                    ['watch', VIDEO, '--lang', 'all'],
                    ['transcript', VIDEO, '--lang', 'ALL'],
                    ['watch', VIDEO, '--every', 'nan'],
                    ['watch', VIDEO, '--every', 'inf'],
                    ['watch', VIDEO, '--every', '0'],
                    ['watch', VIDEO, '--every', '-1'],
                    ['watch', VIDEO, '--lang'],
                    ['watch', VIDEO, '--lang', 'en', '--lang', 'es'],
                    ['watch', VIDEO, '--unknown'], ['transcript', VIDEO, 'extra'],
                    ['channel', '--days', '1'], ['search', '--days', '1'],
                    ['channel', '--unknown'],
                    ['channel', '../outside'], ['search', 'topic', '--unknown'],
                    ['channel', '@example', '--days', '-1'],
                    ['channel', '@example', '--max', '0'],
                    ['channel', '@example', '--shorts', '--long'],
                    ['search', 'topic', '--max', '0'],
                    ['search', 'topic', '--days', '999999999']]
        with patch.object(yt, 'ytdlp') as downloader, patch.object(yt, 'api') as api, \
             patch.object(yt.subprocess, 'run') as command:
            for args in commands:
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                    self.assertNotEqual(yt.main(args), 0)
                    self.assertFalse(self.root.exists())
            downloader.assert_not_called(); api.assert_not_called(); command.assert_not_called()

    def test_direct_transcript_call_also_validates(self):
        with patch.object(yt, 'ytdlp') as downloader:
            for video, lang in [('../outside', 'en'), (VIDEO, '../en')]:
                with self.assertRaises(ValueError):
                    yt.transcript(video, lang)
            downloader.assert_not_called()
        self.assertFalse(self.root.exists())

    def cached_video(self):
        folder = self.root / VIDEO
        folder.mkdir(parents=True)
        (folder / 'video.mp4').write_bytes(b'cached video')
        return folder

    @staticmethod
    def fake_ffmpeg(command, **kwargs):
        dest = Path(command[-1].replace('%04d', '0001').replace('%03d', '001'))
        dest.write_bytes(b'generated frame')
        return subprocess.CompletedProcess(command, 0)

    def test_repeated_watch_preserves_old_frames_and_uses_distinct_run_directories(self):
        folder = self.cached_video()
        for name in ['frames', 'sheets']:
            (folder / name).mkdir()
            (folder / name / 'personal.jpg').write_bytes(b'keep')
        with patch.object(yt, 'ytdlp') as downloader, \
             patch.object(yt, 'transcript', return_value='hello'), \
             patch.object(yt.subprocess, 'run', side_effect=self.fake_ffmpeg) as ffmpeg, \
             contextlib.redirect_stdout(io.StringIO()):
            yt.cmd_watch([VIDEO]); yt.cmd_watch([VIDEO])
        downloader.assert_not_called()
        self.assertEqual(ffmpeg.call_count, 4)
        runs = list((folder / 'runs').glob('watch-*'))
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertTrue((run / 'frames' / '0001.jpg').is_file())
            self.assertTrue((run / 'sheets' / 'sheet_001.jpg').is_file())
        for name in ['frames', 'sheets']:
            self.assertEqual((folder / name / 'personal.jpg').read_bytes(), b'keep')

    def test_watch_symlinked_cache_or_runs_fails_before_downloading(self):
        folder = self.root / VIDEO; folder.mkdir(parents=True)
        outside = Path(self.tmp.name) / 'outside'; outside.mkdir()
        for name in ['video.mp4', 'transcript_en.txt', 'runs']:
            link = folder / name
            try:
                link.symlink_to(outside / name, target_is_directory=name == 'runs')
            except (OSError, NotImplementedError):
                self.skipTest('Symlinks are unavailable')
            with self.subTest(name=name), patch.object(yt, 'ytdlp') as downloader, \
                 patch.object(yt.subprocess, 'run') as ffmpeg, self.assertRaises(ValueError):
                yt.cmd_watch([VIDEO])
            downloader.assert_not_called(); ffmpeg.assert_not_called()
            link.unlink()
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list(folder.iterdir()), [])

    def test_download_uses_canonical_url_and_fresh_output(self):
        def download(*args):
            self.assertEqual(args[-2:], ('--', f'https://www.youtube.com/watch?v={VIDEO}'))
            out = Path(args[args.index('-o') + 1])
            self.assertEqual(out.parent.parent.name, 'runs')
            out.write_bytes(b'new video')
            return subprocess.CompletedProcess([], 0)
        with patch.object(yt, 'ytdlp', side_effect=download), \
             patch.object(yt, 'transcript', return_value='hello'), \
             patch.object(yt.subprocess, 'run', side_effect=self.fake_ffmpeg), \
             contextlib.redirect_stdout(io.StringIO()):
            yt.cmd_watch([f'https://youtu.be/{VIDEO}?t=30'])
        self.assertEqual((self.root / VIDEO / 'video.mp4').read_bytes(), b'new video')

    def test_failed_download_does_not_publish_cache(self):
        with patch.object(yt, 'ytdlp', return_value=subprocess.CompletedProcess([], 1)), \
             patch.object(yt.subprocess, 'run') as ffmpeg, self.assertRaises(ValueError):
            yt.cmd_watch([VIDEO])
        self.assertFalse((self.root / VIDEO / 'video.mp4').exists())
        ffmpeg.assert_not_called()

    def test_transcript_uses_current_download_and_reuses_validated_cache(self):
        folder = self.root / VIDEO; folder.mkdir(parents=True)
        (folder / 'subs.en.vtt').write_text('stale content')
        def captions(*args):
            output = str(args[args.index('-o') + 1]).replace('%(ext)s', 'en.vtt')
            Path(output).write_text('WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhello world\n')
            return subprocess.CompletedProcess([], 0)
        with patch.object(yt, 'ytdlp', side_effect=captions) as downloader:
            self.assertEqual(yt.transcript(VIDEO), '[0:00] hello world')
            self.assertEqual(yt.transcript(VIDEO), '[0:00] hello world')
            self.assertEqual(downloader.call_count, 1)
        self.assertEqual((folder / 'subs.en.vtt').read_text(), 'stale content')

    def test_transcript_rejects_symlinked_cache(self):
        folder = self.root / VIDEO; folder.mkdir(parents=True)
        outside = Path(self.tmp.name) / 'private.txt'; outside.write_text('private')
        try:
            (folder / 'transcript_en.txt').symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks are unavailable')
        with patch.object(yt, 'ytdlp') as downloader, self.assertRaises(ValueError):
            yt.transcript(VIDEO)
        downloader.assert_not_called()
        self.assertEqual(outside.read_text(), 'private')

    def test_downloader_ignores_external_configuration(self):
        with patch.object(yt.subprocess, 'run') as run:
            yt.ytdlp('--', f'https://www.youtube.com/watch?v={VIDEO}')
        argv = run.call_args.args[0]
        self.assertIn('--ignore-config', argv)
        self.assertIn('--no-playlist', argv)
        self.assertFalse(run.call_args.kwargs.get('shell', False))


if __name__ == '__main__':
    unittest.main()
