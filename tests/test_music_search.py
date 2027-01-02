import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music_search


class DownloadTests(unittest.TestCase):
    url = 'https://example.invalid/song.mp3'

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dest = Path(directory.name)

    def response(self, body, length=None):
        stream = io.BytesIO(body)
        stream.headers = {'Content-Type': 'audio/mpeg'}
        if length is not None:
            stream.headers['Content-Length'] = length
        return patch('music_search.urllib.request.urlopen', return_value=stream)

    def test_length_mismatch_preserves_existing_song_and_removes_partial(self):
        original = self.dest / 'song.mp3'
        original.write_bytes(b'original')
        for length in ('1000', '2', '0'):
            with self.subTest(length=length), self.response(b'data', length):
                with self.assertRaises(music_search.DownloadError):
                    music_search.download_file(self.url, self.dest)
                self.assertEqual(list(self.dest.iterdir()), [original])
                self.assertEqual(original.read_bytes(), b'original')

    def test_ccmixter_rejects_truncated_response(self):
        item = {'artist': 'Artist', 'title': 'Title', 'formats': {'mp3': self.url}}
        with self.response(b'data', '1000'), self.assertRaises(music_search.DownloadError):
            music_search.download_ccmixter_track(item, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_matching_or_unknown_length_allows_nonempty_download(self):
        for length in ('4', None, 'invalid', '-1'):
            with self.subTest(length=length), self.response(b'data', length):
                path = Path(music_search.download_file(self.url, self.dest))
                self.assertEqual(path.read_bytes(), b'data')

    def test_empty_response_is_not_published(self):
        with self.response(b''), self.assertRaises(music_search.DownloadError):
            music_search.download_file(self.url, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
