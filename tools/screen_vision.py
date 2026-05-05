#!/usr/bin/env python3
"""Screenshot vision probe for Android automation.

Captures or reads a screenshot, sends it to Kimi/Moonshot vision models, and
returns compact JSON for UI automation decisions. This keeps image reasoning out
of the agent context unless visual inspection is actually needed.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "artifacts"
DEFAULT_SCREEN = OUT_DIR / "screen.png"
DEFAULT_ADB = ROOT / "vendor" / "platform-tools" / "adb.exe"
DEFAULT_ENV_FILE = ROOT / ".secrets" / "kimi.env"
DEFAULT_BASE_URL = "https://api.moonshot.ai/v1"
DEFAULT_MODEL = "kimi-k2.6"
DEFAULT_PROVIDER = "kimi-cli"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def resolve_adb(adb_path: str | None = None) -> str:
    if adb_path:
        path = Path(adb_path)
        if not path.exists():
            raise RuntimeError(f"ADB executable not found: {path}")
        return str(path)
    if DEFAULT_ADB.exists():
        return str(DEFAULT_ADB)
    return "adb"


def adb_env(port: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("ADB_SERVER_SOCKET", None)
    env["ANDROID_ADB_SERVER_PORT"] = port
    if DEFAULT_ADB.exists():
        env["PATH"] = str(DEFAULT_ADB.parent) + os.pathsep + env.get("PATH", "")
    return env


def run_adb(args: list[str], *, adb_path: str | None, port: str, timeout: int = 20, text: bool = False) -> subprocess.CompletedProcess:
    kwargs: dict[str, Any] = {
        "cwd": str(ROOT),
        "env": adb_env(port),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
        "text": text,
        "check": False,
    }
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return subprocess.run([resolve_adb(adb_path), *args], **kwargs)


def require_ok(proc: subprocess.CompletedProcess, action: str) -> None:
    if proc.returncode != 0:
        stderr = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode(errors="replace")
        stdout = proc.stdout if isinstance(proc.stdout, str) else proc.stdout.decode(errors="replace")
        raise RuntimeError(f"{action} failed: {(stderr or stdout).strip()}")


def capture_screenshot(path: Path, *, adb_path: str | None, port: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = run_adb(["exec-out", "screencap", "-p"], adb_path=adb_path, port=port, timeout=20, text=False)
    require_ok(proc, "screenshot")
    path.write_bytes(proc.stdout)


def image_data_url(path: Path) -> str:
    mime = mimetypes.guess_type(str(path))[0] or "image/png"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def json_from_text(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    return {"raw_text": text}


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def build_prompt(args: argparse.Namespace) -> str:
    targets = args.targets or []
    target_text = "、".join(targets) if targets else "无特定目标"
    return f"""
你是安卓界面截图识别助手。请识别这张手机截图，只返回 JSON，不要输出 Markdown。

任务模式：{args.mode}
重点查找：{target_text}
额外要求：{args.question or "无"}

请严格返回这个 JSON 结构：
{{
  "screen_summary": "一句话描述当前界面",
  "likely_app_or_page": "识别到的 App 或页面名称；不确定则为空",
  "visible_texts": [
    {{"text": "屏幕文字", "bbox": [x1, y1, x2, y2], "confidence": 0.0}}
  ],
  "icons": [
    {{"label": "图标含义，如搜索/关闭/返回/我的/设置", "bbox": [x1, y1, x2, y2], "confidence": 0.0}}
  ],
  "targets": [
    {{"query": "目标", "found": true, "type": "text|icon|button|unknown", "bbox": [x1, y1, x2, y2], "center": [x, y], "confidence": 0.0, "reason": "为什么认为是它"}}
  ],
  "risk_flags": [
    {{"type": "payment|login|captcha|permission|delete|privacy|ad|unknown", "text": "相关文字或视觉线索", "bbox": [x1, y1, x2, y2], "confidence": 0.0}}
  ],
  "recommended_next_action": {{
    "action": "tap|swipe|wait|back|ask_user|none",
    "target": "目标名称",
    "center": [x, y],
    "reason": "简短理由"
  }}
}}

坐标必须使用截图像素坐标，原点在左上角。没有把握的位置用 null，不要编造精确坐标。
只保留对自动化决策有用的文字和图标，避免长篇描述。
""".strip()


def relative_for_prompt(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def build_cli_prompt(args: argparse.Namespace, image_path: Path) -> str:
    prompt = build_prompt(args)
    rel_path = relative_for_prompt(image_path)
    return f"{prompt}\n\n截图文件路径：{rel_path}\n请实际查看这个图片文件后再返回 JSON。"


def decode_cli_bytes(data: bytes) -> str:
    candidates = [
        data.decode("utf-8", errors="replace"),
        data.decode("gb18030", errors="replace"),
    ]
    return min(candidates, key=lambda text: text.count("\ufffd"))


def call_kimi_cli(args: argparse.Namespace, image_path: Path) -> dict[str, Any]:
    command = [
        args.kimi_bin,
        "--print",
        "--final-message-only",
        "--no-thinking",
        "--max-steps-per-turn",
        str(args.max_steps),
        "--prompt",
        build_cli_prompt(args, image_path),
    ]
    proc = subprocess.run(
        command,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
        timeout=args.timeout,
        check=False,
    )
    if proc.returncode != 0:
        stderr = decode_cli_bytes(proc.stderr or b"")
        stdout = decode_cli_bytes(proc.stdout or b"")
        raise RuntimeError(f"Kimi CLI failed: {(stderr or stdout).strip()}")
    result = json_from_text(decode_cli_bytes(proc.stdout or b""))
    result["_provider"] = {
        "type": "kimi-cli",
        "command": args.kimi_bin,
    }
    return result


def call_kimi(args: argparse.Namespace, image_url: str) -> dict[str, Any]:
    env_file_values = load_env_file(Path(args.env_file))
    api_key = (
        args.api_key
        or os.environ.get("MOONSHOT_API_KEY")
        or os.environ.get("KIMI_API_KEY")
        or env_file_values.get("MOONSHOT_API_KEY")
        or env_file_values.get("KIMI_API_KEY")
    )
    if not api_key:
        raise RuntimeError("Missing API key. Set MOONSHOT_API_KEY/KIMI_API_KEY, pass --api-key, or create .secrets/kimi.env.")

    base_url = (
        args.base_url
        or os.environ.get("MOONSHOT_BASE_URL")
        or env_file_values.get("MOONSHOT_BASE_URL")
        or DEFAULT_BASE_URL
    ).rstrip("/")
    url = f"{base_url}/chat/completions"
    payload = {
        "model": args.model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": build_prompt(args)},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }
        ],
        "temperature": 0,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Kimi API HTTP {exc.code}: {body}") from exc

    parsed = json.loads(raw)
    content = parsed["choices"][0]["message"]["content"]
    usage = parsed.get("usage", {})
    if isinstance(content, list):
        content = "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    result = json_from_text(str(content))
    result["_provider"] = {
        "base_url": base_url,
        "model": args.model,
        "usage": usage,
    }
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Recognize Android screenshots with Kimi vision and return compact JSON.")
    parser.add_argument("targets", nargs="*", help="Texts/icons/buttons to locate in the screenshot.")
    parser.add_argument("--mode", choices=("summary", "locate", "ocr", "icons", "risk"), default="locate")
    parser.add_argument("--provider", choices=("kimi-cli", "api"), default=DEFAULT_PROVIDER)
    parser.add_argument("--question", default="", help="Extra instruction for the vision model.")
    parser.add_argument("--image", default=str(DEFAULT_SCREEN), help="Existing screenshot path.")
    parser.add_argument("--capture", action="store_true", help="Capture a fresh screenshot before recognition.")
    parser.add_argument("--adb", default=None, help=f"ADB executable path. Defaults to {DEFAULT_ADB}.")
    parser.add_argument("--port", default="5037", help="ADB server port.")
    parser.add_argument("--model", default=os.environ.get("KIMI_VISION_MODEL", DEFAULT_MODEL))
    parser.add_argument("--base-url", default=None, help="Defaults to MOONSHOT_BASE_URL or https://api.moonshot.ai/v1.")
    parser.add_argument("--api-key", default=None, help="Defaults to MOONSHOT_API_KEY or KIMI_API_KEY.")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Env file with MOONSHOT_API_KEY. Defaults to .secrets/kimi.env.")
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--kimi-bin", default="kimi", help="Kimi Code CLI executable for --provider kimi-cli.")
    parser.add_argument("--max-steps", type=int, default=3, help="Kimi CLI max steps per turn.")
    parser.add_argument("--dry-run", action="store_true", help="Capture/build prompt but do not call Kimi.")
    parser.add_argument("--pretty", action="store_true")
    return parser


def main() -> int:
    start = time.perf_counter()
    args = build_parser().parse_args()
    image_path = Path(args.image)
    result: dict[str, Any] = {
        "ok": False,
        "image_path": str(image_path),
        "adb": resolve_adb(args.adb),
        "targets": args.targets,
        "mode": args.mode,
        "provider": args.provider,
        "model": args.model,
    }
    try:
        if args.capture:
            capture_screenshot(image_path, adb_path=args.adb, port=args.port)
        if not image_path.exists():
            raise RuntimeError(f"Screenshot not found: {image_path}. Use --capture to create it.")
        result["image_bytes"] = image_path.stat().st_size
        if args.dry_run:
            result.update(
                {
                    "ok": True,
                    "dry_run": True,
                    "prompt_preview": (
                        build_cli_prompt(args, image_path) if args.provider == "kimi-cli" else build_prompt(args)
                    )[:1200],
                    "elapsed_ms": round((time.perf_counter() - start) * 1000),
                }
            )
        else:
            if args.provider == "kimi-cli":
                vision = call_kimi_cli(args, image_path)
            else:
                vision = call_kimi(args, image_data_url(image_path))
            result.update({"ok": True, "vision": vision, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
    except Exception as exc:
        result["error"] = str(exc)
        result["elapsed_ms"] = round((time.perf_counter() - start) * 1000)

    json.dump(result, sys.stdout, ensure_ascii=False, indent=2 if args.pretty else None)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
