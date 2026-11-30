#!/usr/bin/env python3
"""Stateless Telegram poller for GitHub Actions (stdlib only).

Reads pending updates, validates the sender against TG_ALLOWED_USERS, and dispatches the studio workflow
in the private repo (TARGET_REPO). Confirms updates so they are not processed twice.
Env: TG_BOT_TOKEN, TG_CHAT_ID, TG_ALLOWED_USERS, GH_PAT, TARGET_REPO (owner/name).
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

TOKEN = os.environ["TG_BOT_TOKEN"]
CHAT = int(os.environ["TG_CHAT_ID"])
ALLOWED = {int(x) for x in re.split(r"[,\s]+", os.environ.get("TG_ALLOWED_USERS", "")) if x.strip().isdigit()}
PAT = os.environ["GH_PAT"]
REPO = os.environ["TARGET_REPO"]
WF = "studio.yml"


def tg(method, **f):
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}", data=json.dumps(f).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e:
        print("tg error", method, e.code, e.read()[:200])
        return {"ok": False, "result": []}


def gh(path, method="GET", body=None):
    req = urllib.request.Request(f"https://api.github.com{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {PAT}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode()[:300]}


def say(text, thread=None):
    f = {"chat_id": CHAT, "text": text[:3900]}
    if thread:
        f["message_thread_id"] = thread
    tg("sendMessage", **f)


HELP = ("ZERO HOUR\n/pulse — аналитика, конкуренты и 3 идеи\n/go 1|2|3 — запустить вариант из последнего отчёта\n"
        "/autopilot <тема> — своя тема\n/status — что идёт\n/cancel — остановить\n"
        "Бот проверяет сообщения раз в ~5 минут: ответ придёт с задержкой. Видео загружается на YouTube как private; Public ставится вручную.")


def dispatch(kind, arg, thread):
    st, r = gh(f"/repos/{REPO}/actions/workflows/{WF}/dispatches", "POST",
               {"ref": "main", "inputs": {"kind": kind, "arg": arg, "thread": str(thread or "")}})
    if st == 204:
        say(f"▶️ Принято: {kind} {arg}".strip() + ". Запуск в GitHub Actions, жду результат здесь.", thread)
    else:
        say(f"❌ Не удалось запустить ({st}): {r.get('error', '')}", thread)


def handle(text, thread):
    cmd, _, rest = text.strip().partition(" ")
    cmd, rest = cmd.split("@")[0].lower(), rest.strip()
    if cmd in ("/start", "/help"):
        say(HELP, thread)
    elif cmd == "/pulse":
        dispatch("pulse", "", thread)
    elif cmd == "/go" and rest in ("1", "2", "3"):
        dispatch("go", rest, thread)
    elif cmd == "/autopilot" and rest:
        dispatch("auto", rest[:300], thread)
    elif cmd == "/status":
        st, r = gh(f"/repos/{REPO}/actions/runs?per_page=5")
        runs = [x for x in r.get("workflow_runs", []) if x.get("path", "").endswith(WF)]
        if st != 200 or not runs:
            say("Задач нет.", thread)
        else:
            say("\n".join(f"{x['status']}/{x.get('conclusion') or '-'} · {x['created_at'][:16]} · {x['display_title'][:40]}" for x in runs), thread)
    elif cmd == "/cancel":
        st, r = gh(f"/repos/{REPO}/actions/runs?status=in_progress&per_page=5")
        n = 0
        for x in r.get("workflow_runs", []):
            if x.get("path", "").endswith(WF):
                gh(f"/repos/{REPO}/actions/runs/{x['id']}/cancel", "POST")
                n += 1
        say("Остановлено." if n else "Нечего останавливать.", thread)
    else:
        say("Не понял. /help", thread)


def main():
    res = tg("getUpdates", timeout=0, allowed_updates=["message", "callback_query"])
    ups = res.get("result", [])
    if not ups:
        return
    for u in ups:
        try:
            if "callback_query" in u:
                cq = u["callback_query"]
                tg("answerCallbackQuery", callback_query_id=cq["id"])
                msg = cq.get("message", {})
                if cq["from"]["id"] in ALLOWED and msg.get("chat", {}).get("id") == CHAT:
                    d, th = cq.get("data", ""), msg.get("message_thread_id")
                    if d.startswith("go:") and d[3:] in ("1", "2", "3"):
                        handle(f"/go {d[3:]}", th)
                continue
            m = u.get("message")
            if not m or m.get("chat", {}).get("id") != CHAT or m.get("from", {}).get("id") not in ALLOWED:
                continue
            text, th = (m.get("text") or "").strip(), m.get("message_thread_id")
            if text.startswith("/"):
                handle(text, th)
            elif text in ("1", "2", "3"):
                handle(f"/go {text}", th)
        except Exception as e:
            print("update error", e)
    tg("getUpdates", offset=max(u["update_id"] for u in ups) + 1, timeout=0)


if __name__ == "__main__":
    main()
