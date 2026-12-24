"""Наблюдатель за официальными строками PvZ2C (Android): новые, изменённые и удалённые ключи.

sync_official.py дописывает в перевод только новые ключи. Разработчики же часто меняют текст у старых ключей
(награды ивентов и т. п.) — перевод таких ключей устаревает. Этот скрипт хранит снимок официального файла
в official/<версия>/android/pvz2_l.txt и при любом отличии:
  - пишет таблицу изменений в сводку запуска (GITHUB_STEP_SUMMARY);
  - отправляет сообщение в Telegram, если заданы секреты TG_BOT_TOKEN и TG_CHAT_ID;
  - обновляет снимок (коммит делает workflow watch_official.yml).
Перевод не трогает.

python watch_official.py [--dry-run]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from sync_official import fetch_official_lawnstrings, latest_android, markdown_cell, parse_entries, vkey

ROOT = Path(__file__).resolve().parent
OFFICIAL = ROOT / "official"
EXAMPLES = 12


def snapshot_path(version: str) -> Path:
    return OFFICIAL / version / "android" / "pvz2_l.txt"


def latest_snapshot() -> tuple[str, Path] | None:
    if not OFFICIAL.is_dir():
        return None
    found = [(p.parent.parent.name, p) for p in OFFICIAL.glob("*/android/pvz2_l.txt")]
    return max(found, key=lambda x: vkey(x[0])) if found else None


def texts(data: bytes) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in parse_entries(data):
        vals = out.setdefault(key, [])
        value = value.strip("\r\n")
        if value not in vals:
            vals.append(value)
    return out


def diff(old: bytes, new: bytes):
    a, b = texts(old), texts(new)
    added = [(k, "", " ¦ ".join(b[k])) for k in b if k not in a]
    changed = [(k, " ¦ ".join(a[k]), " ¦ ".join(b[k])) for k in b if k in a and a[k] != b[k]]
    removed = [(k, " ¦ ".join(a[k]), "") for k in a if k not in b]
    return added, changed, removed


def summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text)


def table(title: str, rows) -> str:
    if not rows:
        return ""
    lines = [f"#### {title}: {len(rows)}", "", "| Ключ | Было | Стало |", "| --- | --- | --- |"]
    for k, old, new in rows:
        lines.append(f"| `{markdown_cell(k)}` | {markdown_cell(old)} | {markdown_cell(new)} |")
    return "\n".join(lines) + "\n\n"


def run_url() -> str:
    server, repo, run = (os.environ.get(x, "") for x in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run}" if repo and run else ""


def telegram(text: str) -> None:
    token, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    if not token or not chat:
        print("Telegram: секреты TG_BOT_TOKEN / TG_CHAT_ID не заданы — сообщение не отправлено")
        return
    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", body, timeout=30) as r:
        print("Telegram:", json.load(r).get("ok"))


def short(s: str, n: int = 60) -> str:
    s = s.replace("\r\n", " ").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def message(version: str, prev: str | None, added, changed, removed) -> str:
    head = f"<b>PvZ2C {version}: изменились официальные строки</b>"
    if prev and prev != version:
        head = f"<b>PvZ2C: вышла версия {version}</b> (была {prev})"
    lines = [head, f"Новых: {len(added)}, изменено: {len(changed)}, удалено: {len(removed)}", ""]
    for mark, rows in (("✏️", changed), ("➕", added), ("➖", removed)):
        for k, old, new in rows[:EXAMPLES]:
            if mark == "✏️":
                lines.append(f"{mark} <code>{html.escape(k)}</code>: {html.escape(short(old))} → {html.escape(short(new))}")
            else:
                lines.append(f"{mark} <code>{html.escape(k)}</code>: {html.escape(short(new or old))}")
        if len(rows) > EXAMPLES:
            lines.append(f"… ещё {len(rows) - EXAMPLES}")
    url = run_url()
    if url:
        lines += ["", f'<a href="{url}">Полная таблица</a>']
    text = "\n".join(lines)
    return text if len(text) < 4000 else text[:3990] + "…"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    version = latest_android()
    if not version:
        raise SystemExit("не удалось узнать официальную версию Android")
    data = fetch_official_lawnstrings("android")
    last = latest_snapshot()
    target = snapshot_path(version)

    if last is None:
        if not args.dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        summary(f"### Официальные строки {version}\n\nСнимка не было — создан, сравнивать пока не с чем.\n")
        return

    prev, prev_path = last
    old = prev_path.read_bytes()
    if old == data and prev == version:
        summary(f"### Официальные строки {version}\n\nБез изменений.\n")
        return

    added, changed, removed = diff(old, data)
    title = f"### Официальные строки {version}" + (f" (снимок был от {prev})" if prev != version else "")
    summary(title + "\n\n" + (table("Изменённые", changed) + table("Новые", added) + table("Удалённые", removed)
                              or "Файл изменился, но ключи и тексты те же.\n"))
    if args.dry_run:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    if added or changed or removed or prev != version:
        telegram(message(version, prev, added, changed, removed))


if __name__ == "__main__":
    main()
