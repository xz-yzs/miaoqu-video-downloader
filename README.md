# 秒取 MIAOQU

> 一个链接，取走全网视频。

粘贴链接 → 选清晰度 → 拿到本地文件。B 站、抖音、YouTube、小红书等 1000+ 站点，
4K 原画、批量下载、手机可用。

`Python 3.10+` · `FastAPI` · `yt-dlp` · 零数据库 · 零前端构建

![首页](docs/01-hero.jpg)

## 界面为什么长这样

- **输入框和结果在同一屏**：首页不再"先看广告、再滚动找功能"。抬头只占一行标题，紧接着就是工作台 —— 上面是输入框，下面左边是解析结果/成品，右边是下载队列。粘链接、看结果、点下载，全程不用滚。
- **蓝色负责"用"，金色负责"买"**：下载按钮一律电光蓝；所有和付费相关的入口（导航的解锁按钮、Pro 徽章、锁定的 4K 选项、价格卡）一律琥珀金。两条色彩线索不互相抢。
- **转化靠对比，不靠弹窗**：`值不值` 板块把"不升级"和"升级后"并排放，让差价自己说话；免费额度 ≤ 1 次时，导航胶囊和首屏提示同时转琥珀色。
- **签名元素**：胶片齿孔跑马灯、条形码式进度条、等宽数字、纸纹底 —— 不跟市面上的紫蓝渐变模板撞脸。

![价格与转化区](docs/04-pricing.jpg)

---

## 一句话说明它是怎么做到"万能"的

**不自己爬。** 核心能力全部来自开源项目 [yt-dlp](https://github.com/yt-dlp/yt-dlp)（十几万 star，
YouTube-dl 的活跃继任者，社区每天维护上千个站点的提取器）。本项目只做三件事：

1. 把 yt-dlp 的**结构化输出**变成画面（清晰度列表、封面、时长、进度）
2. 把"下载"变成一个**可排队、可取消、有进度**的服务端任务
3. 把"收费"变成一个**服务端强制校验**的权益系统

代码量最小化：yt-dlp 一行没改，只在外面包了一层很薄的 `app/ytdlp.py`（解析、下载、进度、取消都在里面）。
唯一的例外是抖音 —— 它的接口上了签名墙，我们用"本机浏览器替用户当一次访客"的方式，做到**无需用户提供 Cookie**，
见下一节。

---

## 抖音：为什么能不用用户给 Cookie

这是项目里唯一"没有用 yt-dlp"的地方，因为 2026 年的抖音把 web 接口全上了签名：

| 尝试过的路 | 结果 |
|---|---|
| yt-dlp 直连 `aweme/detail` | ❌ `Fresh cookies are needed` |
| 自己造 `s_v_web_id` / `ttwid` 游客 Cookie | ❌ `Blocked by ArgusSecurityPlugin Uifid Not Found` |
| 补上 uifid | ❌ `Signature Not Found`（还差 a_bogus 签名） |
| `iesdouyin` 分享页 SSR | ❌ 页面还在，但视频 JSON 已经不再内联 |
| 移动端 legacy 接口（snssdk / amemv） | ❌ 全部返回空 |
| **本机浏览器替用户当一次访客** | ✅ 拿到详情 JSON 与视频直链 |

所以 `app/browser.py` 做了一件事：**启动一个全新的临时 Chromium（独立 user-data-dir，不读用户任何登录态）**，
打开视频页，用 DevTools 协议把页面**自己请求到**的那条 `aweme/detail` 响应截下来，
再从 `aweme_detail.video` 里取 `play_addr` 与清晰度阶梯（1080/720/540）。

用户侧的感受是：**粘贴链接 → 直接下载**，全程无需提供 Cookie、不用授权、不动自己的账号。
代价是每次解析要多花 ~8 秒（启一次浏览器），以及本机需要有 Chrome 或 Edge —— Windows 自带 Edge。

![抖音解析与下载](docs/05-douyin.jpg)

---

## 摘要与字幕

下载完成后，同一张任务卡片上会多出「摘要」按钮。点开是一个右侧抽屉：上半部分是要点，下半部分是字幕全文，底部可以导出 SRT。

两个入口：结果面板的「生成摘要」，队列卡片的「摘要」。都打开同一个抽屉。

几条规则：

- 有字幕才能总结。拿不到字幕时，抽屉直接说明原因，并提示把 `cookies.txt` 放到项目根目录。B 站的字幕挂在登录态后面，不放 Cookie 基本取不到。
- 模型来源由你决定。右上角「设置」里填接口地址、模型名和 Key，摘要走模型生成；不填就用本地抽取式算法，界面标「本地算法」，不冒充模型输出。
- 配置只存本机 `data/settings.json`，接口返回时 Key 一律脱敏。
- 摘要按任务缓存，重复点开不再重新拉字幕、不再调用模型。
- 分 P 与合集：解析后顶部会列出分 P，点一下就能切换，下载和摘要都跟着当前那一段走。
- 没有做语音识别。无字幕的视频不做转录，这是明确的边界。

![摘要抽屉](docs/06-insight.jpg)

---

## 30 秒跑起来

```bash
# 1. 装依赖（任选其一）
python -m pip install -r requirements.txt
#    pip 不通时，用零 pip 的方式从 PyPI 直接拉 wheel：
python scripts/bootstrap_deps.py

# 2. 启动
python -m uvicorn app.main:app --port 8000

# 3. 打开
http://127.0.0.1:8000
```

Windows 用户也可以直接双击 **`run.bat`**（依赖装在项目内 `vendor/` 时会自动加载）。

想在手机上用：`run.bat lan`（或 `--host 0.0.0.0`），然后扫页面右下角的二维码。
iOS 存进「文件」App，安卓存进「下载」目录。

> 抖音需要本机有 Chrome 或 Edge —— Windows 自带 Edge，什么都不用装。
> 如果跑在容器 / 无浏览器的服务器里，其它站点照常，抖音会给出明确提示。

---

## 架构：为什么这么轻

```
浏览器（原生 HTML/CSS/JS，无构建）
        │  fetch JSON，1s 轮询进度
        ▼
FastAPI（app/main.py）
   ├─ 权益校验：免费额度 / 清晰度 / 时长 / 批量（全部服务端判定）
   ├─ 任务登记册（app/jobs.py）：字典 + 线程池，并发 2
   └─ yt-dlp 封装（app/ytdlp.py）：解析 / 下载 / 进度 / 取消
                │
                ▼
        yt-dlp（pip 包，未修改）
                │
                ▼
         源站 CDN ──→ data/downloads/<job_id>/成品.mp4
```

- **没有数据库**：任务在内存，成品在磁盘，每个成品旁边一个 `meta.json` 边车。
  重启后素材库靠扫描边车重建。
- **没有消息队列**：`ThreadPoolExecutor(max_workers=2)` 就是全部并发控制。
- **没有前端框架**：一个 HTML + 一个 CSS + 一个 JS，改完刷新即见。
- **进度用轮询**：比 SSE / WebSocket 少一半故障面，移动网络下更稳。

---

## 对 yt-dlp 的理解（这个项目真正的"内核"）

只用了它的公开接口，没有魔改：

| 我们用到的 | 用途 |
|---|---|
| `YoutubeDL(opts).extract_info(url, download=False)` | 解析页面，拿到 `info` 字典 |
| `info["formats"]` | 清晰度列表：`format_id / height / fps / vcodec / acodec / ext / filesize / dynamic_range` |
| `format` 选择器 `bv*[height<=1080]+ba/b[height<=1080]/b` | 视频流 + 音频流分别抓，再由 ffmpeg 合并 |
| `progress_hooks` | 实时进度：`downloaded_bytes / total_bytes / speed / eta` |
| `postprocessors`（`FFmpegExtractAudio`） | 仅音频导出为 MP3 |
| `outtmpl` + `windowsfilenames` + `trim_file_name` | 文件名安全（中文、非法字符、超长） |
| `paths.temp` | 分片先落临时目录，失败不留半个文件 |
| `cookiefile` / `cookiesfrombrowser` | 需要登录的高清流（B 站 1080P+、抖音、Vimeo） |
| `js_runtimes: {"node": {}}` | 新版 YouTube 提取器需要 JS 运行时 |
| `concurrent_fragment_downloads` / `retries` / `socket_timeout` | 弱网下不卡死 |

**几个踩过的坑，也是最好的学习点：**

1. **高清不是"抓得到"就行**：B 站免登录最高只有 384P/480P，1080P 要登录态。
   这不是工具的缺陷，是平台的策略 → 所以我们提供 `cookies.txt` 入口，并在 UI 上如实提示。
2. **音视频是两条流**：1080P 的 `format` 通常是 `video-only`，必须 ffmpeg 合并。
   所以 `imageio-ffmpeg` 把静态 ffmpeg 打进项目，用户不用装任何东西。
3. **进度会"倒退"**：视频流下完到 91%，音频流从 0% 重新算。对外只暴露单调递增的进度。
4. **很多站要 Cookie**：抖音、Vimeo 直接返回 "Fresh cookies are needed"。
   我们把这个英文错误翻译成人话，并给出可执行建议。

---

## 目录结构

```
免费视频下载器/
├─ app/
│  ├─ main.py            # 路由、权益校验、限流、安全响应头
│  ├─ ytdlp.py           # 和 yt-dlp 打交道的地方（解析/下载/进度/报错翻译）
│  ├─ douyin.py          # 抖音适配器：浏览器桥拿数据 + 原生 HTTP 下载
│  ├─ browser.py         # 浏览器桥：启本机 Chromium，用 CDP 截页面自己请求的数据
│  ├─ jobs.py            # 内存任务表 + 线程池 + 素材库
│  ├─ security.py        # SSRF 防护、URL 校验、滑动窗口限流
│  ├─ store.py           # 单文件持久化：计数、Pro 令牌
│  ├─ settings.py        # 模型配置存 data/settings.json，Key 脱敏
│  ├─ insight.py         # 字幕提取、本地摘要、LLM 摘要与翻译、摘要缓存
│  ├─ utils.py           # 体积/时长格式化、文件名清洗、取消异常
│  ├─ config.py          # 全部配置（环境变量覆盖）
│  └─ static/            # index.html / styles.css / app.js
├─ tests/run_all.py      # 22 个用例，零依赖运行器
├─ scripts/
│  ├─ bootstrap_deps.py  # 不用 pip 也能装依赖（下载 wheel 解压到 vendor/）
│  ├─ smoke_live.py      # 真实站点冒烟：解析→下载→下发
│  ├─ smoke_douyin.py    # 抖音免 Cookie 链路自测（需要本机浏览器）
│  └─ check_batch.py     # 批量与取消的验证脚本
├─ vendor/               # 依赖（可选，存在时自动加入 sys.path）
├─ data/                 # 下载成果 + 计数（运行时生成）
├─ run.bat / setup.bat
└─ requirements.txt
```

---

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/parse` | `{url}` → 标题/封面/时长/清晰度列表/字幕语言/权益标记 |
| POST | `/api/download` | `{url, quality, kind}` → `{job}`（服务端二次校验权益） |
| POST | `/api/batch` | `{urls[], quality}` → 批量入队（Pro，最多 10 条） |
| GET | `/api/jobs` · `/api/jobs/{id}` | 队列与单任务进度 |
| DELETE | `/api/jobs/{id}` | 取消（正在下载的会立即中断） |
| GET | `/api/library` | 已下载素材 |
| GET | `/api/file/{id}` | 成品下发（`Content-Disposition: attachment`，支持中文名） |
| GET | `/api/quota` | 今日剩余次数 / 是否 Pro / 限额 / AI 是否就绪 |
| POST | `/api/redeem` | 兑换 Pro 令牌（演示，不接真实支付） |
| GET / PUT | `/api/settings` | 模型配置：读取（Key 脱敏）、保存 |
| POST | `/api/settings/test` | 用当前配置发一次最小请求，验证连通 |
| GET | `/api/jobs/{id}/insight` | 按下载任务生成摘要，带缓存，可指定字幕语言 |
| GET | `/api/jobs/{id}/subtitle` | 导出该任务的 SRT 字幕 |
| POST | `/api/insight` | `{url, action: summary\|translate}` Pro 专属 |
| GET | `/api/qr?data=` | 手机扫码入口（SVG，纯 Python 生成） |
| GET | `/api/health` | 版本、ffmpeg、Cookie、并发 |

---

## 配置（全部可用环境变量覆盖）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MIAOQU_FREE_DAILY` | `3` | 免费用户每天下载次数 |
| `MIAOQU_FREE_MAX_HEIGHT` | `1080` | 免费最高清晰度 |
| `MIAOQU_FREE_MAX_DURATION` | `900` | 免费单视频最长秒数 |
| `MIAOQU_MAX_CONCURRENT` | `2` | 同时下载数 |
| `MIAOQU_PRO_CODE` | `MIAO-PRO-2026` | 演示兑换码 |
| `MIAOQU_PRO_DAYS` | `30` | 令牌有效期 |
| `MIAOQU_COOKIES_FILE` | `cookies.txt` | 放进项目根目录即自动启用 |
| `MIAOQU_COOKIES_BROWSER` | 空 | 直接从浏览器读 Cookie，如 `chrome` |
| `MIAOQU_BROWSER` | 自动探测 | 指定抖音桥用的浏览器路径；不填则依次找 Playwright Chromium → Edge → Chrome |
| `MIAOQU_LLM_API_KEY` | 空 | OpenAI 兼容接口的 Key；不配则摘要走本地算法 |
| `MIAOQU_LLM_BASE_URL` | `https://api.deepseek.com/v1` | 模型地址 |
| `MIAOQU_LLM_MODEL` | `deepseek-chat` | 模型名 |
| `MIAOQU_ALLOW_PRIVATE` | `0` | 仅测试用：允许访问本机地址 |

---

## 权益与"付费"：怎么做得既像真的、又不用真收钱

服务端是唯一的裁判，前端只负责展示（改 JS 提不了权）：

| | 免费 | Pro |
|---|---|---|
| 每天次数 | 3 | 不限 |
| 最高清晰度 | 1080P | 4K / HDR |
| 单视频时长 | ≤ 15 分钟 | 不限 |
| 批量 | 1 条 | 10 条 / 次 |
| 仅音频 MP3 | ✅ | ✅ |
| AI 摘要 / 字幕翻译 | ❌ | ✅ |

- 不接真实支付（合规风险 + 没有支付资质），用**兑换码**签发本地 Pro 令牌。
- 令牌是服务端随机串，存在 `data/store.json`，带过期时间；请求带 `X-Miaoqu-Pro` 头。
- 兑换码常年有效：`MIAO-PRO-2026`。

---

## 测试

```bash
python tests/run_all.py          # 29 个用例，5 秒跑完，不依赖 pytest
python scripts/smoke_live.py     # 真实联网：解析 → 下载 → 下发（默认 B 站示例）
python scripts/smoke_douyin.py   # 抖音免 Cookie 全链路（需要本机有 Chrome/Edge）
```

覆盖四层：

1. **纯函数**：URL 校验（含 `javascript:`、内网、元数据地址）、清晰度归并、
   时长/体积格式化、英文报错翻译、VTT 字幕清洗、本地摘要排序、
   抖音链接识别与详情归一化（竖屏 1920 像素高要显示成 1080P）
2. **存储**：免费额度按 IP 计数与跨天、Pro 令牌签发与过期
3. **接口**：健康检查、坏链接 400、解析失败 422、4K 拦截 402、额度耗尽 402、
   兑换码 400/200、404 处理
4. **端到端（离线）**：用自带 ffmpeg 现场生成 2 秒测试视频 → 本地 HTTP 服务 → 
   `解析 → 入队 → 下载 → 进度 → /api/file 下发 → 素材库` 全链路，**不依赖外网**
   抖音另有一条独立冒烟：真实浏览器解析 → 直链下载 → 校验文件

```
结果：29 通过 / 0 失败 / 0 跳过
```

---

## 真实环境实测记录

| 场景 | 结果 |
|---|---|
| B 站 1080P 解析 | ✅ 3 秒返回标题/作者/时长/66.6MB 预估 |
| B 站 1080P 下载 + 合并 | ✅ 带 Cookie 时 32.2MB，未登录时 20.5MB |
| **B 站字幕与摘要（带 Cookie）** | ✅ 12 种字幕语言，520 字正文，本地摘要，SRT 175 行 |
| **抖音免 Cookie 解析** | ✅ 8.1 秒，标题/作者/封面/1080P·720P·540P 三档 |
| **抖音免 Cookie 下载** | ✅ 720P 3.9MB / 0.4 秒；1080P 6.0MB 也实测通过 |
| 免费额度 / 4K 拦截 | ✅ 402 并弹出升级弹窗 |
| 批量 3 条 + 全部取消 | ✅ 队列正确、取消即停 |
| 素材库 / 刷新后仍在 | ✅ 由 `meta.json` 重建 |
| 手机 390px 布局 | ✅ 单列、底部吸附 CTA、无横向滚动 |
| YouTube | ❌ 当前网络到 YouTube API 被重置（`WinError 10054`），代码路径正常，换网络/代理可解 |
| Vimeo | ⚠️ 平台要求登录 Cookie（错误信息已翻译成中文建议） |

> 失败也都如实呈现 —— 这个项目想演示的是"怎么把东西做对"，不是"假装一切都能下载"。

---

## 已知限制

- **不做**绕过 DRM、付费墙、私密内容的能力。
- 摘要依赖字幕。无字幕的视频不做语音识别，直接提示原因；B 站字幕需要 `cookies.txt`。
- 抖音单次解析约 8 秒（要启一次浏览器）；图文作品暂不支持（只做视频）。
- 抖音桥需要本机有 Chrome / Edge（Windows 自带 Edge）；没有浏览器时会给出明确提示。
- 无用户体系：额度按 IP，同一局域网多设备共用一份额度。
- 任务在内存里，进程重启后未完成的队列会消失（成品文件不丢）。
- 没有断点续传的"跨进程"恢复（yt-dlp 自己的 `.part` 续传在单次任务内有效）。
- 播放地址有时效性（B 站 / 抖音直链都有过期时间），请及时下载。

---

## 请尊重版权

本项目**仅供个人学习、技术研究与离线备份**。所有文件都由你本机的进程从源站直接获取，
本项目不托管、不缓存、不二次分发任何内容。请只下载你有权访问的内容，
不要用于搬运、商用或绕过平台付费；因使用方式产生的责任由使用者承担。

---

## 还能往哪走

- 换 SQLite：多用户、账号、订单（现在的 `store.py` 是刻意留的最小接口）
- 用 `ffmpeg` 做转码/压缩/截取封面
- 把轮询换成 SSE，任务进度推送到通知栏
- 接真实支付前先补：用户体系 → 订单 → 回调验签 → 退款
- 部署到公网前必做：鉴权、IP 限流上移到网关、对象存储、任务队列（Redis/Celery）

---

## 相关文档

- [项目总结](docs/项目总结.md)：做成了什么、三个技术难点、踩过的坑、复盘
- [测试报告](docs/test-report.txt)：最近一次自动化测试的完整输出
