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
import time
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
        return json.load(urllib.request.urlopen(req, timeout=75))
    except urllib.error.HTTPError as e:
        print("tg error", method, e.code, e.read()[:200])
        return {"ok": False, "result": []}
    except Exception as e:  # network blip or long-poll timeout
        print("tg net error", method, e)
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


HELP = ("ZERO HOUR\n/pulse — аналитика, конкуренты и 3 идеи\n/go 1|2|3 — вариант из последнего отчёта (спрошу: видео или Short)\n"
        "/autopilot <тема> — своя тема (спрошу формат)\n/status — что идёт\n/cancel — остановить\n"
        "Готовое видео придёт на проверку: Принять (загрузка на YouTube как private) или Правки. Public ставится вручную.\n"
        "Бот проверяет сообщения раз в ~5 минут: ответ приходит с задержкой.")


def ask_format(prefix, text, thread):
    """Ask what to generate; the format letter is appended to the callback prefix."""
    kb = {"inline_keyboard": [[{"text": "🎬 Длинное видео", "callback_data": prefix + ":L"},
                                {"text": "📱 Short", "callback_data": prefix + ":S"}]]}
    f = {"chat_id": CHAT, "text": text, "reply_markup": kb}
    if thread:
        f["message_thread_id"] = thread
    tg("sendMessage", **f)


RECENT: dict = {}  # (kind, arg) -> time of last dispatch; the loop process lives hours, so this catches double presses
DEDUP_SECONDS = 600


def lock_buttons(msg):
    """Remove the inline keyboard so the same button cannot be pressed twice."""
    if msg.get("message_id"):
        tg("editMessageReplyMarkup", chat_id=CHAT, message_id=msg["message_id"], reply_markup={"inline_keyboard": []})


def dispatch(kind, arg, thread):
    now = time.time()
    for k in [k for k, t in RECENT.items() if now - t > DEDUP_SECONDS]:
        del RECENT[k]
    if (kind, arg) in RECENT:
        say(f"⏳ Это уже запущено ({kind}), повторно не запускаю.", thread)
        return
    RECENT[(kind, arg)] = now
    st, r = gh(f"/repos/{REPO}/actions/workflows/{WF}/dispatches", "POST",
               {"ref": "main", "inputs": {"kind": kind, "arg": arg, "thread": str(thread or "")}})
    if st == 204:
        say(f"▶️ Принято: {kind} {arg.split('|')[0]}".strip() + ". Запускаю на сервере, статус появится через 1–2 минуты.", thread)
    else:
        RECENT.pop((kind, arg), None)  # allow a retry
        say(f"❌ Не удалось запустить ({st}): {r.get('error', '')}", thread)


def handle(text, thread):
    bits = text.strip().split(None, 1)
    cmd, rest = (bits[0] if bits else ""), (bits[1] if len(bits) > 1 else "")
    cmd, rest = cmd.split("@")[0].lower(), rest.strip()
    if cmd in ("/start", "/help"):
        say(HELP, thread)
    elif cmd == "/pulse":
        dispatch("pulse", "", thread)
    elif cmd == "/go" and rest in ("1", "2", "3"):
        ask_format(f"go:{rest}", f"Вариант {rest}. Что генерируем?", thread)
    elif cmd == "/autopilot" and rest:
        ask_format("af", f"Тема: {rest[:3000]}\n\n— Что генерируем?", thread)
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


def process(ups):
    for u in ups:
        try:
            if "callback_query" in u:
                cq = u["callback_query"]
                tg("answerCallbackQuery", callback_query_id=cq["id"])
                msg = cq.get("message", {})
                if cq["from"]["id"] in ALLOWED and msg.get("chat", {}).get("id") == CHAT:
                    d, th = cq.get("data", ""), msg.get("message_thread_id")
                    parts = d.split(":")
                    if parts[0] == "go" and len(parts) == 2 and parts[1] in ("1", "2", "3"):
                        handle(f"/go {parts[1]}", th)  # report buttons: ask the format now
                    elif parts[0] == "go" and len(parts) == 3 and parts[1] in ("1", "2", "3") and parts[2] in ("L", "S"):
                        lock_buttons(msg)
                        dispatch("go", f"{parts[1]} {'long' if parts[2] == 'L' else 'short'}", th)
                    elif parts[0] == "af" and len(parts) == 2 and parts[1] in ("L", "S"):
                        body = (msg.get("text") or "").removeprefix("Тема:")
                        topic = body.rsplit("— Что генерируем?", 1)[0].strip()
                        if topic:
                            lock_buttons(msg)
                            dispatch("auto", f"{'long' if parts[1] == 'L' else 'short'} {topic}"[:3500], th)
                    elif parts[0] == "ok" and len(d) > 3:
                        lock_buttons(msg)
                        dispatch("publish", d[3:], th)
                    elif parts[0] == "ed" and len(d) > 3:
                        lock_buttons(msg)
                        f = {"chat_id": CHAT, "text": f"✏️ Правки к {d[3:]}\nОтветьте на это сообщение: что изменить (текст, озвучка, обложка, название...).",
                             "reply_markup": {"force_reply": True, "selective": True, "input_field_placeholder": "Что поправить?"}}
                        if th:
                            f["message_thread_id"] = th
                        tg("sendMessage", **f)
                continue
            m = u.get("message")
            if not m or m.get("chat", {}).get("id") != CHAT or m.get("from", {}).get("id") not in ALLOWED:
                continue
            text, th = (m.get("text") or "").strip(), m.get("message_thread_id")
            rt = m.get("reply_to_message") or {}
            if rt.get("from", {}).get("is_bot") and (rt.get("text") or "").startswith("✏️ Правки к ") and text:
                slug = rt["text"].split("\n")[0].removeprefix("✏️ Правки к ").strip()
                dispatch("edit", f"{slug}|{text}"[:600], th)
            elif text.startswith("/"):
                handle(text, th)
            elif text in ("1", "2", "3"):
                handle(f"/go {text}", th)
        except Exception as e:
            print("update error", e)


def main():
    """Long-poll Telegram for LOOP_SECONDS (answers within seconds), then exit; the workflow restarts itself.
    LOOP_SECONDS=0 -> single pass (old behaviour)."""
    loop = int(os.environ.get("LOOP_SECONDS", "0"))
    end = time.time() + loop
    offset = None
    while True:
        wait = 0 if not loop else int(max(0, min(50, end - time.time())))
        f = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            f["offset"] = offset
        res = tg("getUpdates", **f)
        ups = res.get("result", [])
        if ups:
            offset = max(u["update_id"] for u in ups) + 1
            process(ups)
            tg("getUpdates", offset=offset, timeout=0)  # confirm before any restart
        if not loop or time.time() >= end:
            return
        if not res.get("ok", True):
            time.sleep(5)


if __name__ == "__main__":
    main()
