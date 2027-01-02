"""用真实 NiceGUI 构建页面。单独运行 python -B -m tests.smoke_app，不启动原生窗口。"""
import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import patch


async def check_page(base):
    import httpx2
    import webview  # noqa: F401  同时检查原生窗口依赖能否导入。
    from nicegui.testing import User

    import app

    library = base / '音乐库'
    library.mkdir()
    (library / '空白目录').mkdir()
    (library / '123.mp3').write_bytes(b'ID3')
    lyric = library / '123.lrc'
    lyric.write_bytes(b'test')
    app.APP_DIR = app.CONFIG_DIR = str(base)
    app.CONFIG_FILE = str(base / 'layout.json')
    app.CONFIG_POINTER = str(base / 'config_location.txt')
    app.ERROR_LOG_FILE = str(base / 'error.log')
    app.state.update(app.load_layout())
    app.state.update(folder_path=str(library), default_music_dir=str(library))

    # 在独立进程里保留导入 app 时注册的路由和共享脚本，直接通过 ASGI 请求页面。
    app.ui.run(app.root, show=False, native=False, reload=False, language='zh-CN')
    transport = httpx2.ASGITransport(app.ng_app)
    async with app.ng_app.router.lifespan_context(app.ng_app):
        async with httpx2.AsyncClient(transport=transport, base_url='http://test') as client:
            user = User(client)
            await user.open('/')
            for title in ('音乐库', '音频工具箱', '在线搜歌', '刷新列表', '一键加序号', '清除所有序号', '空白目录'):
                await user.should_see(title)
            assert app.state['mp3_files'] == ['123.mp3']
            assert app.state['media_flags'] == {'123.mp3': (True, False)}
            response = await client.get('/api/npinfo', params={'file': '123.mp3'})
            assert response.status_code == 200 and response.json()['lrc'] == 'test'
            with user:
                lyric.unlink()
                await app.refresh_list()
                # NiceGUI 会在后台重建卡片，等用户可见的标记变化后再核对缓存。
                await user.should_see(kind=app.ui.html, content=['123.mp3', '无歌词 · 无封面'])
                assert app.state['media_flags'] == {'123.mp3': (False, False)}
                lyric.write_bytes(b'test')
                await app.refresh_list()
                await user.should_see(kind=app.ui.html, content=['123.mp3', '有歌词 · 无封面'])
                assert app.state['media_flags'] == {'123.mp3': (True, False)}
            assert not Path(app.ERROR_LOG_FILE).exists()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory, \
            patch.object(tempfile, 'tempdir', directory), \
            patch.dict(os.environ, NICEGUI_USER_SIMULATION='true', MP3_WIN_CHILD='', MP3_PYD_BOOT='', MP3_WIN_TRACE=''), \
            patch('requests.sessions.Session.request', side_effect=AssertionError('意外联网')) as network:
        asyncio.run(check_page(Path(directory)))
        network.assert_not_called()
    print('页面加载、播放信息和歌词刷新检查通过')
