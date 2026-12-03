#!/usr/bin/env python3
"""Stateless Telegram poller for GitHub Actions (stdlib only).

Reads pending updates, validates the sender against TG_ALLOWED_USERS, and dispatches the studio workflow
in the private repo (TARGET_REPO). Confirms updates so they are not processed twice.
Env: TG_BOT_TOKEN, TG_CHAT_ID, TG_ALLOWED_USERS, GH_PAT, TARGET_REPO (owner/name).
styles.json (next to this file) is the style catalog. Source of both files: yt-studio/bot/poller/.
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
REMIND_WF = "remind.yml"
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "styles.json"), encoding="utf-8") as _f:
    CATALOG = json.load(_f)
STYLES = {s["id"]: s for s in CATALOG["styles"]}
MARK = {"ok": "✅", "port": "🧪", "3d": "🐢"}
LEGEND = "Стили: ✅ проверен · 🧪 переносится при сборке · 🐢 3D, долгий рендер"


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
        "/autopilot <тема> — своя тема (спрошу формат и стиль)\n/status — что идёт\n/cancel — остановить\n"
        "Готовое видео придёт на проверку: Принять (загрузка на YouTube как private) или Правки. Public ставится вручную.\n"
        "Бот проверяет сообщения раз в ~5 минут: ответ приходит с задержкой.")


def send(text, thread, kb=None):
    f = {"chat_id": CHAT, "text": text}
    if kb:
        f["reply_markup"] = kb
    if thread:
        f["message_thread_id"] = thread
    tg("sendMessage", **f)


def ask_format(prefix, text, thread):
    """Ask what to generate; the format letter is appended to the callback prefix."""
    send(text, thread, {"inline_keyboard": [[{"text": "🎬 Длинное видео", "callback_data": prefix + ":L"},
                                             {"text": "📱 Short", "callback_data": prefix + ":S"}]]})


def recommend(topic):
    """Three styles by topic keywords. A heuristic: the channel has too little data for analytics yet."""
    low = topic.lower()
    for rule in CATALOG["rules"]:
        if any(re.search(r"(?<!\w)" + re.escape(w), low) for w in rule["words"]):
            return rule["styles"]
    return CATALOG["default"]


def topic_of(text):
    """Topic from a bot message: everything after "Тема:" up to the trailing question."""
    if "Тема:" not in text:
        return ""
    return text.split("Тема:", 1)[1].rsplit("\n\n—", 1)[0].strip()


def recs_of(job, text):
    if job == "a":
        return recommend(topic_of(text))
    m = re.search(r"Рекомендую: ([a-z0-9\-, ]+)", text)
    ids = [s.strip() for s in m.group(1).split(",")] if m else []
    return [s for s in ids if s in STYLES][:3] or CATALOG["default"]


def _btn(text, data):
    return {"text": text, "callback_data": data}


def _label(sid):
    return f"{MARK[STYLES[sid]['mark']]} {STYLES[sid]['name']}"


def _pairs(buttons):
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def picker(job, fmt, view, text):
    """Inline keyboard of the style picker. job: g1|g2|g3|a, fmt: L|S, view: r | c | c.<cat> | s.<style>."""
    p = f"p:{job}:{fmt}:"
    kind, _, key = view.partition(".")
    if kind == "c" and key:
        rows = _pairs([_btn(_label(s["id"]), p + "s." + s["id"]) for s in CATALOG["styles"] if s["cat"] == key])
        rows.append([_btn("⬅️ Категории", p + "c")])
    elif kind == "c":
        rows = _pairs([_btn(c["name"], p + "c." + c["id"]) for c in CATALOG["categories"]])
        rows.append([_btn("⬅️ Рекомендации", p + "r")])
    elif kind == "s" and key in STYLES:
        what = "длинное" if fmt == "L" else "Short"
        rows = [[_btn(f"🚀 Запустить {what}: {STYLES[key]['name']}"[:60], p + "go." + key)]]
        if fmt == "L" and STYLES[key]["mark"] == "3d":
            rows.append([_btn("⚠️ 3D только в ключевых сценах", p + "s." + key)])
        rows.append([_btn("⬅️ Другой стиль", p + "r")])
    else:
        rows = [[_btn("⭐ " + _label(s), p + "s." + s)] for s in recs_of(job, text)]
        rows.append([_btn(f"🎨 Все стили ({len(STYLES)})", p + "c")])
    return {"inline_keyboard": rows}


def set_keyboard(msg, kb):
    if msg.get("message_id"):
        tg("editMessageReplyMarkup", chat_id=CHAT, message_id=msg["message_id"], reply_markup=kb)


def start_job(job, fmt, style, msg, thread):
    long_short = "long" if fmt == "L" else "short"
    if job == "a":
        topic = topic_of(msg.get("text") or "")
        if not topic:
            return
        lock_buttons(msg)
        dispatch("auto", f"{long_short} style={style} {topic}"[:3500], thread)
    else:
        lock_buttons(msg)
        dispatch("go", f"{job[1]} {long_short} style={style}", thread)


def mark_schedule(action, ident, thread):
    st, r = gh(f"/repos/{REPO}/actions/workflows/{REMIND_WF}/dispatches", "POST",
               {"ref": "main", "inputs": {"action": action, "id": ident, "thread": str(thread or "")}})
    if st != 204:
        say(f"❌ Не удалось обновить расписание ({st}): {r.get('error', '')}", thread)


def callback(d, msg, thread):
    """One inline button press from an allowed user in the allowed chat."""
    parts = d.split(":")
    text = msg.get("text") or ""
    head = parts[0]
    if head == "go" and len(parts) == 2 and parts[1] in ("1", "2", "3"):
        handle(f"/go {parts[1]}", thread)  # report buttons: ask the format now
    elif head == "gr" and len(parts) == 3 and parts[1] in ("1", "2", "3"):
        ids = [s for s in parts[2].split(".") if s in STYLES]
        ask_format(f"go:{parts[1]}", f"Вариант {parts[1]}. Что генерируем?\nРекомендую: {', '.join(ids)}\n{LEGEND}", thread)
    elif head == "go" and len(parts) == 3 and parts[1] in ("1", "2", "3") and parts[2] in ("L", "S"):
        set_keyboard(msg, picker("g" + parts[1], parts[2], "r", text))
    elif head == "af" and len(parts) == 2 and parts[1] in ("L", "S"):
        set_keyboard(msg, picker("a", parts[1], "r", text))
    elif head == "mk" and len(parts) == 2 and parts[1] in ("L", "S"):
        topic = topic_of(text + "\n\n—")
        if topic:
            new = f"Тема: {topic}\n\n— Выберите стиль.\n{LEGEND}"
            send(new, thread, picker("a", parts[1], "r", new))
    elif head == "p" and len(parts) == 4 and parts[1] in ("g1", "g2", "g3", "a") and parts[2] in ("L", "S"):
        kind, _, key = parts[3].partition(".")
        if kind == "go" and key in STYLES:
            start_job(parts[1], parts[2], key, msg, thread)
        else:
            set_keyboard(msg, picker(parts[1], parts[2], parts[3], text))
    elif head in ("done", "week") and len(parts) == 2:
        lock_buttons(msg)
        mark_schedule(head, parts[1], thread)
    elif head == "ok" and len(d) > 3:
        lock_buttons(msg)
        dispatch("publish", d[3:], thread)
    elif head == "ed" and len(d) > 3:
        lock_buttons(msg)
        send(f"✏️ Правки к {d[3:]}\nОтветьте на это сообщение: что изменить (текст, озвучка, обложка, название...).", thread,
             {"force_reply": True, "selective": True, "input_field_placeholder": "Что поправить?"})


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
        ask_format(f"go:{rest}", f"Вариант {rest}. Что генерируем?\n{LEGEND}", thread)
    elif cmd == "/autopilot" and rest:
        ask_format("af", f"Тема: {rest[:3000]}\n\n— Что генерируем?\n{LEGEND}", thread)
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
                    callback(cq.get("data", ""), msg, msg.get("message_thread_id"))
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
