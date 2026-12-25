# agy-bili-watch

**一句话，让 AntiGravity（Gemini）极省额度地帮你看 B 站视频。**

直接传整段视频太烧额度，找现成工具又动不动要配 Cookie 或抽一堆图。这个小工具换了个更省钱的思路：**能看字幕就只看字（0 张图），需要看 PPT / 代码时再瞄一眼 B 站自带的进度条缩略图，最后只精准截 1–3 张清晰图。** 同时支持 **Skill 插件**（推荐，平时不看视频几乎零开销）和 **MCP** 两种接入方式。

> [!NOTE]
> 本项目完全由 **Google Antigravity** 编写（纯 AI 代码），本来是个人自用，顺手整理开源，后续更新随缘。
>
> **懒得自己折腾安装？** 直接把仓库丢给你的 AI Agent，让它照着 [AGENT_SETUP.md](AGENT_SETUP.md) 帮你装好就行。

---

## 怎么用

### 丢一个链接给 AI，它会怎么看视频、怎么自己截图？

装好之后，你在聊天框里直接发 B 站链接（`BV` / `av` / `b23.tv` 短链 / `?p=N` 多 P 都支持），AI 会按下面 3 步自己干活：

1. **先只拿文字，不看图**：AI 先跑一次本地脚本，把视频标题、简介和整理好的文字稿拿回来（配了小号就秒拉 B 站 AI 字幕；没配就拉 CC 字幕，再没有就用你本地的 Whisper 转成文字）。脚本会顺手把 B 站自带的进度条预览图下到缓存里，但此时 **AI 还不读图**。
2. **自己判断要不要“睁眼看图”**：AI 会看两件事——你的问题里有没有提到画面/图表/代码/截图，以及文字稿里有没有“看屏幕上这行字”“看这张榜单”之类的提示。如果是纯口播，文字已经够完整，AI 到这里直接回答（**0 张图，最省额度**）。
3. **需要看图时，AI 怎么精准定位并截图**：
   - 先读 1 张 B 站自带的进度条预览图（脚本已自动把 B 站接口的精确 `mm:ss` 时间戳印在每个小格左上角），一眼直接读出关键画面在第几分第几秒；
   - 如果关键画面停留太短、刚好落在预览图两格的缝隙里，AI 会去搜本地存好的精确 `.srt` 字幕，直接定位到 UP 主提到它的具体秒数；
   - 最后只针对找到的时间点定点截清晰图（**不下载整段视频**，支持 `--out` 直接导出到指定文件夹；一次截 3 张以上时还会顺手拼一张 `frames_preview.jpg` 预览图，AI 看 1 张图就能验收动画是否放完，省去反复读大图的额度）。

---

### 不同类型的视频，怎么给 AI 写提示词最稳？

因为 AI 是靠文字线索自己判断看不看图的，不同视频稍微换句问法，既省额度又不漏东西：

#### 1. 纯口播 / 访谈 / 科普（默认最省，0 张图）
> 帮我总结一下这个 B 站视频讲了啥：`https://www.bilibili.com/video/BV...`

直接问就行，AI 只看文字稿就够了。

#### 2. 教程 / 评测 / PPT / 代码（防漏看屏幕里的字）
> 看完这个视频做个总结，**顺便结合画面把关键图表/代码截出来**：`https://www.bilibili.com/video/BV...`

- **为什么建议加这一句**：如果 UP 主嘴上泛泛而谈，但屏幕悄悄贴了重要参数、公式或代码，你只问“总结一下”，AI 可能会觉得文字稿已经很完整而跳过看图。顺口带一句 **「结合画面/图表看」**，AI 就会固定先扫一眼预览图（只多花 1 张图的开销），稳稳防漏看。

#### 3. 无旁白纯录屏 / 彩蛋 / 一闪而过的画面
> 帮我看看 `03:10` 到 `03:30` 之间屏幕里具体是怎么操作的：`https://www.bilibili.com/video/BV...`

- **说明**：进度条预览图大约每 5–15 秒才有一格。对于**嘴上没提、画面又只闪过 2–3 秒**的内容（比如无旁白纯录屏），字幕和预览图都可能抓不到，这是省额度方案的天然边界——**直接告诉 AI 大致时间段，让它局部多截几张是最划算的办法**。

#### 4. 想在终端里手动跑
```bash
# 1. 拉取文字稿 + 带时间戳缩略图 + 弹幕（看过的视频会自动复用本地缓存；加 --cache-dir "./.bili_cache" 可将缓存留在当前工作区）
python -B bili_watch_cli.py --cache-dir "./.bili_cache" fetch "https://www.bilibili.com/video/BV1xx411c7mD"

# 2. 按指定时间点截清晰图（免下整片；可选 --out / --names 直接导出到目标文件夹）
python -B bili_watch_cli.py --cache-dir "./.bili_cache" frames "BV1xx411c7mD" --at "01:25,06:40"
python -B bili_watch_cli.py --cache-dir "./.bili_cache" frames "BV1xx411c7mD" --at "00:52,01:08,02:30" --out "./shots" --names "01_费率,02_总量,03_对比"

# 3. 检查本机依赖、语音模型和 Cookie 状态（不会打印密钥）
python -B bili_watch_cli.py check
```

**项目里自带了什么？**
- 1 个 Agent Skill：`bili-watch`（[SKILL.md](skills/bili-watch/SKILL.md)，主力推荐，平时不看视频几乎零开销）
- 1 套零第三方 Python 依赖的本地命令行工具（`fetch` / `frames` / `check`）
- 1 个可选的极简 MCP 入口（`bili_fetch` / `bili_frames`，方便给 Claude Desktop / Cursor 等客户端用）

---

## 怎么装（3 步搞定）

**开始前确认电脑上有这 3 个基础工具**：Python 3.10+、[yt-dlp](https://github.com/yt-dlp/yt-dlp)（`pip install yt-dlp`）、[ffmpeg](https://ffmpeg.org/)（Windows 可跑 `winget install Gyan.FFmpeg`）。不需要装其他 Python 包。

### 第一步：从 GitHub 下载安装

下面两条路任选其一：

#### 路线 A：按 Skill / AGY 插件装（✅ 已实测跑通，推荐）

1. 把仓库克隆到 Antigravity 插件目录（其他支持 Skill 的工具放到对应的 skills 目录）：
   ```powershell
   # Windows
   git clone https://github.com/jackleene/agy-bili-watch.git "$env:USERPROFILE\.gemini\config\plugins\bili-watch"
   cd "$env:USERPROFILE\.gemini\config\plugins\bili-watch"
   ```
   ```bash
   # macOS / Linux
   git clone https://github.com/jackleene/agy-bili-watch.git ~/.gemini/config/plugins/bili-watch
   cd ~/.gemini/config/plugins/bili-watch
   ```
2. 复制一份本机配置（`config.local.json` 已被 `.gitignore` 忽略，放心改）：
   ```powershell
   Copy-Item config.example.json config.local.json   # macOS/Linux 用 cp
   ```
3. 跑一下自检：
   ```bash
   python bili_watch_cli.py check
   ```

#### 路线 B：按 MCP 装（可选，适合 Claude Desktop / Cursor / Cline）

> MCP 入口代码已写好（[bili_watch/mcp_server.py](bili_watch/mcp_server.py)），和路线 A 共用同一套核心。*注：平时主力实测走路线 A，MCP 作为兼容入口提供。*

1. 克隆仓库并复制 `config.example.json` 为 `config.local.json`。
2. 补装一个 `mcp`：`pip install mcp`。
3. 把下面这段填进客户端的 MCP 配置（在 Antigravity 里直接把 [mcp_config.example.json](mcp_config.example.json) 改名为 `mcp_config.json` 并改好 `cwd` 路径即可）：
   ```json
   {
     "mcpServers": {
       "bili-watch": {
         "command": "python",
         "args": ["-m", "bili_watch.mcp_server"],
         "cwd": "/替换为你的/bili-watch/绝对路径"
       }
     }
   }
   ```

---

### 第二步：接上语音转文字（视频没字幕时靠它）

如果不登录小号、视频本身又没 CC 字幕，脚本会自动只下音频，交给本地或云端模型转成文字；同时会自动从视频标题与简介提取英文专有名词作为识别提示（`context_prompt: true`），减少模型名、技术词听混。

- **✅ 已实测推荐：[whisper.cpp](https://github.com/ggml-org/whisper.cpp)**
  - 如果你电脑装了 **PotPlayer** 且下过它的语音识别模型，**直接填它的路径就能复用，不用重下**！（实测 RTX 4060 跑 `ggml-large-v3-turbo.bin`，8 分钟视频约 40 秒出稿。）
  - 打开 `config.local.json`，填好路径：
    ```json
    "asr": {
      "backend": "whisper_cpp",
      "language": "auto",
      "prompt": "以下是普通话的句子，包含标点符号。",
      "backends": {
        "whisper_cpp": {
          "executable": "D:/path/to/whisper-cli-or-main.exe",
          "model": "D:/path/to/ggml-large-v3-turbo.bin",
          "extra_args": ["-fa"],
          "threads": 4
        }
      }
    }
    ```
- **想换别的模型也很方便**：在 `config.local.json` 里把 `asr.backend` 改掉就行，已经留好通用口：
  - `faster_whisper`：[SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper)
  - `openai_whisper`：[openai/whisper](https://github.com/openai/whisper)
  - `openai_api`：任意 OpenAI 兼容语音接口（OpenAI / Groq / 硅基流动 / 本地 server）
  - `custom_cmd`：万能命令模板，填一行命令就能接 FunASR、SenseVoice 等任意新模型

改完再跑一次 `python bili_watch_cli.py check`，看到对应后端显示 `OK` 就成了。

---

### 第三步：（可选）配个免费小号，解锁 AI 字幕 + 1080P 截帧

**不配也能完整用**（靠本地 Whisper + 480P 截帧）。只有在你想**秒拿 B 站官方 AI 字幕（省去转写等待）**，或者**看超小字代码需要 1080P 截帧**时，才建议配这一步。

> [!CAUTION]
> **千万不要用你的 B 站大号 / 主号！**
>
> - 第三方脚本调接口有触发风控（`-352` / `412` / 强制下线，极端情况甚至账号受限）的风险，**务必只用专门注册的免费小号**，且平时低频自用。
> - 如果开了代理（如 Clash），记得把 `*.bilibili.com` 和 `*.bilivideo.com` 设为 `DIRECT`（直连），避免同一 Cookie 在国内外 IP 间横跳触发异地风控。
> - **别把 `SESSDATA` 发到任何 AI 聊天窗口**，也别写进公开文件。

**怎么拿小号的 `SESSDATA`：**
1. 用浏览器登录你的**免费小号**，打开 `https://www.bilibili.com`。
2. 按 `F12` 打开开发者工具 → 顶部切到 **Application**（中文界面叫 **应用程序**）。
3. 左侧展开 **Cookies** → 点 `https://www.bilibili.com` → 在列表里找到 **`SESSDATA`**，复制它的 **Value**。

**怎么填进系统用户环境变量（不写进项目目录，最安全）：**

- **Windows 图形界面（不想敲命令用这个）**：按 `Win + R`，输入 `rundll32 sysdm.cpl,EditEnvironmentVariables` 回车 → 在上半部分 **「用户变量」** 点新建 → 变量名填 `BILI_SESSDATA`，变量值粘贴刚才复制的内容 → 点确定。（不用重启 Antigravity，脚本会自动读取并立刻生效。）
- **Windows PowerShell**：
  ```powershell
  [Environment]::SetEnvironmentVariable("BILI_SESSDATA", "你的小号SESSDATA值", "User")
  ```
- **macOS / Linux**（加到 `~/.zshrc` 或 `~/.bashrc`）：
  ```bash
  export BILI_SESSDATA="你的小号SESSDATA值"
  ```

---

## 开源致谢与协议

- **MIT License**，详见 [LICENSE](LICENSE)。
- 免下载进度条缩略图抓取、亮度数格以及按分钟折叠字幕的思路与部分代码借鉴改写自 **[Liber1917/bilibili-watch-mcp](https://github.com/Liber1917/bilibili-watch-mcp)**（MIT），详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 与 Bilibili 无任何关联，仅供个人低频自用，请遵守平台条款。
