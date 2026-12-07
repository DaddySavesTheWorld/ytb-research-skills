"""Downloader security regressions; all network and media processes are mocked."""

from contextlib import redirect_stderr, redirect_stdout
import csv
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import reel_fetch, thumbs


VIDEO_ID = 'dQw4w9WgXcQ'
PLAYLIST = 'https://www.youtube.com/playlist?list=PLsafe_123'
REEL = 'https://www.instagram.com/reel/ABC123/'


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'project'
        self.root.mkdir()
        self.outside = Path(self.temporary.name) / 'outside'
        self.outside.mkdir()

    def main(self, module, args):
        with patch.object(module, 'ROOT', self.root), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return module.main(args)

    def thumbnail_response(self):
        return io.BytesIO(b'image' * 600)

    def metadata(self, entries):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps({'entries': entries}))

    def test_import_does_not_process_argv_or_start_io(self):
        with patch.object(sys, 'argv', ['downloader', '--exec=bad']), patch('subprocess.run') as run, patch('urllib.request.urlopen') as request:
            importlib.reload(thumbs)
            importlib.reload(reel_fetch)
        run.assert_not_called()
        request.assert_not_called()

    def test_all_thumbnail_inputs_validated_before_io(self):
        bad_inputs = [
            'https://attacker.test/watch?v=' + VIDEO_ID,
            'https://youtube.com.attacker.test/watch?v=' + VIDEO_ID,
            'https://user@www.youtube.com/watch?v=' + VIDEO_ID,
            'https://www.youtube.com:443/watch?v=' + VIDEO_ID,
            'file:///tmp/' + VIDEO_ID, '../escape12', 'é' * 11,
        ]
        for invalid in bad_inputs:
            with self.subTest(invalid=invalid), patch('subprocess.run') as run, patch('urllib.request.urlopen') as request:
                self.assertEqual(self.main(thumbs, [VIDEO_ID, invalid]), 1)
                run.assert_not_called()
                request.assert_not_called()
                self.assertFalse((self.root / 'research').exists())

    def test_thumbnail_cli_rejects_options_and_bad_limits_before_io(self):
        for args in ([VIDEO_ID, '--max', '0'], [VIDEO_ID, '--max', '1001'],
                     [VIDEO_ID, '--max', 'not-a-number'], ['--exec=bad']):
            with self.subTest(args=args), patch('subprocess.run') as run, patch('urllib.request.urlopen') as request:
                with self.assertRaises(SystemExit):
                    self.main(thumbs, args)
                run.assert_not_called()
                request.assert_not_called()
        self.assertFalse((self.root / 'research').exists())

    def test_thumbnail_metadata_ids_are_not_paths_or_unicode(self):
        for identifier in ('../escape12', 'é' * 11, VIDEO_ID + '/x', None, 123):
            # Missing IDs are an ordinary unavailable-entry case; invalid present IDs fail.
            if identifier is None:
                continue
            with self.subTest(identifier=identifier), patch('subprocess.run', return_value=self.metadata([{'id': identifier}])) as run, patch('urllib.request.urlopen') as request:
                self.assertEqual(self.main(thumbs, [PLAYLIST]), 1)
                request.assert_not_called()
                self.assertFalse((self.root / 'research').exists())
                self.assertEqual(run.call_count, 1)

    def test_thumbnail_success_uses_safe_commands_and_formula_safe_csv(self):
        title = '=HYPERLINK("https://attacker.test","click")'
        with patch('subprocess.run', return_value=self.metadata([{'id': VIDEO_ID, 'title': title}])) as run, patch('urllib.request.urlopen', side_effect=lambda *args, **kwargs: self.thumbnail_response()) as request:
            self.assertEqual(self.main(thumbs, [PLAYLIST, '--max', '5']), 0)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], [sys.executable, '-m', 'yt_dlp'])
        self.assertIn('--ignore-config', command)
        self.assertIn('--no-playlist', command)
        self.assertEqual(command[-2:], ['--', PLAYLIST])
        self.assertFalse(run.call_args.kwargs.get('shell', False))
        self.assertEqual(request.call_args.args[0], f'https://i.ytimg.com/vi/{VIDEO_ID}/maxresdefault.jpg')
        output = self.root / 'research' / 'thumbnails'
        self.assertEqual((output / f'{VIDEO_ID}.jpg').read_bytes(), b'image' * 600)
        with (output / 'index.csv').open(newline='', encoding='utf8') as stream:
            rows = list(csv.reader(stream))
        self.assertEqual(rows[1][1], "'" + title)

    def test_formula_prefixes_are_neutralized_without_changing_plain_titles(self):
        for title in ('=1+1', '+1', '-1', '@SUM(A1)', '  =1', '\tformula', '\rformula', '\nformula'):
            with self.subTest(title=title):
                self.assertTrue(thumbs._spreadsheet_text(title).startswith("'"))
        self.assertEqual(thumbs._spreadsheet_text('An ordinary title'), 'An ordinary title')

    def test_thumbnail_output_directory_link_rejected_before_network(self):
        (self.root / 'research').mkdir()
        (self.root / 'research' / 'thumbnails').symlink_to(self.outside, target_is_directory=True)
        with patch('subprocess.run') as run, patch('urllib.request.urlopen') as request:
            self.assertEqual(self.main(thumbs, [VIDEO_ID]), 1)
            run.assert_not_called()
            request.assert_not_called()
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_thumbnail_file_and_index_links_rejected_before_network(self):
        output = self.root / 'research' / 'thumbnails'
        output.mkdir(parents=True)
        for filename in (f'{VIDEO_ID}.jpg', 'index.csv'):
            with self.subTest(filename=filename):
                linked = output / filename
                linked.symlink_to(self.outside / 'missing')
                with patch('subprocess.run') as run, patch('urllib.request.urlopen') as request:
                    self.assertEqual(self.main(thumbs, [VIDEO_ID]), 1)
                    run.assert_not_called()
                    request.assert_not_called()
                linked.unlink()
        self.assertFalse((self.outside / 'missing').exists())

    def test_thumbnail_metadata_target_link_is_rejected_before_image_fetch(self):
        output = self.root / 'research' / 'thumbnails'
        output.mkdir(parents=True)
        (output / f'{VIDEO_ID}.jpg').symlink_to(self.outside / 'missing')
        with patch('subprocess.run', return_value=self.metadata([{'id': VIDEO_ID}])) as run, patch('urllib.request.urlopen') as request:
            self.assertEqual(self.main(thumbs, [PLAYLIST]), 1)
            self.assertEqual(run.call_count, 1)
            request.assert_not_called()

    def test_thumbnail_atomic_write_does_not_modify_hardlink_source(self):
        original = self.outside / 'original'
        original.write_bytes(b'keep me')
        output = self.root / 'research' / 'thumbnails'
        output.mkdir(parents=True)
        os.link(original, output / f'{VIDEO_ID}.jpg')
        with patch('urllib.request.urlopen', side_effect=lambda *args, **kwargs: self.thumbnail_response()):
            self.assertEqual(self.main(thumbs, [VIDEO_ID]), 0)
        self.assertEqual(original.read_bytes(), b'keep me')

    def test_reel_allowlist_accepts_mobile_and_shortlinks(self):
        for url in (REEL, 'http://instagram.com/reel/a/', 'https://m.instagram.com/p/a/',
                    'https://www.tiktok.com/@creator/video/123', 'https://m.tiktok.com/v/123',
                    'https://vm.tiktok.com/ABC/', 'https://vt.tiktok.com/ABC/'):
            with self.subTest(url=url):
                self.assertTrue(reel_fetch.reel_url(url).startswith('https://'))

    def test_all_reel_inputs_validated_before_io(self):
        for invalid in ('file:///etc/passwd', 'ftp://www.instagram.com/reel/a/',
                        'https://instagram.com.attacker.test/reel/a/', 'https://evil.instagram.com/reel/a/',
                        'https://user@instagram.com/reel/a/', 'https://instagram.com:443/reel/a/',
                        'https://instagram.com:/reel/a/', 'https://instagram.com/reel/a/%0a',
                        'https://instagram.com/reel/a/\x85', 'https://instagram.com/reel/a/%ff',
                        'https://instagram.com/reel/a/%zz', 'https://instagram.com\\@attacker.test/reel/a/'):
            with self.subTest(invalid=invalid), patch('subprocess.run') as run:
                self.assertEqual(self.main(reel_fetch, [REEL, invalid]), 1)
                run.assert_not_called()
                self.assertFalse((self.root / 'research').exists())

    def test_reel_option_input_does_not_start_process(self):
        with patch('subprocess.run') as run:
            with self.assertRaises(SystemExit):
                self.main(reel_fetch, ['--exec=bad'])
            run.assert_not_called()

    def test_reel_metadata_id_cannot_escape_or_name_special_paths(self):
        for identifier in ('../escape', '/tmp/escape', '.', '..', 'a/b', 'a\\b',
                           'é', 'a' * 129, '', None, 123):
            result = subprocess.CompletedProcess([], 0, stdout=json.dumps({'id': identifier}))
            with self.subTest(identifier=identifier), patch('subprocess.run', return_value=result) as run:
                self.assertEqual(self.main(reel_fetch, [REEL]), 1)
                self.assertEqual(run.call_count, 1)
                self.assertFalse((self.root / 'research').exists())

    def test_reel_cache_and_run_directory_links_are_rejected(self):
        output = self.root / 'research' / 'reels' / 'safe-id'
        output.mkdir(parents=True)
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({'id': 'safe-id'}))
        for filename in ('video.mp4', 'runs'):
            with self.subTest(filename=filename):
                linked = output / filename
                linked.symlink_to(self.outside / 'missing', target_is_directory=filename == 'runs')
                with patch('subprocess.run', return_value=result) as run:
                    self.assertEqual(self.main(reel_fetch, [REEL]), 1)
                    self.assertEqual(run.call_count, 1)
                linked.unlink()
        self.assertFalse((self.outside / 'missing').exists())

    def test_reel_output_tree_link_rejected_before_metadata(self):
        (self.root / 'research').mkdir()
        (self.root / 'research' / 'reels').symlink_to(self.outside, target_is_directory=True)
        with patch('subprocess.run') as run:
            self.assertEqual(self.main(reel_fetch, [REEL]), 1)
            run.assert_not_called()

    def test_reel_nonregular_cache_is_rejected(self):
        cache = self.root / 'research' / 'reels' / 'safe-id' / 'video.mp4'
        cache.mkdir(parents=True)
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({'id': 'safe-id'}))
        with patch('subprocess.run', return_value=result) as run:
            self.assertEqual(self.main(reel_fetch, [REEL]), 1)
            self.assertEqual(run.call_count, 1)

    def test_reel_success_reuses_video_but_keeps_each_analysis_separate(self):
        commands = []

        def fake_run(command, **kwargs):
            commands.append((command, kwargs))
            if '-J' in command:
                return subprocess.CompletedProcess(command, 0, stdout=json.dumps({'id': 'safe-id', 'like_count': 12}))
            if '-o' in command:
                Path(command[command.index('-o') + 1]).write_bytes(b'cached video')
            else:
                Path(command[-1].replace('%03d', '001')).write_bytes(b'analysis')
            return subprocess.CompletedProcess(command, 0)

        with patch('subprocess.run', side_effect=fake_run):
            self.assertEqual(self.main(reel_fetch, [REEL + '?tracking=yes']), 0)
            self.assertEqual(self.main(reel_fetch, [REEL]), 0)
        output = self.root / 'research' / 'reels' / 'safe-id'
        self.assertEqual((output / 'video.mp4').read_bytes(), b'cached video')
        runs = list((output / 'runs').glob('reel-*'))
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertEqual({path.name for path in run.iterdir()}, {'audio.mp3', 'contact.jpg', 'frames', 'meta.json'})
            self.assertTrue((run / 'frames' / '001.jpg').is_file())
            self.assertEqual(json.loads((run / 'meta.json').read_text())['url'], REEL)
        download_commands = [command for command, _ in commands if '-o' in command]
        self.assertEqual(len(download_commands), 1)
        for command, kwargs in commands:
            self.assertFalse(kwargs.get('shell', False))
            if command[0] == sys.executable:
                self.assertEqual(command[:3], [sys.executable, '-m', 'yt_dlp'])
                self.assertIn('--ignore-config', command)
                self.assertIn('--no-playlist', command)
                self.assertEqual(command[-2:], ['--', REEL])
            else:
                self.assertIn('-n', command)
                self.assertNotIn('-y', command)

    def test_bad_json_and_process_failures_return_clean_errors(self):
        for module, argument in ((thumbs, PLAYLIST), (reel_fetch, REEL)):
            with self.subTest(module=module.__name__), patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, stdout='not json')):
                self.assertEqual(self.main(module, [argument]), 1)
            with self.subTest(module=module.__name__), patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, ['yt_dlp'])):
                self.assertEqual(self.main(module, [argument]), 1)
        self.assertFalse((self.root / 'research').exists())


if __name__ == '__main__':
    unittest.main()
