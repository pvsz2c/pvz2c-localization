"""Sync raw lawnstrings with the official PvZ2C CDN.

Existing translations stay untouched. New official keys are appended with the
official Chinese text. If nothing changed, the script writes nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from main import decode

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "raw"
COMMIT_MSG = ROOT / ".sync_message"
LATEST_URL = "https://pvz2.ditwan.cn/backend/api/latest_version/get_latest_version"
CDN = {
    "android": "https://pvz2cdn.ditwan.cn/ad/res_release/",
    "ios": "https://pvz2cdn.ditwan.cn/ios/res_release/",
}
FILE_FOR_PLATFORM = {
    "android": "android_file.txt",
    "ios": "ios_file.txt",
}


def vkey(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "pvz2c-localization-sync"})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except OSError as exc:
            last_error = exc
            if attempt == 2:
                break
            time.sleep(2)
    raise RuntimeError(f"failed to download {url}: {last_error}")


def latest_android() -> str | None:
    req = urllib.request.Request(
        LATEST_URL,
        data=b"",
        method="POST",
        headers={
            "Content-Type": "application/json;charset=UTF-8",
            "token": "null",
            "Origin": "https://pvz2.ditwan.cn",
            "Referer": "https://pvz2.ditwan.cn/",
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.load(resp)["latestVersions"]
    versions = [
        row["version"]
        for row in rows
        if row.get("qudao") != "iOS"
        and row.get("status") == 1
        and re.fullmatch(r"\d+\.\d+\.\d+", row.get("version", ""))
        and row["version"] != "0.0.0"
    ]
    return max(versions, key=vkey) if versions else None


def fetch_official_lawnstrings(platform: str) -> bytes:
    base = CDN[platform]
    meta = json.loads(decode(http_get(base + "file_list.txt")).decode("utf-8-sig"))
    name = meta["File"]["Name"]
    expected = meta["File"]["Hash"]
    payload = decode(http_get(base + name))
    import hashlib

    actual = hashlib.md5(payload).hexdigest()
    if actual != expected:
        raise RuntimeError(f"{platform} lawnstrings hash {actual} != file_list {expected}")
    if not payload.startswith(b"\xef\xbb\xbf"):
        payload = b"\xef\xbb\xbf" + payload
    return payload


def parse_entries(data: bytes) -> list[tuple[str, str]]:
    text = data.decode("utf-8-sig")
    lines = text.splitlines()
    items: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("[") and line.endswith("]"):
            key = line[1:-1]
            i += 1
            value_lines: list[str] = []
            while i < len(lines) and not (lines[i].startswith("[") and lines[i].endswith("]")):
                value_lines.append(lines[i])
                i += 1
            items.append((key, "\n".join(value_lines)))
        else:
            i += 1
    return items


def existing_versions() -> list[str]:
    if not RAW.is_dir():
        return []
    versions = [path.name for path in RAW.iterdir() if path.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+", path.name)]
    return sorted(versions, key=vkey)


def previous_version(current: str) -> str | None:
    older = [version for version in existing_versions() if vkey(version) < vkey(current)]
    return older[-1] if older else None


def language_dirs(version: str) -> list[Path]:
    folder = RAW / version
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.is_dir())


def append_missing_keys(current: bytes, official: bytes) -> tuple[bytes, list[tuple[str, str]]]:
    current_keys = [key for key, _ in parse_entries(current)]
    official_entries = parse_entries(official)
    seen = set(current_keys)
    missing = [(key, value) for key, value in official_entries if key not in seen]
    if not missing:
        return current, []

    text = current.decode("utf-8-sig")
    newline = "\r\n" if b"\r\n" in current else "\n"
    if text and not text.endswith(("\n", "\r\n")):
        text += newline
    chunks = [text]
    added: list[tuple[str, str]] = []
    for key, value in missing:
        chunks.append(f"[{key}]{newline}")
        if value:
            chunks.append(value.replace("\n", newline))
            if not value.endswith("\n"):
                chunks.append(newline)
        chunks.append(newline)
        added.append((key, value))
        seen.add(key)
    return ("\ufeff" + "".join(chunks)).encode("utf-8"), added


def markdown_cell(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", "<br>")
        .replace("\n", "<br>")
        .replace("\r", "<br>")
    )


def write_job_summary(body: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    with open(summary, "a", encoding="utf-8") as fh:
        fh.write(body)


def changes_table(rows: list[tuple[str, str, str]]) -> str:
    lines = [
        "| File | Key | Value |",
        "| --- | --- | --- |",
    ]
    for path, key, value in rows:
        lines.append(f"| `{path}` | `{markdown_cell(key)}` | {markdown_cell(value.strip())} |")
    return "\n".join(lines)


def ensure_version_tree(version: str) -> None:
    target = RAW / version
    if target.is_dir():
        return
    prev = previous_version(version)
    if prev is None:
        target.mkdir(parents=True, exist_ok=True)
        return
    for lang_dir in language_dirs(prev):
        dest = target / lang_dir.name
        dest.mkdir(parents=True, exist_ok=True)
        for name in FILE_FOR_PLATFORM.values():
            src = lang_dir / name
            if src.is_file():
                (dest / name).write_bytes(src.read_bytes())


def sync_file(path: Path, official: bytes) -> list[tuple[str, str]]:
    current = path.read_bytes() if path.is_file() else b"\xef\xbb\xbf"
    updated, added = append_missing_keys(current, official)
    if updated != current:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(updated)
    return added


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    version = latest_android()
    if not version:
        raise SystemExit("could not determine latest official Android version")
    print(f"latest official Android version: {version}")

    is_new_version = not (RAW / version).is_dir()
    if not args.dry_run:
        ensure_version_tree(version)

    log: list[str] = []
    if is_new_version:
        # The new raw/<version> tree must be committed even when the strings have no new keys.
        log.append(f"raw/{version}: created from the previous version")
        print(log[-1])
    table_rows: list[tuple[str, str, str]] = []
    platforms_needed = set()
    version_dir = RAW / version
    if version_dir.is_dir():
        for lang_dir in language_dirs(version):
            if (lang_dir / "android_file.txt").is_file():
                platforms_needed.add("android")
            if (lang_dir / "ios_file.txt").is_file():
                platforms_needed.add("ios")
    if not platforms_needed:
        platforms_needed.add("android")

    official_by_platform = {platform: fetch_official_lawnstrings(platform) for platform in sorted(platforms_needed)}

    languages = language_dirs(version)
    if not languages:
        languages = [version_dir / "ru"]

    for lang_dir in languages:
        for platform, filename in FILE_FOR_PLATFORM.items():
            path = lang_dir / filename
            if platform not in official_by_platform:
                continue
            if not path.is_file() and filename != "android_file.txt":
                continue
            if args.dry_run:
                current = path.read_bytes() if path.is_file() else b"\xef\xbb\xbf"
                _updated, added = append_missing_keys(current, official_by_platform[platform])
            else:
                added = sync_file(path, official_by_platform[platform])
            rel = path.relative_to(ROOT).as_posix()
            if added:
                log.append(f"{rel}: added {len(added)} key(s)")
                print(log[-1])
                for key, value in added:
                    table_rows.append((rel, key, value))
            else:
                print(f"{rel}: already up to date")

    if not log:
        print("nothing new.")
        write_job_summary("### Синхронизация официальных lawnstrings\n\nНовых ключей локализации нет\n")
        return

    table = changes_table(table_rows) if table_rows else "\n".join(log)
    print(table)
    if args.dry_run:
        return

    COMMIT_MSG.write_text("sync official lawnstrings\n\n" + "\n".join(log) + "\n", encoding="utf-8")
    write_job_summary("### Синхронизация официальных lawnstrings\n\n" + table + "\n")


if __name__ == "__main__":
    main()
