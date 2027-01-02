"""临时曲库测试。替换窗口和页面组件，不启动 WebView 或本地服务。"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


ui_modules = {name: MagicMock() for name in (
    'nicegui', 'fastapi', 'fastapi.responses', 'win32clipboard', 'extra_pages', 'toolbox_page', 'PIL'
)}
if importlib.util.find_spec('mutagen') is None:
    # 此处只测试不依赖 Mutagen 的 MP3 文件头快路径。
    ui_modules['mutagen.id3'] = MagicMock()
with patch.dict(sys.modules, ui_modules), patch.dict(os.environ, MP3_WIN_CHILD='', MP3_PYD_BOOT=''):
    import app


async def inline_io(fn, *args):
    return fn(*args)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.library = self.base / '音乐库'
        self.library.mkdir()
        self.settings = self.base / 'settings'
        self.settings.mkdir()
        self.layout = self.settings / 'layout.json'
        self.pointer = self.settings / 'config_location.txt'
        self.enterContext(patch.multiple(
            app, state={**app.DEFAULT_LAYOUT, 'config_dir': str(self.settings), 'auto_renumber': True},
            APP_DIR=str(self.settings), CONFIG_DIR=str(self.settings), CONFIG_FILE=str(self.layout),
            CONFIG_POINTER=str(self.pointer), ERROR_LOG_FILE=str(self.base / 'error.log'),
            ui=MagicMock(), ui_refs={'path_label': MagicMock()}, run=SimpleNamespace(io_bound=inline_io),
            render_list=MagicMock(), render_editor=MagicMock(), asyncio=SimpleNamespace(sleep=AsyncMock()),
        ))
        app._switch_music_folder(str(self.library))

    def run_ui(self, action):
        # 模拟的 I/O 与界面事件都同步完成，不依赖本地套接字或真实事件循环。
        with self.assertRaises(StopIteration):
            action.send(None)

    def write(self, rel, contents=b'music'):
        path = self.library / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def snapshot(self):
        return {p.relative_to(self.library).as_posix(): p.read_bytes()
                for p in self.library.rglob('*') if p.is_file()}

    def test_existing_lyrics_block_only_conflicting_rename(self):
        self.write('old.mp3')
        self.write('old.lrc', b'original')
        self.write('new.lrc', b'other')
        self.write('a.mp3')
        app.load_mp3_files()
        count, failed, mapping = app.apply_renames([('old.mp3', 'new.mp3'), ('a.mp3', 'b.mp3')])
        self.assertEqual((count, failed, mapping), (1, [('old.mp3', 'new.mp3')], {'a.mp3': 'b.mp3'}))
        self.assertEqual(self.snapshot(), {
            'old.mp3': b'music', 'old.lrc': b'original', 'new.lrc': b'other', 'b.mp3': b'music',
        })

    def test_swap_audio_and_lyrics(self):
        for name in ('a.mp3', 'a.lrc', 'b.mp3', 'b.lrc'):
            self.write(name, name.encode())
        app.load_mp3_files()
        count, failed, _ = app.apply_renames([('a.mp3', 'b.mp3'), ('b.mp3', 'a.mp3')])
        self.assertEqual((count, failed), (2, []))
        self.assertEqual(self.snapshot(), {
            'a.mp3': b'b.mp3', 'b.mp3': b'a.mp3', 'a.lrc': b'b.lrc', 'b.lrc': b'a.lrc',
        })

    def test_rename_failure_rolls_back_staging_and_final_moves(self):
        for name in ('a.mp3', 'a.lrc', 'b.mp3', 'b.lrc'):
            self.write(name, name.encode())
        app.load_mp3_files()
        before = self.snapshot()
        rename = os.rename
        for fail_at in (2, 4, 6, 8):
            calls = 0

            def fail_once(src, dst):
                nonlocal calls
                calls += 1
                if calls == fail_at:
                    raise PermissionError('locked')
                rename(src, dst)

            with self.subTest(fail_at=fail_at), patch.object(os, 'rename', side_effect=fail_once):
                count, failed, _ = app.apply_renames([('a.mp3', 'b.mp3'), ('b.mp3', 'a.mp3')])
                self.assertEqual((count, len(failed)), (0, 2))
                self.assertEqual(self.snapshot(), before)

    def test_shared_lyrics_are_not_taken_from_other_format(self):
        for name in ('a.mp3', 'a.flac', 'a.lrc'):
            self.write(name)
        app.load_mp3_files()
        before = self.snapshot()
        self.assertEqual(app.apply_renames([('a.mp3', 'b.mp3')])[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_rename_cannot_give_lyrics_to_an_unrelated_song(self):
        for name in ('a.mp3', 'a.lrc', 'b.flac', 'c.mp3', 'd.LRC'):
            self.write(name, name.encode())
        app.load_mp3_files()
        before = self.snapshot()
        moves = [('a.mp3', 'b.mp3'), ('c.mp3', 'd.mp3')]
        count, failed, mapping = app.apply_renames(moves)
        self.assertEqual((count, mapping), (0, {}))
        self.assertCountEqual(failed, moves)
        self.assertEqual(self.snapshot(), before)

    def test_swap_with_only_one_lyric_moves_it_with_the_song(self):
        for name in ('a.mp3', 'b.mp3', 'b.lrc'):
            self.write(name, name.encode())
        app.load_mp3_files()
        count, failed, _ = app.apply_renames([('a.mp3', 'b.mp3'), ('b.mp3', 'a.mp3')])
        self.assertEqual((count, failed), (2, []))
        self.assertEqual(self.snapshot(), {
            'a.mp3': b'b.mp3', 'a.lrc': b'b.lrc', 'b.mp3': b'a.mp3',
        })

    def test_switching_library_clears_cut_and_copy(self):
        self.write('one.mp3', b'A')
        target = self.base / 'B'
        (target / 'sub').mkdir(parents=True)
        (target / 'one.mp3').write_bytes(b'B')
        for op in ('cut', 'copy'):
            with self.subTest(op=op):
                app._switch_music_folder(str(self.library))
                app.load_mp3_files()
                event = SimpleNamespace(args={'action': op, 'kind': 'song', 'path': 'one.mp3'})
                self.run_ui(app.handle_ctx_action(event))
                self.assertTrue(app.state['clip'])
                if op == 'cut':
                    with patch.object(app, 'pick_directory', return_value=str(target)):
                        self.run_ui(app.select_folder())
                else:
                    app.set_default_music_dir(str(target))
                self.assertIsNone(app.state['clip'])
                self.run_ui(app._ctx_paste('sub'))
                self.assertEqual((self.library / 'one.mp3').read_bytes(), b'A')
                self.assertEqual((target / 'one.mp3').read_bytes(), b'B')
                self.assertFalse((target / 'sub' / 'one.mp3').exists())

    def test_drag_only_renumbers_changed_folder_and_preserves_selection(self):
        for name in ('album/a.mp3', 'album/b.mp3', 'album/b.lrc', 'other/c.mp3'):
            self.write(name)
        app.load_mp3_files()
        app.state.update(current_dir='album', selected_file='album/b.mp3', checked_files={'album/a.mp3'})
        app.ui.run_javascript = AsyncMock(side_effect=[['album/b.mp3', 'album/a.mp3'], None])
        self.run_ui(app.on_sort_end(None))
        self.assertEqual(set(self.snapshot()), {
            'album/1. b.mp3', 'album/1. b.lrc', 'album/2. a.mp3', 'other/c.mp3',
        })
        self.assertEqual(app.state['selected_file'], 'album/1. b.mp3')
        self.assertEqual(app.state['checked_files'], {'album/2. a.mp3'})

    def test_flat_view_keeps_other_folders_unchanged(self):
        before = ['a/1.mp3', 'a/2.mp3', 'b/1.mp3', 'b/2.mp3']
        after = ['a/2.mp3', 'b/1.mp3', 'b/2.mp3', 'a/1.mp3']
        self.assertEqual(app._changed_order_files(before, after), ['a/2.mp3', 'a/1.mp3'])

    def test_drag_skips_occupied_lyric_and_keeps_other_renames(self):
        for name in ('a.mp3', 'a.lrc', 'b.mp3', '1. b.lrc'):
            self.write(name, name.encode())
        app.load_mp3_files()
        app.state.update(selected_file='b.mp3', checked_files={'a.mp3'})
        for song in app.state['mp3_files']:
            app.get_media_flags(song)
        app.ui.run_javascript.side_effect = [AsyncMock(return_value=['b.mp3', 'a.mp3'])(), None]
        self.run_ui(app.on_sort_end(None))
        self.assertEqual(self.snapshot(), {
            'b.mp3': b'b.mp3', '1. b.lrc': b'1. b.lrc',
            '2. a.mp3': b'a.mp3', '2. a.lrc': b'a.lrc',
        })
        self.assertEqual(app.state['mp3_files'], ['b.mp3', '2. a.mp3'])
        self.assertEqual(app.state['selected_file'], 'b.mp3')
        self.assertEqual(app.state['checked_files'], {'2. a.mp3'})
        self.assertEqual(app.state['media_flags'], {'b.mp3': (False, False), '2. a.mp3': (True, False)})
        self.assertEqual(app.ui.notify.call_args.kwargs['type'], 'warning')

    def test_disabled_numbering_updates_order_without_renaming(self):
        self.write('a.mp3')
        self.write('b.mp3')
        app.load_mp3_files()
        before = self.snapshot()
        app.state['auto_renumber'] = False
        app.ui.run_javascript = AsyncMock(return_value=['b.mp3', 'a.mp3'])
        self.run_ui(app.on_sort_end(None))
        self.assertEqual(app.state['mp3_files'], ['b.mp3', 'a.mp3'])
        self.assertEqual(self.snapshot(), before)

    def test_manual_numbering_and_clearing_preserve_numeric_titles_across_library(self):
        for name in ('123.mp3', '123.lrc', 'A/99.flac', 'A/99.lrc', 'B/song.mp3'):
            self.write(name, name.encode())
        app.load_mp3_files()
        app.state.update(current_dir='A', auto_renumber=False)
        original = self.snapshot()
        with patch.object(app, 'sync_order', return_value=True):
            self.run_ui(app.add_prefix())
        self.assertEqual(self.snapshot(), {
            '1. 123.mp3': b'123.mp3', '1. 123.lrc': b'123.lrc',
            'A/1. 99.flac': b'A/99.flac', 'A/1. 99.lrc': b'A/99.lrc',
            'B/1. song.mp3': b'B/song.mp3',
        })
        self.assertEqual(len(app.state['mp3_files']), 3)
        app.clear_prefix()
        self.assertEqual(self.snapshot(), original)
        app.clear_prefix()
        self.assertEqual(self.snapshot(), original)
        self.assertCountEqual(app.state['mp3_files'], ['123.mp3', 'A/99.flac', 'B/song.mp3'])

    def test_paste_in_same_library_still_moves_the_selected_file(self):
        self.write('one.mp3')
        self.write('sub/one.mp3', b'existing')
        app.load_mp3_files()
        app.state['clip'] = {'op': 'cut', 'paths': ['one.mp3']}
        self.run_ui(app._ctx_paste('sub'))
        self.assertIsNone(app.state['clip'])
        self.assertEqual(self.snapshot(), {'sub/one.mp3': b'existing', 'sub/one (2).mp3': b'music'})

    def test_incremental_refresh_tracks_added_removed_lyrics_and_changed_audio(self):
        song = self.write('song.mp3')
        self.write('unchanged.mp3')
        app.load_mp3_files()
        for rel in app.state['mp3_files']:
            self.assertEqual(app.get_media_flags(rel), (False, False))
        with patch.object(app, 'scan_media_flags', wraps=app.scan_media_flags) as scan:
            lyric = self.write('song.lrc')
            self.run_ui(app.refresh_list())
            self.assertEqual(app.get_media_flags('song.mp3'), (True, False))
            self.assertEqual(app.get_media_flags('unchanged.mp3'), (False, False))
            scan.assert_called_once_with('song.mp3')
            lyric.unlink()
            self.run_ui(app.refresh_list())
            self.assertEqual(app.get_media_flags('song.mp3'), (False, False))
            song.write_bytes(b'ID3\x03\x00\x00\x00\x00\x00\x08APICUSLT')
            self.run_ui(app.refresh_list())
            self.assertEqual(app.get_media_flags('song.mp3'), (True, True))

    def test_truncated_id3_preserves_external_lyrics(self):
        song = self.write('broken.mp3')
        for length in range(3, 10):
            song.write_bytes(b'ID3' + bytes(length - 3))
            self.assertEqual(app.audio_tags.scan_flags(song), (False, False))
        self.write('broken.lrc')
        self.assertEqual(app.audio_tags.scan_flags(song), (True, False))

    def test_single_scan_honors_depth_empty_folders_and_counts(self):
        for name in ('one.mp3', 'A/10.mp3', 'A/2.mp3', 'A/sub/3.mp3',
                     '.hidden/song.mp3', 'A/.hidden.mp3', 'A/__wb_tmp_1.mp3'):
            self.write(name)
        (self.library / 'empty').mkdir()
        app.state['read_depth'] = 1
        with patch.object(os, 'scandir', wraps=os.scandir) as scandir:
            app.load_mp3_files()
            self.assertEqual(app.direct_subdirs(), ['A', 'empty'])
            self.assertEqual(scandir.call_count, 3)
        self.assertEqual(app.state['mp3_files'], ['A/2.mp3', 'A/10.mp3', 'one.mp3'])
        self.assertEqual(app.dir_song_count('A'), 2)
        self.assertEqual(app.dir_song_count('empty'), 0)
        app.state['read_depth'] = 0
        app.load_mp3_files()
        self.assertEqual(app.dir_song_count('A'), 3)
        app.state.update(current_dir='A', read_subfolders=False)
        app.load_mp3_files()
        self.assertEqual(app.state['current_dir'], '')
        self.assertEqual(app.state['mp3_files'], ['one.mp3'])

    def test_refresh_retains_order_and_only_existing_selection(self):
        self.write('a.mp3')
        self.write('b.mp3')
        removed = self.write('c.mp3')
        app.load_mp3_files()
        app.state.update(mp3_files=['b.mp3', 'a.mp3', 'c.mp3'],
                         selected_file='c.mp3', checked_files={'a.mp3', 'c.mp3'})
        removed.unlink()
        self.write('0.mp3')
        app.load_mp3_files(keep_current_order=True)
        self.assertEqual(app.state['mp3_files'], ['b.mp3', 'a.mp3', '0.mp3'])
        self.assertEqual(app.state['checked_files'], {'a.mp3'})
        self.assertIsNone(app.state['selected_file'])

    def test_size_and_date_sort_reuse_scan_metadata(self):
        first = self.write('album/first.mp3', b'large')
        second = self.write('album/second.mp3', b's')
        os.utime(first, (1000000000, 1000000000))
        os.utime(second, (1000000100, 1000000100))
        app.state['read_sort'] = 'mtime'
        app.load_mp3_files()
        self.assertEqual(app.state['mp3_files'], ['album/second.mp3', 'album/first.mp3'])
        app.state['read_sort'] = 'size'
        app.load_mp3_files()
        self.assertEqual(app.state['mp3_files'], ['album/first.mp3', 'album/second.mp3'])

    def test_normal_save_failure_preserves_existing_layout(self):
        self.layout.write_bytes(b'original')
        with patch.object(os, 'replace', side_effect=PermissionError('locked')):
            self.assertFalse(app.save_layout())
        self.assertEqual(self.layout.read_bytes(), b'original')
        self.assertEqual(list(self.settings.iterdir()), [self.layout])

    def test_config_write_failure_keeps_old_layout_and_pointer(self):
        self.layout.write_bytes(b'original')
        target = self.base / 'new'
        replace = os.replace
        for failure in (target / 'layout.json', self.pointer):
            def fail_write(src, dst):
                if Path(dst) == failure:
                    raise PermissionError('read-only')
                replace(src, dst)

            with self.subTest(failure=failure), patch.object(os, 'replace', side_effect=fail_write):
                self.assertFalse(app.migrate_config_dir(str(target)))
                self.assertEqual(self.layout.read_bytes(), b'original')
                self.assertFalse(self.pointer.exists())
                self.assertEqual(app.CONFIG_FILE, str(self.layout))
                self.assertEqual(app.CONFIG_DIR, str(self.settings))
                self.assertEqual(app.state['config_dir'], str(self.settings))
                self.assertEqual(list(target.iterdir()), [])
                self.assertEqual(list(self.settings.iterdir()), [self.layout])

    def test_layout_migrates_there_and_back(self):
        self.assertTrue(app.save_layout())
        target = self.base / '新配置'
        self.assertTrue(app.migrate_config_dir(str(target)))
        self.assertFalse(self.layout.exists())
        self.assertEqual(app.resolve_config_dir(), str(target))
        self.assertEqual(json.loads((target / 'layout.json').read_text('utf-8'))['config_dir'], str(target))
        self.assertTrue(app.migrate_config_dir(str(self.settings)))
        self.assertFalse(self.pointer.exists())
        self.assertEqual(app.resolve_config_dir(), str(self.settings))
        self.assertEqual(app.load_layout()['config_dir'], str(self.settings))

    def test_configuration_does_not_overwrite_another_layout(self):
        self.assertTrue(app.save_layout())
        another = self.base / 'another'
        another.mkdir()
        (another / 'layout.json').write_bytes(b'other')
        self.assertFalse(app.migrate_config_dir(str(another)))
        self.assertEqual((another / 'layout.json').read_bytes(), b'other')
        self.assertTrue(self.layout.exists())
