#!/usr/bin/env python3
"""Compact Android UI probe and safe ADB action helper.

The tool keeps raw screenshots/XML on disk and returns compact JSON so an agent
can make decisions without pasting full uiautomator output into context.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "artifacts"
DEFAULT_XML = OUT_DIR / "window.xml"
DEFAULT_SCREEN = OUT_DIR / "screen.png"
DEFAULT_ADB = ROOT / "vendor" / "platform-tools" / "adb.exe"
LAUNCHER_CACHE = OUT_DIR / "launcher_cache.json"
COMMANDS = {"probe", "find-and-tap", "close-ad", "recent-clean", "home-find", "launch-and-tap"}
ACTIVE_ADB_PATH: str | None = None
SIZE_CACHE: tuple[int, int] | None = None

SENSITIVE_TERMS = [
    "登录",
    "验证码",
    "人脸",
    "支付",
    "付款",
    "下单",
    "提交订单",
    "删除",
    "授权",
    "隐私",
    "同意协议",
    "风险",
    "安全验证",
    "允许",
]

AD_CLOSE_TERMS = [
    "跳过",
    "关闭",
    "关闭广告",
    "暂不",
    "以后再说",
    "skip",
    "close",
]


def resolve_adb(adb_path: str | None = None) -> str:
    adb_path = adb_path or ACTIVE_ADB_PATH
    if adb_path:
        path = Path(adb_path)
        if not path.exists():
            raise RuntimeError(f"ADB executable not found: {path}")
        return str(path)
    if DEFAULT_ADB.exists():
        return str(DEFAULT_ADB)
    return "adb"


def clean_adb_env(port: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("ADB_SERVER_SOCKET", None)
    if port:
        env["ANDROID_ADB_SERVER_PORT"] = port
    adb_dir = DEFAULT_ADB.parent
    if DEFAULT_ADB.exists():
        env["PATH"] = str(adb_dir) + os.pathsep + env.get("PATH", "")
    return env


def run_adb(
    args: list[str],
    *,
    port: str,
    adb_path: str | None = None,
    timeout: int = 20,
    text: bool = True,
) -> subprocess.CompletedProcess:
    env = clean_adb_env(port)
    adb_exe = resolve_adb(adb_path)
    kwargs: dict[str, Any] = {
        "cwd": str(ROOT),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
        "text": text,
        "check": False,
    }
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return subprocess.run([adb_exe, *args], **kwargs)


def require_ok(proc: subprocess.CompletedProcess, action: str) -> None:
    if proc.returncode != 0:
        stderr = proc.stderr.strip() if isinstance(proc.stderr, str) else proc.stderr.decode(errors="replace")
        stdout = proc.stdout.strip() if isinstance(proc.stdout, str) else proc.stdout.decode(errors="replace")
        raise RuntimeError(f"{action} failed: {stderr or stdout}")


def adb_tap(port: str, x: int, y: int) -> None:
    require_ok(run_adb(["shell", "input", "tap", str(x), str(y)], port=port), "tap")


def adb_swipe(port: str, x1: int, y1: int, x2: int, y2: int, duration: int) -> None:
    require_ok(
        run_adb(["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration)], port=port),
        "swipe",
    )


def adb_keyevent(port: str, key: int) -> None:
    require_ok(run_adb(["shell", "input", "keyevent", str(key)], port=port), f"keyevent {key}")


def parse_bounds(raw: str) -> dict[str, int] | None:
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", raw or "")
    if not match:
        return None
    x1, y1, x2, y2 = map(int, match.groups())
    return {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "cx": (x1 + x2) // 2,
        "cy": (y1 + y2) // 2,
        "w": x2 - x1,
        "h": y2 - y1,
    }


def node_text(node: ET.Element) -> str:
    parts = [
        node.attrib.get("text", ""),
        node.attrib.get("content-desc", ""),
        node.attrib.get("resource-id", ""),
    ]
    return " ".join(part for part in parts if part)


def compact_node(node: ET.Element) -> dict[str, Any]:
    bounds = parse_bounds(node.attrib.get("bounds", ""))
    item: dict[str, Any] = {
        "text": node.attrib.get("text", ""),
        "desc": node.attrib.get("content-desc", ""),
        "id": node.attrib.get("resource-id", ""),
        "class": node.attrib.get("class", ""),
        "package": node.attrib.get("package", ""),
        "clickable": node.attrib.get("clickable") == "true",
        "enabled": node.attrib.get("enabled") == "true",
        "selected": node.attrib.get("selected") == "true",
        "scrollable": node.attrib.get("scrollable") == "true",
        "bounds": node.attrib.get("bounds", ""),
    }
    if bounds:
        item["center"] = [bounds["cx"], bounds["cy"]]
        item["size"] = [bounds["w"], bounds["h"]]
        item["tap"] = f"adb shell input tap {bounds['cx']} {bounds['cy']}"
    return {key: value for key, value in item.items() if value not in ("", False, None)}


def score_match(query: str, haystack: str, regex: bool) -> int:
    if not query:
        return 0
    if regex:
        return 100 if re.search(query, haystack, re.IGNORECASE) else 0
    q = query.casefold()
    h = haystack.casefold()
    if h == q:
        return 100
    if q in h:
        return 90
    compact_h = re.sub(r"\s+", "", h)
    compact_q = re.sub(r"\s+", "", q)
    if compact_q and compact_q in compact_h:
        return 80
    return 0


def score_node(query: str, node: ET.Element, regex: bool) -> int:
    text = node.attrib.get("text", "")
    desc = node.attrib.get("content-desc", "")
    resource_id = node.attrib.get("resource-id", "")
    if regex:
        return score_match(query, node_text(node), regex=True)

    q = query.casefold()
    if text.casefold() == q or desc.casefold() == q:
        return 100
    if resource_id.casefold() == q or resource_id.casefold().endswith("/" + q):
        return 95
    if q in text.casefold() or q in desc.casefold():
        return 85
    if q in resource_id.casefold():
        return 75
    return score_match(query, node_text(node), regex=False)


def collect_xml(port: str, xml_path: Path, compressed: bool) -> None:
    dump_args = ["shell", "uiautomator", "dump"]
    if compressed:
        dump_args.append("--compressed")
    dump_args.append("/sdcard/window.xml")
    require_ok(run_adb(dump_args, port=port, timeout=30), "uiautomator dump")
    proc = run_adb(["exec-out", "cat", "/sdcard/window.xml"], port=port, timeout=20, text=False)
    require_ok(proc, "pull XML")
    xml_path.write_bytes(proc.stdout)


def collect_screenshot(port: str, screen_path: Path) -> None:
    proc = run_adb(["exec-out", "screencap", "-p"], port=port, timeout=20, text=False)
    require_ok(proc, "screenshot")
    screen_path.write_bytes(proc.stdout)


def get_focus(port: str) -> list[str]:
    proc = run_adb(["shell", "dumpsys", "window"], port=port, timeout=20)
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if "mCurrentFocus" in line or "mFocusedApp" in line][-4:]


def get_screen_size(port: str) -> str:
    proc = run_adb(["shell", "wm", "size"], port=port, timeout=10)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def screen_xy(port: str) -> tuple[int, int]:
    global SIZE_CACHE
    if SIZE_CACHE:
        return SIZE_CACHE
    raw = get_screen_size(port)
    match = re.search(r"(\d+)x(\d+)", raw)
    if not match:
        SIZE_CACHE = (1080, 2400)
    else:
        SIZE_CACHE = (int(match.group(1)), int(match.group(2)))
    return SIZE_CACHE


def parse_xml(xml_path: Path) -> ET.Element:
    return ET.fromstring(xml_path.read_bytes())


def dedupe_texts(root: ET.Element, limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for node in root.iter("node"):
        for key in ("text", "content-desc"):
            text = (node.attrib.get(key) or "").strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
                if len(out) >= limit:
                    return out
    return out


def search_nodes(root: ET.Element, queries: list[str], regex: bool, limit: int) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for query in queries:
        for node in root.iter("node"):
            score = score_node(query, node, regex)
            if score <= 0:
                continue
            item = compact_node(node)
            item["query"] = query
            item["score"] = score
            matches.append(item)
    matches.sort(key=lambda item: (item.get("score", 0), item.get("clickable", False)), reverse=True)
    return matches[:limit]


def detect_terms(root: ET.Element, terms: list[str]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for node in root.iter("node"):
        haystack = node_text(node)
        for term in terms:
            if term.casefold() in haystack.casefold():
                item = compact_node(node)
                item["term"] = term
                found.append(item)
                break
    return found


def base_result(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "ok": False,
        "command": args.command,
        "targets": getattr(args, "targets", []),
        "adb": resolve_adb(getattr(args, "adb", None)),
        "xml_path": str(Path(getattr(args, "xml", DEFAULT_XML))),
        "screenshot_path": None,
    }


def observe(args: argparse.Namespace, *, need_screen: bool = False) -> tuple[ET.Element, dict[str, Any]]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    xml_path = Path(args.xml)
    screen_path = Path(args.screen)
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    screen_path.parent.mkdir(parents=True, exist_ok=True)
    collect_xml(args.port, xml_path, compressed=not args.full_tree)
    root = parse_xml(xml_path)
    if need_screen:
        collect_screenshot(args.port, screen_path)
    root_node = next(root.iter("node"), None)
    meta = {
        "root_package": root_node.attrib.get("package", "") if root_node is not None else "",
        "visible_texts": dedupe_texts(root, args.text_limit),
    }
    if getattr(args, "system_info", False):
        meta["screen_size"] = get_screen_size(args.port)
        meta["focus"] = get_focus(args.port)
    if need_screen:
        meta["screenshot_path"] = str(screen_path)
    return root, meta


def is_sensitive(root: ET.Element, targets: list[str]) -> list[dict[str, Any]]:
    target_blob = " ".join(targets)
    terms = [term for term in SENSITIVE_TERMS if term not in target_blob]
    return detect_terms(root, terms)[:8]


def choose_tap_match(matches: list[dict[str, Any]], min_score: int, require_clickable: bool) -> tuple[dict[str, Any] | None, str]:
    viable = [
        item
        for item in matches
        if item.get("score", 0) >= min_score and "center" in item and (not require_clickable or item.get("clickable"))
    ]
    if not viable:
        return None, "no_viable_match"
    best = viable[0]
    same_score = [item for item in viable if item.get("score") == best.get("score")]
    if len(same_score) > 1:
        exact = [item for item in same_score if item.get("score") == 100]
        if len(exact) == 1:
            return exact[0], "unique_exact"
        return None, "ambiguous_matches"
    return best, "unique"


def is_recent_tasks(meta: dict[str, Any]) -> bool:
    texts = " ".join(meta.get("visible_texts", []))
    if "清理全部任务" in texts or "未加锁" in texts or "最近任务" in texts:
        return True
    return False


def launcher_page(meta: dict[str, Any]) -> tuple[int | None, int | None]:
    for text in meta.get("visible_texts", []):
        match = re.search(r"第\s*(\d+)\s*页共\s*(\d+)\s*页", text)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None, None


def load_launcher_cache() -> dict[str, Any]:
    try:
        return json.loads(LAUNCHER_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_launcher_cache(cache: dict[str, Any]) -> None:
    LAUNCHER_CACHE.parent.mkdir(parents=True, exist_ok=True)
    LAUNCHER_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def cache_launcher_match(targets: list[str], match: dict[str, Any], meta: dict[str, Any]) -> None:
    page, total = launcher_page(meta)
    cache = load_launcher_cache()
    for target in targets:
        cache[target] = {
            "page": page,
            "total_pages": total,
            "center": match.get("center"),
            "bounds": match.get("bounds"),
            "text": match.get("text"),
            "desc": match.get("desc"),
        }
    save_launcher_cache(cache)


def choose_recent_card(
    matches: list[dict[str, Any]], width: int, height: int, min_score: int
) -> tuple[dict[str, Any] | None, str]:
    viable: list[dict[str, Any]] = []
    for item in matches:
        if item.get("score", 0) < min_score or "center" not in item:
            continue
        w, h = item.get("size", [0, 0])
        desc = item.get("desc", "")
        # Recent task cards are large containers. Prefer them over title labels or app-info icons.
        card_like = h > height * 0.25 or "未加锁" in desc or "已加锁" in desc
        if not card_like:
            continue
        ranked = dict(item)
        ranked["recent_card_score"] = int(item.get("score", 0)) + min(40, int((w * h) / max(1, width * height) * 100))
        viable.append(ranked)
    if not viable:
        return None, "no_recent_card_match"
    viable.sort(key=lambda item: item.get("recent_card_score", 0), reverse=True)
    return viable[0], "recent_card"


def print_json(result: dict[str, Any], pretty: bool) -> int:
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2 if pretty else None)
    sys.stdout.write("\n")
    return 0 if result.get("ok") else 1


def run_probe(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    root, meta = observe(args)
    matches = search_nodes(root, args.targets, args.regex, args.match_limit) if args.targets else []
    need_screen = args.screenshot == "always" or (args.screenshot == "when-missing" and args.targets and not matches)
    if need_screen:
        collect_screenshot(args.port, Path(args.screen))
        result["screenshot_path"] = str(Path(args.screen))
    result.update(meta)
    result.update(
        {
            "ok": True,
            "elapsed_ms": round((time.perf_counter() - start) * 1000),
            "matches": matches,
        }
    )
    return result


def run_find_and_tap(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    root, meta = observe(args)
    matches = search_nodes(root, args.targets, args.regex, args.match_limit)
    sensitive = [] if args.allow_sensitive else is_sensitive(root, args.targets)
    chosen, reason = choose_tap_match(matches, args.min_score, args.require_clickable)
    result.update(meta)
    result.update({"matches": matches, "chosen": chosen, "decision": reason, "sensitive": sensitive})

    if sensitive:
        result["error"] = "sensitive_terms_visible"
        return result
    if not chosen:
        if args.screenshot_on_fail:
            collect_screenshot(args.port, Path(args.screen))
            result["screenshot_path"] = str(Path(args.screen))
        result["error"] = reason
        return result

    x, y = chosen["center"]
    result["planned_action"] = f"adb shell input tap {x} {y}"
    if args.dry_run:
        result.update({"ok": True, "dry_run": True, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result

    adb_tap(args.port, x, y)
    time.sleep(args.wait)
    verify_root, verify_meta = observe(args)
    result["after"] = verify_meta
    if args.verify:
        result["verify_matches"] = search_nodes(verify_root, args.verify, False, args.match_limit)
        result["ok"] = bool(result["verify_matches"])
    else:
        result["ok"] = True
    result["elapsed_ms"] = round((time.perf_counter() - start) * 1000)
    return result


def ad_close_candidates(root: ET.Element, width: int, height: int) -> list[dict[str, Any]]:
    candidates = search_nodes(root, AD_CLOSE_TERMS, False, 30)
    for node in root.iter("node"):
        item = compact_node(node)
        rid = item.get("id", "").casefold()
        desc = item.get("desc", "").casefold()
        text = item.get("text", "").casefold()
        if any(key in f"{rid} {desc} {text}" for key in ("close", "skip", "adclose", "ivadclose")):
            candidates.append({**item, "query": "close-like", "score": 88})

    ranked: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in candidates:
        if "center" not in item:
            continue
        key = item.get("bounds", "")
        if key in seen:
            continue
        seen.add(key)
        x, y = item["center"]
        w, h = item.get("size", [0, 0])
        score = int(item.get("score", 0))
        if x > width * 0.65:
            score += 10
        if y < height * 0.25 or y > height * 0.75:
            score += 6
        if w <= 140 and h <= 140:
            score += 6
        item["ad_close_score"] = score
        ranked.append(item)
    ranked.sort(key=lambda item: item.get("ad_close_score", 0), reverse=True)
    return ranked[:8]


def run_close_ad(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    width, height = screen_xy(args.port)
    root, meta = observe(args)
    candidates = ad_close_candidates(root, width, height)
    chosen = candidates[0] if candidates and candidates[0].get("ad_close_score", 0) >= args.min_score else None
    result.update(meta)
    result.update({"candidates": candidates, "chosen": chosen})
    if not chosen:
        if args.screenshot_on_fail:
            collect_screenshot(args.port, Path(args.screen))
            result["screenshot_path"] = str(Path(args.screen))
        result["error"] = "no_safe_ad_close_candidate"
        return result

    x, y = chosen["center"]
    result["planned_action"] = f"adb shell input tap {x} {y}"
    if args.dry_run:
        result.update({"ok": True, "dry_run": True, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result
    adb_tap(args.port, x, y)
    time.sleep(args.wait)
    _, verify_meta = observe(args)
    result.update({"ok": True, "after": verify_meta, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
    return result


def run_recent_clean(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    width, height = screen_xy(args.port)
    # Gesture-based recents entry, matching the user's requested operation style.
    adb_swipe(args.port, width // 2, int(height * 0.92), width // 2, int(height * 0.38), 600)
    time.sleep(args.wait)
    root, meta = observe(args, need_screen=args.screenshot)
    if not is_recent_tasks(meta):
        # Some launchers need the app-switch keyevent because ADB swipes cannot
        # reliably express "swipe up and hold".
        adb_keyevent(args.port, 187)
        time.sleep(args.wait)
        root, meta = observe(args, need_screen=args.screenshot)
    matches = search_nodes(root, args.targets, args.regex, args.match_limit)
    if not is_recent_tasks(meta):
        result.update(meta)
        result.update({"matches": matches, "error": "recent_tasks_not_open"})
        return result
    chosen, reason = choose_recent_card(matches, width, height, args.min_score)
    result.update(meta)
    result.update({"matches": matches, "chosen": chosen, "decision": reason})
    if not chosen:
        result["error"] = reason
        return result
    x, y = chosen["center"]
    result["planned_action"] = f"adb shell input swipe {x} {y} {x} {int(height * 0.18)} 350"
    if args.dry_run:
        result.update({"ok": True, "dry_run": True, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result
    adb_swipe(args.port, x, y, x, int(height * 0.18), 350)
    time.sleep(args.wait)
    adb_keyevent(args.port, 3)
    time.sleep(args.wait)
    _, verify_meta = observe(args)
    result.update({"ok": True, "after": verify_meta, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
    return result


def run_home_find(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    width, height = screen_xy(args.port)
    adb_keyevent(args.port, 3)
    time.sleep(args.wait)
    pages: list[dict[str, Any]] = []

    if args.trust_cache and not args.no_cache:
        cache = load_launcher_cache()
        cached_entry = next((cache.get(target) for target in args.targets if cache.get(target)), None)
        if cached_entry and cached_entry.get("center"):
            cached_match = {
                "text": cached_entry.get("text", ""),
                "desc": cached_entry.get("desc", ""),
                "bounds": cached_entry.get("bounds", ""),
                "center": cached_entry["center"],
                "score": 100,
                "source": "launcher_cache_trusted",
            }
            result.update({"ok": True, "chosen": cached_match, "pages": pages, "cache": "trusted", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
            if args.tap:
                x, y = cached_match["center"]
                result["planned_action"] = f"adb shell input tap {x} {y}"
                if not args.dry_run:
                    adb_tap(args.port, int(x), int(y))
                    time.sleep(args.wait)
                    _, after = observe(args)
                    result["after"] = after
                else:
                    result["dry_run"] = True
            return result

    if not args.no_cache:
        root, meta = observe(args)
        matches = search_nodes(root, args.targets, args.regex, args.match_limit)
        chosen, reason = choose_tap_match(matches, args.min_score, require_clickable=False)
        pages.append({"page": 1, "root_package": meta.get("root_package"), "matches": matches[:5], "decision": reason})
        if chosen:
            cache_launcher_match(args.targets, chosen, meta)
            result.update(meta)
            result.update({"ok": True, "chosen": chosen, "pages": pages, "cache": "refreshed", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
            if args.tap:
                x, y = chosen["center"]
                result["planned_action"] = f"adb shell input tap {x} {y}"
                if not args.dry_run:
                    adb_tap(args.port, x, y)
                    time.sleep(args.wait)
                    _, after = observe(args)
                    result["after"] = after
                else:
                    result["dry_run"] = True
            return result

        cache = load_launcher_cache()
        cached_entry = next((cache.get(target) for target in args.targets if cache.get(target)), None)
        current_page, _ = launcher_page(meta)
        if cached_entry and cached_entry.get("center") and cached_entry.get("page") and current_page:
            target_page = int(cached_entry["page"])
            delta = target_page - current_page
            for _ in range(abs(delta)):
                if delta > 0:
                    adb_swipe(args.port, int(width * 0.84), height // 2, int(width * 0.16), height // 2, 450)
                else:
                    adb_swipe(args.port, int(width * 0.16), height // 2, int(width * 0.84), height // 2, 450)
                time.sleep(args.wait)
            cached_match = {
                "text": cached_entry.get("text", ""),
                "desc": cached_entry.get("desc", ""),
                "bounds": cached_entry.get("bounds", ""),
                "center": cached_entry["center"],
                "score": 100,
                "source": "launcher_cache",
            }
            result.update(meta)
            result.update({"ok": True, "chosen": cached_match, "pages": pages, "cache": "used", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
            if args.tap:
                x, y = cached_match["center"]
                result["planned_action"] = f"adb shell input tap {x} {y}"
                if not args.dry_run:
                    adb_tap(args.port, int(x), int(y))
                    time.sleep(args.wait)
                    _, after = observe(args)
                    result["after"] = after
                else:
                    result["dry_run"] = True
            return result

    start_page = 0
    if pages:
        adb_swipe(args.port, int(width * 0.84), height // 2, int(width * 0.16), height // 2, 450)
        time.sleep(args.wait)
        start_page = 1

    for page in range(start_page, args.pages):
        root, meta = observe(args)
        matches = search_nodes(root, args.targets, args.regex, args.match_limit)
        chosen, reason = choose_tap_match(matches, args.min_score, require_clickable=False)
        pages.append({"page": page + 1, "root_package": meta.get("root_package"), "matches": matches[:5], "decision": reason})
        if chosen:
            cache_launcher_match(args.targets, chosen, meta)
            result.update(meta)
            result.update({"ok": True, "chosen": chosen, "pages": pages, "cache": "refreshed", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
            if args.tap:
                x, y = chosen["center"]
                result["planned_action"] = f"adb shell input tap {x} {y}"
                if not args.dry_run:
                    adb_tap(args.port, x, y)
                    time.sleep(args.wait)
                    _, after = observe(args)
                    result["after"] = after
                else:
                    result["dry_run"] = True
            return result
        if page < args.pages - 1:
            adb_swipe(args.port, int(width * 0.84), height // 2, int(width * 0.16), height // 2, 450)
            time.sleep(args.wait)

    if args.screenshot_on_fail:
        collect_screenshot(args.port, Path(args.screen))
        result["screenshot_path"] = str(Path(args.screen))
    result.update({"pages": pages, "error": "not_found", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
    return result


def find_launcher_icon(args: argparse.Namespace, app_targets: list[str], width: int, height: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    root, meta = observe(args)
    matches = search_nodes(root, app_targets, args.regex, args.match_limit)
    chosen, reason = choose_tap_match(matches, args.min_score, require_clickable=False)
    pages.append({"page": 1, "root_package": meta.get("root_package"), "matches": matches[:5], "decision": reason})
    if chosen:
        cache_launcher_match(app_targets, chosen, meta)
        return chosen, pages, meta

    if not args.no_cache:
        cache = load_launcher_cache()
        cached_entry = next((cache.get(target) for target in app_targets if cache.get(target)), None)
        current_page, _ = launcher_page(meta)
        if cached_entry and cached_entry.get("center") and cached_entry.get("page") and current_page:
            target_page = int(cached_entry["page"])
            delta = target_page - current_page
            for _ in range(abs(delta)):
                if delta > 0:
                    adb_swipe(args.port, int(width * 0.84), height // 2, int(width * 0.16), height // 2, 450)
                else:
                    adb_swipe(args.port, int(width * 0.16), height // 2, int(width * 0.84), height // 2, 450)
                time.sleep(args.wait)
            return {
                "text": cached_entry.get("text", ""),
                "desc": cached_entry.get("desc", ""),
                "bounds": cached_entry.get("bounds", ""),
                "center": cached_entry["center"],
                "score": 100,
                "source": "launcher_cache",
            }, pages, meta

    for page in range(1, args.pages):
        adb_swipe(args.port, int(width * 0.84), height // 2, int(width * 0.16), height // 2, 450)
        time.sleep(args.wait)
        root, meta = observe(args)
        matches = search_nodes(root, app_targets, args.regex, args.match_limit)
        chosen, reason = choose_tap_match(matches, args.min_score, require_clickable=False)
        pages.append({"page": page + 1, "root_package": meta.get("root_package"), "matches": matches[:5], "decision": reason})
        if chosen:
            cache_launcher_match(app_targets, chosen, meta)
            return chosen, pages, meta
    return None, pages, meta


def run_launch_and_tap(args: argparse.Namespace) -> dict[str, Any]:
    start = time.perf_counter()
    result = base_result(args)
    width, height = screen_xy(args.port)
    adb_keyevent(args.port, 3)
    time.sleep(args.wait)
    if args.trust_cache and not args.no_cache:
        cache = load_launcher_cache()
        cached_entry = cache.get(args.app)
        if cached_entry and cached_entry.get("center"):
            app_match = {
                "text": cached_entry.get("text", ""),
                "desc": cached_entry.get("desc", ""),
                "bounds": cached_entry.get("bounds", ""),
                "center": cached_entry["center"],
                "score": 100,
                "source": "launcher_cache_trusted",
            }
            pages = []
            home_meta = {"root_package": "unknown_cache_trusted", "visible_texts": []}
        else:
            app_match, pages, home_meta = find_launcher_icon(args, [args.app], width, height)
    else:
        app_match, pages, home_meta = find_launcher_icon(args, [args.app], width, height)
    result.update(home_meta)
    result["pages"] = pages
    result["app_chosen"] = app_match
    if not app_match:
        result.update({"error": "app_not_found", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result

    x, y = app_match["center"]
    result["launch_action"] = f"adb shell input tap {x} {y}"
    if args.dry_run:
        result.update({"ok": True, "dry_run": True, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result

    adb_tap(args.port, int(x), int(y))
    time.sleep(args.launch_wait)
    app_root, app_meta = observe(args)
    result["after_launch"] = app_meta
    if args.verify:
        already_matches = search_nodes(app_root, args.verify, False, args.match_limit)
        if already_matches:
            result.update(
                {
                    "ok": True,
                    "verify_matches": already_matches,
                    "skipped_target": "verify_already_visible",
                    "elapsed_ms": round((time.perf_counter() - start) * 1000),
                }
            )
            return result
    matches = search_nodes(app_root, args.targets, args.regex, args.match_limit)
    sensitive = [] if args.allow_sensitive else is_sensitive(app_root, args.targets)
    target_match, reason = choose_tap_match(matches, args.target_min_score, args.require_clickable)
    result.update({"target_matches": matches, "target_chosen": target_match, "decision": reason, "sensitive": sensitive})
    if sensitive:
        result.update({"error": "sensitive_terms_visible", "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result
    if not target_match:
        result.update({"error": reason, "elapsed_ms": round((time.perf_counter() - start) * 1000)})
        return result

    tx, ty = target_match["center"]
    result["target_action"] = f"adb shell input tap {tx} {ty}"
    adb_tap(args.port, int(tx), int(ty))
    time.sleep(args.wait)
    final_root, final_meta = observe(args)
    result["after"] = final_meta
    if args.verify:
        result["verify_matches"] = search_nodes(final_root, args.verify, False, args.match_limit)
        result["ok"] = bool(result["verify_matches"])
    else:
        result["ok"] = True
    result["elapsed_ms"] = round((time.perf_counter() - start) * 1000)
    return result


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--adb", default=None, help=f"ADB executable path. Defaults to {DEFAULT_ADB}.")
    parser.add_argument("--port", default="5037", help="ADB server port.")
    parser.add_argument("--xml", default=str(DEFAULT_XML), help="Where to save window XML.")
    parser.add_argument("--screen", default=str(DEFAULT_SCREEN), help="Where to save screenshot.")
    parser.add_argument("--regex", action="store_true", help="Treat targets as regular expressions.")
    parser.add_argument("--match-limit", type=int, default=12, help="Maximum matches returned.")
    parser.add_argument("--text-limit", type=int, default=20, help="Maximum visible texts returned.")
    parser.add_argument("--full-tree", action="store_true", help="Disable uiautomator --compressed.")
    parser.add_argument("--system-info", action="store_true", help="Include wm size and dumpsys focus metadata.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe and safely operate Android UI through ADB.")
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="Search the current UI and return compact JSON.")
    probe.add_argument("targets", nargs="*", help="Text/desc/resource-id strings to search.")
    probe.add_argument("--screenshot", choices=("never", "always", "when-missing"), default="when-missing")
    add_common(probe)

    tap = sub.add_parser("find-and-tap", help="Safely tap a uniquely identified target, then verify.")
    tap.add_argument("targets", nargs="+", help="Target strings to search and tap.")
    tap.add_argument("--verify", nargs="*", default=[], help="Texts expected after tap.")
    tap.add_argument("--min-score", type=int, default=90)
    tap.add_argument("--require-clickable", action="store_true")
    tap.add_argument("--allow-sensitive", action="store_true")
    tap.add_argument("--dry-run", action="store_true")
    tap.add_argument("--wait", type=float, default=0.8)
    tap.add_argument("--screenshot-on-fail", action="store_true")
    add_common(tap)

    close_ad = sub.add_parser("close-ad", help="Find and tap a likely skip/close ad control.")
    close_ad.add_argument("--min-score", type=int, default=96)
    close_ad.add_argument("--dry-run", action="store_true")
    close_ad.add_argument("--wait", type=float, default=0.8)
    close_ad.add_argument("--screenshot-on-fail", action="store_true")
    close_ad.set_defaults(targets=AD_CLOSE_TERMS)
    add_common(close_ad)

    recent = sub.add_parser("recent-clean", help="Open recent tasks and clear the matched app card.")
    recent.add_argument("targets", nargs="+", help="App label/package text to find in recents.")
    recent.add_argument("--min-score", type=int, default=80)
    recent.add_argument("--dry-run", action="store_true")
    recent.add_argument("--wait", type=float, default=0.8)
    recent.add_argument("--screenshot", action="store_true")
    add_common(recent)

    home = sub.add_parser("home-find", help="Return home, swipe launcher pages, and find an app icon.")
    home.add_argument("targets", nargs="+", help="Launcher icon label to find.")
    home.add_argument("--pages", type=int, default=4)
    home.add_argument("--min-score", type=int, default=90)
    home.add_argument("--tap", action="store_true")
    home.add_argument("--dry-run", action="store_true")
    home.add_argument("--no-cache", action="store_true", help="Disable launcher icon cache.")
    home.add_argument("--trust-cache", action="store_true", help="Tap cached launcher coordinates without first dumping home XML.")
    home.add_argument("--wait", type=float, default=0.6)
    home.add_argument("--screenshot-on-fail", action="store_true")
    add_common(home)

    combo = sub.add_parser("launch-and-tap", help="Open an app from launcher, then tap a target inside it.")
    combo.add_argument("app", help="Launcher app label to open.")
    combo.add_argument("targets", nargs="+", help="In-app target strings to tap after launch.")
    combo.add_argument("--verify", nargs="*", default=[], help="Texts expected after final tap.")
    combo.add_argument("--pages", type=int, default=4)
    combo.add_argument("--min-score", type=int, default=90, help="Minimum score for launcher app match.")
    combo.add_argument("--target-min-score", type=int, default=90, help="Minimum score for in-app target match.")
    combo.add_argument("--require-clickable", action="store_true")
    combo.add_argument("--allow-sensitive", action="store_true")
    combo.add_argument("--dry-run", action="store_true")
    combo.add_argument("--no-cache", action="store_true", help="Disable launcher icon cache.")
    combo.add_argument("--trust-cache", action="store_true", help="Tap cached launcher coordinates without first dumping home XML.")
    combo.add_argument("--wait", type=float, default=0.6)
    combo.add_argument("--launch-wait", type=float, default=1.2)
    add_common(combo)
    return parser


def normalize_argv(argv: list[str]) -> list[str]:
    if len(argv) > 1 and argv[1] not in COMMANDS and not argv[1].startswith("-"):
        return [argv[0], "probe", *argv[1:]]
    return argv


def main() -> int:
    global ACTIVE_ADB_PATH
    parser = build_parser()
    args = parser.parse_args(normalize_argv(sys.argv)[1:])
    ACTIVE_ADB_PATH = args.adb
    start = time.perf_counter()
    try:
        if args.command == "probe":
            result = run_probe(args)
        elif args.command == "find-and-tap":
            result = run_find_and_tap(args)
        elif args.command == "close-ad":
            result = run_close_ad(args)
        elif args.command == "recent-clean":
            result = run_recent_clean(args)
        elif args.command == "home-find":
            result = run_home_find(args)
        elif args.command == "launch-and-tap":
            result = run_launch_and_tap(args)
        else:
            raise RuntimeError(f"unknown command: {args.command}")
    except Exception as exc:
        result = base_result(args)
        result["error"] = str(exc)
        result["elapsed_ms"] = round((time.perf_counter() - start) * 1000)
        if getattr(args, "screenshot_on_fail", False):
            try:
                collect_screenshot(args.port, Path(args.screen))
                result["screenshot_path"] = str(Path(args.screen))
            except Exception:
                pass
    return print_json(result, args.pretty)


if __name__ == "__main__":
    raise SystemExit(main())
