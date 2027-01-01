# 🎵 MP3 管理器

一个面向本地音乐收藏的 Windows 桌面管理工具，集成了**音乐库整理、歌词封面批量补全、格式转换、视频转 AMV、在线搜歌**等功能。

![Version](https://img.shields.io/badge/version-v1.0.0-e63946)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
![Python](https://img.shields.io/badge/Python-3.x-3776ab)
![Built with](https://img.shields.io/badge/built%20with-NiceGUI%20%2B%20ffmpeg-orange)
![AI](https://img.shields.io/badge/%F0%9F%A4%96-AI%20%E6%B7%B1%E5%BA%A6%E5%8F%82%E4%B8%8E%E5%BC%80%E5%8F%91-8a2be2)

---

## 界面预览

<!-- 截图后放到仓库的 screenshots/ 文件夹里，替换下面两张图 -->
<!-- 推荐两张：主界面（音乐库浏览）+ 播放页（歌词滚动） -->

| 音乐库 | 播放页 |
|---|---|
| ![音乐库](./screenshots/library.png) | ![播放页](./screenshots/player.png) |

## 快速开始

**你可以通过以下两种方式之一使用本项目：**

### 方式一：直接下载安装（推荐普通用户）

1. 前往 [**Releases**](../../releases) 页面，下载最新版本的 `MP3Manager_Setup.zip`。
2. 解压压缩包，运行里面的安装程序。
3. 安装完成后从开始菜单或桌面启动即可，**无需安装 Python**。

> 内置 `ffmpeg.exe`，安装程序已自动配好，开箱即用。

### 方式二：从源码运行（开发者）

1. **克隆项目**

   ```bash
   git clone https://github.com/LQuooooo/Music-Manager.git
   cd Music-Manager
   ```

2. **安装依赖**

   ```bash
   pip install nicegui pillow pywebview pywin32 send2trash fastapi
   ```

3. **运行程序**

   ```bash
   python app.py
   ```

## 功能特性

- **📚 音乐库管理** — 支持 mp3 / flac / m4a / wav / ogg / opus / aiff / wma / ape 等格式；文件夹式浏览；拖拽排序 + 自动编号重命名（歌词 `.lrc` 跟随改名）；标签与封面编辑、一键标准化 800×800 封面；文件名 ↔ 标签批量互转
- **🔍 歌词封面批量补全** — 网易云音乐 + LRCLIB 双源并发搜索，自动匹配缺失的歌词与封面，实时进度、随时取消
- **🎧 内置播放器** — 底部播放条 + 全屏播放页，滚动歌词（优先同名 `.lrc`）、封面氛围背景、进度条随意拖动
- **🛠 音频工具箱** — 格式转换、静音剪切、按秒/百分比截取、变速（可保持音高）、音量增益与归一化；批量处理与波形可视化编辑双模式；**视频转 AMV**（160×112 · 10fps，实测可在老式 MP4 播放器上播放）
- **🌐 在线音乐** — 网易云搜索、扫码登录、下载队列与命名模板（仅限账号有权访问的内容）；ccMixter 开放授权（CC）音乐下载；音频直链下载
- **🎨 界面定制** — Notion 风格布局，浅色/深色/跟随系统主题，多套调色盘 + 自选主题色，字号与布局均可调

## 打包分发

使用 PyInstaller 打包为单目录 exe，配合精简 nicegui 运行时可将体积压缩至 ~63MB（不含 ffmpeg）：

```bash
python -m PyInstaller --name MusicManager --windowed app.py
```

## 技术栈

| 组件 | 说明 |
|---|---|
| [NiceGUI 4.1](https://nicegui.io) + Quasar | 界面框架，StyleKit 定制主题 |
| pywebview | 轻量原生窗口，双击到可见 < 2 秒 |
| ffmpeg | 格式转换 / 音频编辑 / AMV 编码 |
| Pillow | 封面标准化、播放页氛围背景 |
| PyInstaller | 打包分发 |

<details>
<summary>🔧 开发调试开关</summary>

| 环境变量 | 用途 |
|---|---|
| `MP3_WIN_TRACE=<file>` | 输出启动时间线日志 |
| `MP3_WIN_DEBUG_PORT=<port>` | 开启 WebView2 远程调试端口 |
| `MP3_BUILD_DEPS=1` | 打包前预导入依赖检查 |

</details>

## 版本日志

**v1.0.0 - 2027.01.01 初始版本**

- 音乐库管理、标签与封面编辑、批量补全歌词封面
- 内置播放器与音频工具箱（含视频转 AMV）
- 在线搜歌下载（网易云 / ccMixter / 直链）
- 浅色/深色主题与界面定制

## 🤖 关于 AI 协作

本项目由 **AI 深度参与开发**：架构设计、界面实现、启动优化、打包链路与本文档（没错，你正在读的这份 README 也是 AI 写的 😄），均由 AI 与作者结对完成；产品定位、功能取舍与验收由作者主导。

## 反馈

遇到问题或有功能建议，欢迎 [提 Issue](../../issues)（请附上 Windows 版本、软件版本和相关报错截图）。

## 免责声明

### 1. 使用范围

- 本软件仅用于管理**个人拥有合法权利的本地音乐文件**，定位为**技术学习与研究工具，严禁任何形式的商业用途**。
- 在线下载功能（网易云音乐等）依赖用户本人账号的授权范围，**仅限下载你有权访问和保存的内容**；用户须自行遵守各平台服务条款与相关法律法规。
- **禁止传播**：用户不得将通过本软件获取的受版权保护的音频文件进行二次分发、上传至公共网络或用于任何侵犯版权方利益的行为。

### 2. 责任豁免

- 本软件的搜索与下载功能依赖第三方公开服务的可用性。若第三方网站改版、限制访问或产生法律纠纷，**开发者不承担因第三方服务变更导致的任何责任**。
- 若用户违反上述使用限制，将获取的内容用于商业盈利、公开传播等侵权场景，**由此产生的全部法律责任由用户自行承担**，开发者不承担任何连带责任。
- 本项目为**开源免费软件**，不包含任何收费功能。

### 3. 许可

本软件按 [MIT License](./LICENSE) 开源提供。**使用本软件即表示您已阅读、理解并同意上述免责声明的全部内容。**
