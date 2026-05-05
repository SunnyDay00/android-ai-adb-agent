# 🤖 AI 控制安卓手机

> 使用 **Codex** 开发的安卓自动化项目：通过 ADB、界面 XML、截图视觉识别，让 AI Agent 在授权手机上完成“观察 → 思考 → 操作 → 校验”的闭环。

![运行流程](docs/assets/runtime-flow.svg)

## 上半部分：给人类看的说明

### 这个项目能做什么

这个项目把一台已授权、已开启 ADB 调试的安卓手机拆成三类能力：

| 角色 | 对应能力 | 项目实现 |
| --- | --- | --- |
| 🧠 大脑 | 理解目标、规划步骤、判断风险 | Codex / AI Agent |
| 👁 眼睛 | 识别当前手机界面 | `tools/adb_probe.py`、`tools/screen_vision.py` |
| 🦾 手脚 | 点击、滑动、输入、返回、清后台 | 项目内 `vendor/platform-tools/adb.exe` |

典型任务包括：

- 从系统桌面找到并打开 App。
- 识别页面文字、按钮、底部导航。
- 点击目标按钮，例如“书架”“精选”“发现”“我”。
- 处理开屏广告或浮层广告的关闭按钮。
- App 卡住时进入最近任务并清理指定 App 后台。
- 当 XML 控件识别失败时，调用 Kimi CLI 对截图做视觉识别。

### 安全边界

本项目只用于你本人拥有或已明确授权的安卓设备。

不会自动执行以下行为：

- 绕过验证码、人脸识别、登录安全机制。
- 绕过 App 风控、反自动化保护。
- 自动支付、下单、删除、授权、隐私同意。
- 在不确定按钮含义时盲点。

遇到登录、验证码、支付、删除、授权、隐私、风控等场景时，AI Agent 必须暂停并请求人工确认。

### 项目结构

```text
.
├─ tools/
│  ├─ adb_probe.py        # XML 快速识别 + 安全 ADB 操作
│  └─ screen_vision.py    # 截图识别 fallback，默认走 Kimi CLI
├─ skills/
│  └─ android-adb-operator/
│     └─ SKILL.md         # 给 Codex/AI Agent 使用的技能说明
├─ vendor/
│  └─ platform-tools/     # 项目内 ADB，避免受全局 adb 环境影响
├─ docs/
│  └─ assets/
│     └─ runtime-flow.svg # README 流程图
├─ artifacts/             # 运行产物，已忽略
└─ .secrets/              # 本地密钥，已忽略
```

### 环境准备

1. 手机开启 ADB 调试。
2. 电脑能连接手机：

```powershell
.\vendor\platform-tools\adb.exe devices -l
```

如果你机器上有全局 ADB 端口污染，例如 `ANDROID_ADB_SERVER_PORT=62001`，项目脚本默认会隔离并使用项目内 ADB。

### 快速使用

#### 1. 快速识别当前界面

```powershell
python .\tools\adb_probe.py probe 我 搜索 关闭 --pretty
```

#### 2. 从桌面打开 App

```powershell
python .\tools\adb_probe.py home-find 起点读书 --tap --pretty
```

#### 3. 打开 App 后点击目标

```powershell
python .\tools\adb_probe.py find-and-tap 我 --verify 我的账户 --pretty
```

#### 4. 一条命令完成“桌面启动 + 点击目标”

```powershell
python .\tools\adb_probe.py launch-and-tap 起点读书 我 --verify 我的账户 --pretty
```

桌面布局稳定时可以使用缓存坐标提速：

```powershell
python .\tools\adb_probe.py launch-and-tap 起点读书 我 --verify 我的账户 --trust-cache --pretty
```

#### 5. 关闭广告

```powershell
python .\tools\adb_probe.py close-ad --dry-run --pretty
```

确认命中无误后去掉 `--dry-run`。

#### 6. 清理最近任务中的指定 App

```powershell
python .\tools\adb_probe.py recent-clean 起点读书 --dry-run --pretty
```

确认命中的是任务卡片后去掉 `--dry-run`。

### 截图视觉识别

默认优先使用 XML，因为它更快、更稳定。只有当 XML 无法识别图标、自绘控件、广告浮层或页面状态不明确时，才使用截图视觉：

```powershell
python .\tools\screen_vision.py 我 搜索 关闭 --capture --provider kimi-cli --pretty
```

`screen_vision.py` 默认使用本机已登录的 Kimi Code CLI。

安装并登录：

```powershell
Invoke-RestMethod https://code.kimi.com/install.ps1 | Invoke-Expression
kimi login
```

也可以使用 HTTP API fallback：

```powershell
python .\tools\screen_vision.py 我 搜索 关闭 --capture --provider api --pretty
```

API key 放在 `.secrets/kimi.env`，该目录已被 `.gitignore` 忽略。

### 性能说明

当前主要耗时来自 Android 自带的：

```powershell
uiautomator dump --compressed
```

在实测设备上单次 XML dump 大约 3 秒。项目做了这些优化：

- 使用压缩 XML。
- 不把完整 XML 灌进上下文，只返回紧凑 JSON。
- 常规步骤不默认拉取截图。
- 不默认附带 `dumpsys window` 和 `wm size`。
- 提供 `launch-and-tap` 合并流程，减少重复 dump。
- 提供 `--trust-cache` 复用桌面图标坐标。

### 当前状态

| 能力 | 状态 |
| --- | --- |
| 🧠 大脑：Codex 规划和风险判断 | ✅ 正常 |
| 👁 XML 眼睛：`adb_probe.py` | ✅ 正常 |
| 👁 截图视觉眼睛：`screen_vision.py --provider kimi-cli` | ✅ 正常 |
| 🦾 手脚：项目内 ADB | ✅ 正常 |
| 🔐 密钥保护：`.secrets/` 忽略 | ✅ 正常 |

## 下半部分：给 AI Agent 看的说明

### 你的角色

你是安卓自动化控制代理。你负责思考，不直接臆测屏幕状态。你必须通过脚本观察当前手机界面，再决定下一步。

核心闭环：

```text
observe -> think -> act -> verify -> repeat
```

### 首选观察方式

优先使用 XML 快速观察：

```powershell
python .\tools\adb_probe.py probe <目标文本...> --screenshot never --pretty
```

不要把完整 XML 读进上下文。脚本已经返回：

- `root_package`
- `visible_texts`
- `matches`
- `center`
- `tap`
- `risk/sensitive` 相关判断

### 首选动作方式

只执行一个最小动作，并让脚本返回执行后校验结果。

```powershell
python .\tools\adb_probe.py find-and-tap <目标> --verify <预期文本> --pretty
```

打开 App 并点击 App 内目标时，优先使用组合命令：

```powershell
python .\tools\adb_probe.py launch-and-tap <App名称> <目标> --verify <预期文本> --pretty
```

桌面稳定且已有缓存时可以提速：

```powershell
python .\tools\adb_probe.py launch-and-tap <App名称> <目标> --verify <预期文本> --trust-cache --pretty
```

### 视觉 fallback

当出现以下情况时，调用截图视觉脚本：

- XML 找不到目标。
- 页面是自绘 UI。
- 按钮只有图标，没有文本。
- 广告浮层 XML 不可靠。
- 页面状态和脚本结果冲突。

命令：

```powershell
python .\tools\screen_vision.py <目标...> --capture --provider kimi-cli --pretty
```

注意：Kimi CLI 视觉识别明显慢于 XML，只能作为 fallback。

### 启动 App 的规则

默认不要使用 `monkey -p 包名` 启动 App。应当：

1. 返回桌面。
2. 通过桌面图标查找 App。
3. 必要时左右滑动桌面。
4. 点击图标启动。
5. 校验是否进入 App。

使用：

```powershell
python .\tools\adb_probe.py home-find <App名称> --tap --pretty
```

### 最近任务恢复

App 卡住时使用：

```powershell
python .\tools\adb_probe.py recent-clean <App名称> --dry-run --pretty
```

确认 `chosen` 是大尺寸任务卡片后，再去掉 `--dry-run`。

### 广告处理

先 dry-run：

```powershell
python .\tools\adb_probe.py close-ad --dry-run --pretty
```

如果 `chosen` 明确是关闭或跳过按钮，再执行真实点击。

如果误入广告页，优先返回；无法恢复时清理目标 App 后台并从桌面重新打开。

### 必须暂停的情况

出现以下任一情况时，停止自动操作并询问人类：

- 登录。
- 验证码。
- 人脸验证。
- 支付、充值、下单。
- 删除。
- 授权、隐私同意。
- 风控或安全验证。
- 目标位置不确定。
- 多次点击无变化。

### 输出建议

对人类汇报时保持简洁：

```text
【当前状态】识别到了什么页面和关键文字
【下一步操作】准备做什么
【执行结果】脚本返回了什么关键校验
【风险判断】是否有敏感风险
```

任务完成后，说明最终页面和关键校验文本。

### 项目维护注意

- 不要提交 `.secrets/`。
- 不要提交 `artifacts/`。
- 不要把 API key 写进代码、README 或 issue。
- 默认使用项目内 ADB：`vendor/platform-tools/adb.exe`。
- 如果需要截图视觉，优先 `--provider kimi-cli`。
- 如果使用 `--provider api`，确认 key 有效且只存在本地 secrets 文件。

---

本项目由 **Codex** 协助设计、实现和调试。
