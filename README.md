# 乐聚 · 多源在线音乐聚合播放器

一个自己搭的在线音乐播放器：一次搜索同时打多个公开音源，自动挑出**能完整播放**的直链，点一下就听；再点一排标签（流行、怀旧、抖音、古风、电音、ACG…）直接连播同类音乐。

两套客户端，源码都在本仓库：

| 客户端 | 说明 |
| --- | --- |
| 电脑网页版 | `server.py` + `index.html`，纯 Python 标准库起一个本地服务，浏览器打开即用 |
| 安卓 App | `android/`，WebView 界面 + 原生 `MediaPlayer`，手机独立运行，不需要电脑 |

> 使用前请先读 [免责声明 DISCLAIMER.md](DISCLAIMER.md)。

## 功能

- **多源聚合搜索**：酷我、网易云同时检索，跨源同名曲合并去重，标出来源
- **自动挑可播源**：本曲源取直链失败，自动去其他源找同名可播版本，全失败才跳过
- **标签频道**：18 个品类标签，点一下载入该品类歌单并从头连播
- **完整播放器**：播放/暂停、上下首、拖动进度、音量记忆、顺序/单曲/随机
- **可播检测**：一键并发探测当前列表哪些真能放
- **本地代理拉流**：`/stream` 带 Range，可随意拖进度，规避跨域与防盗链
- **手机端**：单列布局 + 底部固定播放条，适配全面屏与刘海（`viewport-fit=cover` + 安全区）

## 电脑版：三步跑起来

1. 装 Python 3.8+（勾选加入 PATH）
2. 双击 `start.bat`（或在本目录执行 `python server.py`）
3. 浏览器自动打开 `http://127.0.0.1:8088/`；关掉黑窗口即停止服务

无第三方依赖，端口被占用会自动往后顺延到 8099。

## 安卓版：打包与安装

`android/` 里是不依赖 Gradle / Android Studio 的手工构建链（aapt2 → javac → d8 → zipalign → apksigner）：

```powershell
# 需要：JDK 17、Android SDK build-tools 34、platforms/android-34
pwsh -File android/build.ps1
```

脚本默认在 `C:\AndroidBuild` 下找 JDK 与 SDK（可改脚本顶部变量），产物输出到仓库上一级的 `乐聚.apk`。

- 包名 `com.yueju.music`，minSdk 21（Android 5.0+），targetSdk 34
- 架构：WebView 承载界面；原生 `MusicNative` 桥负责 ①代发 HTTP（带各平台 Referer/UA，天然绕开跨域）② `MediaPlayer` 播放（可带防盗链请求头，支持暂停/续播/seek/进度回调）
- 首次安装需允许「安装未知来源应用」

## 标签频道

| 标签 | 数据来源 |
| --- | --- |
| 🔥 流行热歌 / 📈 飙升榜 | 酷我飙升榜（300 首里挑免费曲）+ 流行关键词 |
| 🆕 新歌速递 | 酷我新歌榜 + 新歌关键词 |
| 📊 流行趋势 | 流行趋势榜 + 流行歌曲关键词 |
| 📻 怀旧经典 | 经典榜 + 经典老歌 / 怀旧金曲 / 老歌 |
| 🎬 抖音热歌 | 短视频热歌榜 + 抖音热歌 / 抖音热门 |
| 💬 热评共鸣 | 酷我热评榜 + 热门歌曲 / 情歌 |
| 🎤 KTV必点 | 钱柜KTV榜 + KTV 关键词 |
| 🏮 古风国风 | 古风音乐榜 + 古风 / 国风 |
| 🎛 电音派对 | 百威电音榜 + 电音 / DJ舞曲 |
| 🚗 车载嗨曲 | 车载嗨曲榜 + 车载音乐 |
| 🏃 跑步健身 | 跑步健身榜 + 跑步必听 |
| 🌙 哄睡轻音乐 | 宝宝哄睡榜 + 轻音乐 / 纯音乐 |
| 🌸 二次元ACG | ACG新歌榜 + 二次元 |
| 🎸 民谣 / 🤘 摇滚 / 🎧 说唱 / 🌆 粤语金曲 | 曲风关键词直搜 |

**只出能完整播放的曲目**：酷我接口对 VIP 曲目只返回 11 秒试听片段（`tpay=1`），所以构建频道时先按 `tpay=0` 过滤；榜单免费曲不够时，再用榜单曲名去搜同名的免费版 / 现场版 / 翻唱版补位（自动排除伴奏、片段、试听版）。频道结果缓存 1 小时。

## 接口

| 接口 | 说明 |
| --- | --- |
| `GET /api/search?kw=晴天&limit=30` | 多源搜索，返回合并去重后的列表与各源耗时 |
| `GET /api/tags` | 全部标签 |
| `GET /api/channel?key=douyin&limit=40` | 某标签的可播歌单 |
| `GET /api/url?item=<JSON>` | 取播放地址（带跨源回退），返回 `/stream?u=...` |
| `GET /api/probe?items=<JSON数组>` | 批量探测可播性 |
| `GET /api/sources` | 当前启用的音源 |
| `GET /stream?u=<base64>` | 音频流代理，支持 Range |

## 目录

```
server.py                 电脑版服务端（标准库 HTTP + 音源适配 + 音频代理）
index.html                电脑版前端（搜索 / 标签频道 / 播单 / 播放器）
start.bat                 Windows 一键启动
docs/USAGE.md             详细说明
DISCLAIMER.md             免责声明（务必先读）
android/
├─ build.ps1              免 Gradle 一键打包脚本
└─ app/src/main/
   ├─ AndroidManifest.xml
   ├─ java/com/yueju/music/MainActivity.java
   ├─ assets/index.html   手机端界面
   └─ res/drawable/ic_launcher.xml
```

## 已知限制

- 音源接口随平台调整可能失效，改 `server.py` 里的 `SOURCES` 即可换源/加源
- 酷我 VIP 曲目无法完整播放，频道里会被过滤或用免费版本替代
- 安卓包未在大量机型上验证，遇到闪退可用 `adb logcat` 抓日志

## 声明

本项目仅用于个人学习与技术研究，**不提供、不存储任何音乐文件**，所有音频均实时解析自各音乐平台公开接口的平台自有地址，版权归各平台及权利人所有。详见 [DISCLAIMER.md](DISCLAIMER.md)。
