# 🎵 MP3 管理器

> 一款面向本地音乐收藏的 Windows 桌面管理工具：整理音乐库、批量补全歌词封面、转换音频格式、给老 MP3 播放器转 AMV 视频，一站搞定。

<!-- 建议在这里放一张主界面 GIF 动图（30 秒内，展示 浏览 → 编辑 → 播放 的完整流程）
![MP3 管理器主界面](docs/screenshot.gif)
-->

![Version](https://img.shields.io/badge/version-2027.01.01-e63946)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
![Python](https://img.shields.io/badge/Python-3.x-3776ab)
![Built with](https://img.shields.io/badge/built%20with-NiceGUI%20%2B%20ffmpeg-orange)
![AI](https://img.shields.io/badge/%F0%9F%A4%96-AI%20%E6%B7%B1%E5%BA%A6%E5%8F%82%E4%B8%8E%E5%BC%80%E5%8F%91-8a2be2)

---

## ✨ 功能特性

### 📚 音乐库管理
- **多格式支持**：mp3 / flac / m4a / wav / ogg / opus / aiff / wma / ape / wv / aac
- **文件夹式浏览**：目录卡片逐级进入，支持递归深度、排序方式、忽略隐藏文件等读取选项
- **拖拽排序 + 自动编号**：拖完自动按新顺序重命名（`1. 歌名`），同名 `.lrc` 歌词文件跟随改名；两阶段重命名防互相覆盖
- **标签编辑**：标题 / 歌手 / 专辑 / 流派直接改写
- **封面管理**：上传、Ctrl+V 粘贴剪贴板图片、一键标准化为 800×800 正方形 JPEG，支持全库批量标准化
- **文件名 ↔ 标签互转**：内置模板（`歌手 - 歌名`、`序号. 歌名`…），批量双向转换，先预览再应用

### 🔍 歌词封面批量补全
- 接入 **网易云音乐** 与 **LRCLIB** 双源并发搜索，按标签（缺失时按文件名）自动匹配最合适的候选
- 缺歌词的存同名 `.lrc`，缺封面的直接内嵌到音频标签
- 只处理缺失项，实时进度 + 逐曲日志，随时可取消

### 🎧 内置播放器
- 底部播放条 + 全屏播放页：滚动歌词（优先同名 `.lrc`，其次嵌入歌词）、封面氛围背景
- 音频流支持 HTTP Range，进度条随意拖动

### 🛠 音频工具箱（批量处理 / 可视化编辑双模式）
- **格式转换**：主流音频格式互转，支持从视频提取音轨
- **音频编辑**：静音剪切、按秒 / 按百分比截取、变速（可保持音高）、音量增益与响度归一化
- **可视化编辑**：直接在波形图上拖选区域操作
- **视频转 AMV**：标准 AMV 规格（160×112 · 10fps · ADPCM 22050Hz），实测可在老式 MP3/MP4 播放器上播放

### 🌐 在线音乐
- 网易云音乐搜索、扫码登录、下载队列与命名模板（仅下载账号有权访问的内容）
- ccMixter 开放授权（CC）音乐搜索与批量下载
- 音频直链下载

### 🎨 界面
- Notion 风格 F 型布局，信息密度高但不拥挤
- 浅色 / 深色 / 跟随系统三态主题，多套预设调色盘 + 自选主题色，字号缩放
- 侧栏宽度、分栏比例、封面大小、紧凑模式均可调，配置外置保存

---

## 📥 下载使用

前往 [**Releases**](../../releases) 页面下载最新版压缩包，解压后运行 `MusicManager.exe` 即可，无需安装 Python。

> 内置 `ffmpeg.exe`，解压后请保持 exe 与 `_internal`、`ffmpeg.exe` 在同一目录。

## 🚀 从源码运行

```bash
git clone <repo-url>
cd Music-Manager
pip install nicegui pillow pywebview pywin32 send2trash fastapi
python app.py
```

## ⚙️ 打包（可选）

使用 PyInstaller 打包为单目录 exe；仓库另附精简 nicegui 运行时生成脚本，可将体积压缩至 ~63MB（不含 ffmpeg）。

```bash
python -m PyInstaller --name MusicManager --windowed app.py
```

---

## 🧱 技术栈

| 组件 | 说明 |
|---|---|
| [NiceGUI 4.1](https://nicegui.io) + Quasar | 界面框架，StyleKit 定制主题 |
| pywebview | 轻量原生窗口（启动即显示，不等浏览器引擎完全预热） |
| ffmpeg | 格式转换 / 音频编辑 / AMV 编码 |
| Pillow | 封面标准化、播放页氛围背景 |
| PyInstaller | 打包分发 |

**启动优化**：窗口由独立子进程预先创建（只依赖 pywebview，不导入 NiceGUI），父进程服务就绪后直接接管窗口，双击到可见 < 2 秒。

<details>
<summary>🔧 开发调试开关</summary>

| 环境变量 | 用途 |
|---|---|
| `MP3_WIN_TRACE=<file>` | 输出启动时间线日志 |
| `MP3_WIN_DEBUG_PORT=<port>` | 开启 WebView2 远程调试端口 |
| `MP3_BUILD_DEPS=1` | 打包前预导入依赖检查 |

</details>

---

## 🤝 反馈

遇到问题或有功能建议，欢迎 [提 Issue](../../issues)（请附上 Windows 版本、软件版本和 `error.log` 相关片段）。

## 📄 免责声明

本工具仅用于管理**个人拥有合法权利的本地音乐文件**。在线功能（网易云下载等）请仅用于获取你有权访问和保存的内容，并遵守各平台服务条款与相关法律法规。请在适用法律允许的最大范围内，作者不对软件的使用承担任何责任。

## 🤖 关于 AI 协作

本项目由 **AI 深度参与开发**：架构设计、界面实现、启动优化、打包链路与本文档（没错，你正在读的这份 README 也是 AI 写的 😄），均由 AI 与作者结对完成；产品定位、功能取舍与验收由作者主导。

## License

[MIT](LICENSE)
