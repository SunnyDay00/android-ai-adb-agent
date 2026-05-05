---
name: android-adb-operator
description: Operate an authorized Android phone through ADB using screenshots plus uiautomator XML, with an observe-think-act-verify loop. Use when Codex needs to open apps from the launcher/home screen, identify Android UI elements, tap, swipe, type, recover from stuck apps, handle splash ads safely, and return the device to the home screen after completing a normal app task.
---

# Android ADB Operator

## Core Rules

Use this skill only for a device owned by the user or explicitly authorized for automation.

Only perform normal app operations such as opening apps, tapping routine buttons, searching, filling ordinary text, scrolling, and reading UI state. Stop and ask the user before any action involving login, verification codes, face verification, payment, ordering, deletion, permission grants, privacy consent, risk-control prompts, or unclear destructive submission.

Never attempt to bypass CAPTCHAs, anti-automation controls, payment checks, login security, platform risk controls, or identity verification.

## Control Loop

Use a strict loop:

1. Observe: capture a screenshot and dump uiautomator XML.
2. Think: compare the current screen with the user goal.
3. Act: execute one minimal ADB action only.
4. Verify: capture a new screenshot and XML, then confirm the result.
5. Repeat until the goal is done or user confirmation is required.

Do not run multiple taps or swipes in a row unless each action target is already verified from the current screenshot or XML.

## Fast Observation

Prefer the project probe script for routine page recognition:

```powershell
python .\tools\adb_probe.py 目标文本 --screenshot never --pretty
```

The script dumps compressed uiautomator XML, searches text/content-desc/resource-id locally, and returns only compact JSON: current package, focus, visible text summary, matched bounds, center coordinates, and a suggested tap command. Use it to avoid pasting full XML into context.

The script uses the project-local ADB executable by default:

```text
.\vendor\platform-tools\adb.exe
```

Do not call global `adb` directly during normal automation. If another ADB copy is needed, pass it explicitly with `--adb path\to\adb.exe`.

Examples:

```powershell
python .\tools\adb_probe.py 起点读书 --screenshot when-missing --pretty
python .\tools\adb_probe.py 书架 精选 发现 我 --screenshot never
python .\tools\adb_probe.py 跳过 广告 --screenshot when-missing --match-limit 5
```

Use action subcommands when the target is routine and low risk:

```powershell
python .\tools\adb_probe.py find-and-tap 我 --verify 我的 --pretty
python .\tools\adb_probe.py close-ad --dry-run --pretty
python .\tools\adb_probe.py home-find 起点读书 --tap --pretty
python .\tools\adb_probe.py recent-clean 起点读书 --dry-run --pretty
python .\tools\adb_probe.py launch-and-tap 起点读书 我 --verify 我的账户 --pretty
```

Command meanings:

- `probe`: observe only; return compact page summary and matches.
- `find-and-tap`: tap only one uniquely identified target; refuse on sensitive visible terms unless explicitly allowed.
- `close-ad`: identify likely "skip/close ad" controls using text, resource-id, size, and screen position.
- `home-find`: press Home, scan launcher pages, and optionally tap the app icon.
- `recent-clean`: open recent tasks, verify the recents UI, select the matched large app card, and swipe it away.
- `launch-and-tap`: open an app from the launcher and tap one in-app target in a single process to avoid duplicate XML dumps.

For repeated tasks on a stable launcher, use cached launcher coordinates:

```powershell
python .\tools\adb_probe.py launch-and-tap 起点读书 我 --verify 我的账户 --trust-cache
```

Use `--trust-cache` only when the launcher layout has not changed. It skips the launcher XML dump and taps the cached app icon coordinate directly after pressing Home.

Use full screenshot review only when:

- The XML target is missing.
- The UI uses custom-rendered controls.
- The target is an icon-only button.
- The action is risky or ambiguous.

Do not run multiple `uiautomator dump` probes in parallel against the same device; they can interfere with each other.

## Screenshot Vision Fallback

When XML results are missing, stale, misleading, or insufficient for icon/custom UI recognition, use the screenshot vision script instead of loading the image directly into context:

```powershell
python .\tools\screen_vision.py 搜索 关闭 我 --capture --pretty
```

The script captures or reads a screenshot, sends it to Kimi Code CLI by default, and returns compact JSON containing:

- Screen summary.
- Visible text and approximate bounding boxes.
- Recognized icons and approximate bounding boxes.
- Target matches with center coordinates.
- Risk flags such as login, payment, CAPTCHA, permission, delete, privacy, or ads.
- Recommended next action.

Use dry-run to verify capture and prompt construction without calling the model:

```powershell
python .\tools\screen_vision.py 跳过 关闭 --capture --dry-run --pretty
```

Live vision calls use Kimi Code CLI by default:

```powershell
python .\tools\screen_vision.py 我 搜索 关闭 --capture --provider kimi-cli --pretty
```

Kimi CLI must be installed and logged in:

```powershell
kimi login
```

Optional HTTP API fallback:

```powershell
python .\tools\screen_vision.py 我 搜索 关闭 --capture --provider api --pretty
```

API fallback reads keys from `.\.secrets\kimi.env`, `MOONSHOT_API_KEY`, or `KIMI_API_KEY`.

Optional configuration:

- `--provider kimi-cli`: default; uses logged-in local Kimi CLI, slower but avoids API key auth.
- `--provider api`: uses Moonshot-compatible HTTP API.
- `KIMI_VISION_MODEL`: defaults to `kimi-k2.6` for API mode.
- `MOONSHOT_BASE_URL`: defaults to `https://api.moonshot.ai/v1` for API mode.
- `--image path`: recognize an existing screenshot instead of capturing.

Do not use screenshot vision for every step. Use XML/probe first because it is faster and more deterministic for standard Android controls.

## Required Observations

Before each key action, collect both visual and structure data:

```powershell
adb shell screencap -p /sdcard/screen.png
adb pull /sdcard/screen.png .\screen.png
adb shell uiautomator dump /sdcard/window.xml
adb pull /sdcard/window.xml .\window.xml
```

Use screenshot recognition and XML together. Prefer XML text and bounds for standard controls; use the screenshot for custom-rendered UI or when XML misses important elements.

For speed, use raw commands only when the probe script is insufficient. The optimized default is: probe XML first, capture screenshot only when the XML result does not identify the target or when visual confirmation is required.

If ADB is affected by a stale server-port environment variable, run commands with the known-good port:

```powershell
$env:ANDROID_ADB_SERVER_PORT='5037'
adb devices -l
```

## Starting Apps

Do not start apps with package-name commands such as `monkey` unless the user explicitly asks for that approach.

To start an app:

1. Return to a reliable starting point.
2. Prefer the Android home screen or launcher.
3. Find the app icon visually or from launcher text.
4. Swipe left or right across home pages if the icon is not visible.
5. Tap the app icon once.
6. Verify the app opened.

Useful commands:

```powershell
adb shell input keyevent 3
adb shell input swipe 900 1000 200 1000 400
adb shell input swipe 200 1000 900 1000 400
adb shell input tap x y
```

If the current screen is inside another app or a non-home page, use Back or Home to return to a safe starting point before searching for the icon.

## Recent Tasks Recovery

Use the recent-tasks screen when an app is stuck, repeatedly unresponsive, or trapped by a bad state.

Open recent tasks with a bottom-up gesture:

```powershell
adb shell input swipe 540 2200 540 900 600
```

Then observe the task switcher. If the target app card is visible, clear only that app by swiping its card upward, then return to the launcher and reopen the app from its icon.

Do not clear unrelated apps unless the user asks.

## Splash Ads

When an app opens to a splash ad:

- Prefer waiting briefly if the ad has a countdown.
- Tap "Skip" only when its location and label are clear from screenshot or XML.
- If an ad was opened accidentally, press Back and verify the target app is visible again.
- If recovery is unclear, open recent tasks, clear the target app card, return to home, and reopen the app from its icon.

Do not tap ambiguous ad content.

## Action Commands

Use one command per verified action:

```powershell
adb shell input tap x y
adb shell input swipe x1 y1 x2 y2 duration
adb shell input text "text"
adb shell input keyevent 4
adb shell input keyevent 3
```

For text input, escape or encode spaces and special characters according to the shell/ADB context before sending.

## Stop Conditions

Pause and ask the user before continuing if:

- Login is required.
- A CAPTCHA or verification challenge appears.
- Payment, order placement, deletion, authorization, privacy consent, or permission grant is requested.
- The UI is unclear or target bounds are uncertain.
- A safety/risk-control prompt appears.
- A page fails to load.
- Repeated taps or swipes do not change the UI.

## Response Format

For each step, report:

```text
【当前状态】
Describe the current screen and key recognized text/buttons.

【下一步操作】
Describe exactly one planned action.

【ADB命令】
Show the command to run.

【执行后校验】
Describe what to check after the action.

【风险判断】
State any risk or say none identified.
```

When the task is complete, return the device to the home screen, verify it, and report:

```text
【任务完成】
Summarize completed operations and the final verified screen.
```
