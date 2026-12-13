import hashlib
import hmac
import json
import os
import secrets
import ssl
import sqlite3
import sys
import time
from contextlib import contextmanager
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import ai
import mailer

from engine import DOMAINS, EVENTS, SCENARIO, advance, feedback, phase

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("POC_DB", ROOT / "data" / "classroom.sqlite3"))
DAY = 86400
RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_HOSTNAME"))
# Render的Web Service必須監聽0.0.0.0；POC_HOST只在本機或隧道模式生效。
HOST = "0.0.0.0" if RENDER else (os.environ.get("POC_HOST") or "127.0.0.1")
PUBLIC_HOST = os.environ.get("POC_PUBLIC_HOST") or os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")
PUBLIC_SCHEME = os.environ.get("POC_PUBLIC_SCHEME") or ("https" if RENDER or PUBLIC_HOST else "http")
CERT = os.environ.get("POC_CERT", "")
KEY = os.environ.get("POC_KEY", "")
ACCOUNTS = Path(os.environ.get("POC_ACCOUNTS", ROOT / "accounts.local.txt"))
TLS = bool(CERT or KEY)
LOGIN_FAILURES = {}
LOGIN_WINDOW = 300
LOGIN_MAX = 10


def session_cookie(token, max_age):
    parts = [f"poc={token}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
    if TLS or PUBLIC_SCHEME == "https":
        parts.append("Secure")
    return "; ".join(parts)


@contextmanager
def transaction():
    db = sqlite3.connect(DB, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def account_rows():
    """唯讀 accounts.local.txt。
    檔案格式：每行 `name role cohort password`（中間以空白分隔）
    若檔案不存在或無有效行，回傳 None（導致啟動時顯示提示，不產生隨機密碼）。"""
    rows = []
    if ACCOUNTS.is_file():
        for line in ACCOUNTS.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 4 and parts[1] in ("trainee", "instructor"):
                rows.append((parts[0], parts[1], parts[2], " ".join(parts[3:])))
    return rows if rows else None


def existing_users():
    """資料庫已有任一邀請帳號時回傳True；資料庫不存在或查詢失敗時回傳False。"""
    if not DB.is_file():
        return False
    try:
        with sqlite3.connect(DB, timeout=5) as db:
            return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def setup():
    rows = account_rows()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    admin = command in ("add-user", "reset-password", "list-users")
    if RENDER and not rows and not admin and not existing_users():
        message = ("Render部署未取得邀請帳號：請確認 accounts.local.txt 存在並有效，"
                   "或以add-user建立帳號。未設定時不會產生或印出隨機示範密碼。")
        print(message, file=sys.stderr, flush=True)
        sys.exit(1)
    DB.parent.mkdir(parents=True, exist_ok=True)
    with transaction() as db:
        db.executescript("""
        PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, role TEXT, cohort TEXT, salt TEXT, hash TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, name TEXT, expires REAL);
        CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, owner TEXT, cohort TEXT, expires REAL, data TEXT);
        CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, cohort TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS settings(cohort TEXT PRIMARY KEY, data TEXT);
        CREATE TABLE IF NOT EXISTS model_calls(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, role TEXT,
                                               provider TEXT, model TEXT, status TEXT, ms INTEGER,
                                               tin INTEGER, tout INTEGER, detail TEXT);
        """)
        if rows is None and not RENDER:
            for name, role, cohort in [("trainee", "trainee", "demo"), ("trainee2", "trainee", "demo"),
                                       ("instructor", "instructor", "demo"), ("outside", "instructor", "other")]:
                if db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                    continue
                password, salt = secrets.token_urlsafe(12), secrets.token_hex(16)
                db.execute("INSERT INTO users VALUES(?,?,?,?,?)", (name, role, cohort, salt, password_hash(password, salt)))
                print(f"本機示範登入  {name}  {password}", flush=True)
            return
        for name, role, cohort, password in rows or ():
            current = db.execute("SELECT role,cohort,salt,hash FROM users WHERE name=?", (name,)).fetchone()
            if (current and current["role"] == role and current["cohort"] == cohort
                    and hmac.compare_digest(current["hash"], password_hash(password, current["salt"]))):
                continue
            salt = secrets.token_hex(16)
            db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?,?)",
                       (name, role, cohort, salt, password_hash(password, salt)))
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            print(f"帳號已由檔案更新  {name}", flush=True)


class ApiError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def require(condition, status, message):
    if not condition:
        raise ApiError(status, message)


def settings(db, cohort):
    row = db.execute("SELECT data FROM settings WHERE cohort=?", (cohort,)).fetchone()
    return json.loads(row["data"]) if row else {"days": 30, "maxAttempts": 30}


def save(db, attempt):
    db.execute("UPDATE attempts SET data=? WHERE id=?", (json.dumps(attempt, ensure_ascii=False), attempt["id"]))


def record_model_calls(db, journal):
    for call in journal or []:
        db.execute("INSERT INTO model_calls(at,role,provider,model,status,ms,tin,tout,detail) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (time.time(), call.get("role"), call.get("provider"), call.get("model"),
                    call.get("status"), call.get("ms"), call.get("tin"), call.get("tout"),
                    call.get("detail")))


def command_payload(attempt, body):
    audience, target, original = body.get("audience"), body.get("target"), body.get("text")
    if body.get("kind") == "OBSERVE":
        return dict(kind="OBSERVE", audience="PUBLIC", target=None, text="")
    require(body.get("kind") == "SPEAK" and isinstance(original, str)
            and original.strip() and len(original) <= 1000, 400, "請輸入1至1000字的教師發言")
    require(audience == "PUBLIC" and target is None or audience in ("TARGET_PUBLIC", "TARGET_PRIVATE")
            and isinstance(target, str) and target in attempt["scenario"]["roles"], 400, "請選擇有效受眾")
    return dict(kind="SPEAK", audience=audience, target=target, text=original)


def replay_view(attempt, previous):
    """重送回覆與首次回覆一致；郵件結果只從已保存的指令紀錄取出，不再寄送。"""
    data = view(attempt)
    if previous.get("mail"):
        data["mail"] = previous["mail"]
    return data


def submit_attempt_action(user, attempt_id, action, body):
    """Run model calls outside the database transaction, then commit atomically."""
    command_id = body.get("commandId")
    require(isinstance(command_id, str) and 0 < len(command_id) <= 80, 400, "缺少指令識別碼")
    signature = hashlib.sha256(json.dumps([action, body], sort_keys=True).encode()).hexdigest()
    with transaction() as db:
        a = lookup(db, user, attempt_id)
        require(a["owner"] == user["name"], 403, "只可操作本人的演練")
        if command_id in a["commands"]:
            previous = a["commands"][command_id]
            require(previous["signature"] == signature, 409, "同一指令識別碼的內容不同")
            return 200, replay_view(a, previous)
        require(body.get("version") == a["version"], 409, "畫面版本已更新，請重新載入")
        if action == "commands":
            require(a["status"] == "RUNNING", 409, "演練目前未進行")
            command = command_payload(a, body)
        else:
            require(a["status"] == "COMPLETED", 409, "演練需先結束")
            command = None
        snapshot = json.loads(json.dumps(a))

    adapter = ai if ai.enabled() else None
    deadline = ai.turn_deadline()
    journal = []
    if action == "commands":
        turn, events = advance(snapshot, command, ai=adapter, deadline=deadline, journal=journal)
    else:
        draft = feedback(snapshot, ai=adapter, deadline=deadline, journal=journal)

    # Record incurred model usage even if the later commit loses a race; cost visibility
    # must not depend on a successful classroom write.
    if journal:
        with transaction() as db:
            record_model_calls(db, journal)

    with transaction() as db:
        a = lookup(db, user, attempt_id)
        require(a["owner"] == user["name"], 403, "只可操作本人的演練")
        if command_id in a["commands"]:
            previous = a["commands"][command_id]
            require(previous["signature"] == signature, 409, "同一指令識別碼的內容不同")
            return 200, replay_view(a, previous)
        require(body.get("version") == a["version"], 409, "畫面版本已更新，請重新載入")
        record = dict(signature=signature, status="COMMITTED")
        if action == "commands":
            require(a["status"] == "RUNNING", 409, "演練目前未進行")
            a.setdefault("operations", []).append(dict(action="commands", at=time.time(),
                                                       commandId=command_id))
            turn.update(committedAt=time.time(), commandId=command_id)
            a["turns"].append(turn)
            a["events"] = events
            record["turn"] = turn["number"]
            if turn["number"] == 24:
                a["status"], a["completedReason"] = "COMPLETED", "TURN_LIMIT"
        else:
            require(a["status"] == "COMPLETED", 409, "演練需先結束")
            a.setdefault("operations", []).append(dict(action="feedback", at=time.time(),
                                                       commandId=command_id))
            a["feedback"] = draft
        a["commands"][command_id] = record
        a["version"] += 1
        save(db, a)

    # 回合已提交後才寄送；失敗只回報狀態，不回滾課堂狀態，也不重寄。
    result = view(a)
    if action != "commands" or not mailer.enabled():
        return 200, result
    sent, status = mailer.send_turn_record(a, turn)
    outcome = dict(sent=sent, status=status)
    result["mail"] = outcome
    try:
        with transaction() as db:
            saved = lookup(db, user, attempt_id)
            previous = saved["commands"].get(command_id)
            if previous is not None:
                previous["mail"] = outcome
                save(db, saved)
    except (ApiError, sqlite3.Error):
        # 郵件狀態僅供畫面提示，寫入失敗不影響已提交的回合。
        pass
    return 200, result


def new_attempt(db, user, scenario, retry=None):
    config = settings(db, user["cohort"])
    n = db.execute("SELECT COUNT(*) FROM attempts WHERE owner=?", (user["name"],)).fetchone()[0]
    require(n < config["maxAttempts"], 429, "已達示範演練保留筆數上限")
    now = time.time()
    attempt = dict(id=secrets.token_hex(12), owner=user["name"], cohort=user["cohort"], created=now,
                   expires=now + config["days"] * DAY, retry_of=retry, scenario=scenario, status="READY",
                   version=0, turns=[], commands={}, events=[
                       dict(id=f"E{i}", name=e[3], status="候選", reason="尚未到達適用條件")
                       for i, e in enumerate(EVENTS, 1)], feedback=[], reviews=[], survey=None)
    db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)", (attempt["id"], user["name"], user["cohort"],
               attempt["expires"], json.dumps(attempt, ensure_ascii=False)))
    return view(attempt)


def view(attempt):
    data = {key: value for key, value in attempt.items() if key != "commands"}
    data["phase"] = phase(len(attempt["turns"]))
    data["incomplete"] = any(t.get("number") != i or not t.get("messages")
                             for i, t in enumerate(attempt["turns"], 1))
    return data


def lookup(db, user, attempt_id):
    row = db.execute("SELECT * FROM attempts WHERE id=? AND cohort=?", (attempt_id, user["cohort"])).fetchone()
    require(row and (row["owner"] == user["name"] or user["role"] == "instructor"), 404, "找不到可存取的演練")
    return json.loads(row["data"])


def profile_data(body):
    obj = {k: body.get(k) for k in ("title", "brief", "source", "roles", "rubric")}
    return obj


def api(db, method, parts, body, user):
    if parts == ["me"]:
        return 200, user
    if parts == ["scenarios"] and method == "GET":
        profiles = db.execute("SELECT data FROM profiles WHERE cohort=?", (user["cohort"],))
        return 200, [SCENARIO] + [item for row in profiles for item in json.loads(row["data"])["published"]]
    if parts and parts[0] == "class-profiles":
        require(user["role"] == "instructor", 403, "僅師培教師可管理情境")
        if len(parts) == 1:
            if method == "GET":
                rows = db.execute("SELECT data FROM profiles WHERE cohort=?", (user["cohort"],))
                return 200, [json.loads(row["data"]) for row in rows]
            require(method == "POST", 405, "方法不適用")
            profile = dict(id=secrets.token_hex(8), revision=0, draft=profile_data(body), published=[])
            db.execute("INSERT INTO profiles VALUES(?,?,?)", (profile["id"], user["cohort"], json.dumps(profile)))
            return 201, profile
        row = db.execute("SELECT data FROM profiles WHERE id=? AND cohort=?", (parts[1], user["cohort"])).fetchone()
        require(row, 404, "找不到草稿")
        profile = json.loads(row["data"])
        require(body.get("revision") == profile["revision"], 409, "草稿版本已變更")
        if len(parts) == 2 and method == "PATCH":
            profile["draft"] = profile_data(body)
        elif parts[2:] == ["publish"] and method == "POST":
            d = profile["draft"]
            require(body.get("confirmed") is True, 400, "請勾選來源及內容核可")
            require(all(isinstance(d[k], str) and 0 < len(d[k].strip()) <= 1000 for k in ("title", "brief")), 400, "缺少情境名稱或任務說明")
            require(d["source"] == SCENARIO["source"] and d["rubric"] == list(DOMAINS), 400, "請提供合成來源標示及四領域規準")
            roles = d["roles"]
            require(isinstance(roles, dict) and roles.keys() == SCENARIO["roles"].keys(), 400, "須包含六名合成學生")
            for key, base in SCENARIO["roles"].items():
                role = roles[key]
                require(isinstance(role, dict) and role.keys() == base.keys() and role["group"] == base["group"]
                        and all(isinstance(value,str) and 0 < len(value.strip()) <= 200 for value in role.values()), 400, "角色欄位缺漏或組別錯誤")
            profile["published"].append(dict(SCENARIO, **d) | dict(id=profile["id"],
                version=str(len(profile["published"]) + 1), approvedBy=user["name"], approvedAt=time.time()))
        else:
            raise ApiError(405, "方法不適用")
        profile["revision"] += 1
        db.execute("UPDATE profiles SET data=? WHERE id=?", (json.dumps(profile), profile["id"]))
        return 200, profile
    if len(parts) == 3 and parts[0] == "cohorts":
        require(user["role"] == "instructor" and user["cohort"] == parts[1], 404, "找不到可存取班群")
        if method == "PATCH" and parts[2] == "settings":
            require(all(type(body.get(k)) is int and 1 <= body[k] <= 365 for k in ("days", "maxAttempts")), 400, "保存日數及筆數須為1至365")
            config = {k: body[k] for k in ("days", "maxAttempts")}
            db.execute("REPLACE INTO settings VALUES(?,?)", (user["cohort"], json.dumps(config)))
            return 200, config
        if method == "GET" and parts[2] == "export":
            rows = db.execute("SELECT data FROM attempts WHERE cohort=?", (user["cohort"],))
            return 200, dict(source=SCENARIO["source"], attempts=[view(json.loads(r["data"])) for r in rows])
    require(parts and parts[0] == "attempts", 404, "找不到功能")
    if len(parts) == 1:
        if method == "GET":
            column = "owner" if user["role"] == "trainee" else "cohort"
            rows = db.execute(f"SELECT data FROM attempts WHERE {column}=? ORDER BY rowid DESC",
                              (user["name"] if column == "owner" else user["cohort"],))
            return 200, [view(json.loads(r["data"])) for r in rows]
        require(method == "POST" and user["role"] == "trainee", 403, "只有師資生可建立演練")
        _, options = api(db, "GET", ["scenarios"], {}, user)
        scenario = next((s for s in options if s["id"] == body.get("scenario") and s["version"] == body.get("version")), None)
        require(scenario, 404, "找不到已發布情境版本")
        return 201, new_attempt(db, user, scenario)

    a = lookup(db, user, parts[1])
    action = parts[2] if len(parts) > 2 else ""
    owner = a["owner"] == user["name"]
    if method == "GET":
        if action in ("", "replay", "export"):
            return 200, view(a)
        if action == "commands" and len(parts) == 4:
            cmd = a["commands"].get(parts[3])
            require(cmd, 404, "找不到指令")
            return 200, {"status": cmd["status"], "turn": cmd.get("turn"), "attempt": view(a)}
        if action == "feedback":
            return 200, a["feedback"]
        if action == "compare":
            previous = None
            if a["retry_of"]:
                try:
                    previous = lookup(db, user, a["retry_of"])
                except ApiError:
                    pass
            return 200, dict(current=view(a), previous=view(previous) if previous else None,
                             differences=[k for k in ("id","version","rulesVersion","rubricVersion","generation","seed")
                                          if previous and previous["scenario"][k] != a["scenario"][k]])
    if method == "PUT" and action == "review":
        require(user["role"] == "instructor" and a["status"] == "COMPLETED", 403, "只可評閱已完成的班群紀錄")
        require(body.get("revision") == len(a["reviews"]), 409, "評閱版本已更新")
        require(isinstance(body.get("text"), str) and 0 < len(body["text"].strip()) <= 2000, 400, "評閱文字須為1至2000字")
        a["reviews"].append(dict(by=user["name"], at=time.time(), text=body["text"]))
        save(db, a)
        return 200, view(a)
    require(owner, 403, "只可操作本人的演練")
    if method == "DELETE" and not action:
        db.execute("DELETE FROM attempts WHERE id=?", (a["id"],))
        return 200, {"deleted": True}
    if method == "POST" and action == "retry":
        require(a["status"] == "COMPLETED", 409, "演練需先結束")
        return 201, new_attempt(db, user, a["scenario"], a["id"])
    if method == "PUT" and action == "survey":
        require(a["status"] == "COMPLETED", 409, "演練需先結束")
        values = body.get("answers", {})
        keys = ("operation", "reaction", "feedback", "next")
        skipped = body.get("skipped") is True
        require(skipped or (isinstance(values,dict) and values.keys() == set(keys)
                and all(isinstance(v,str) and len(v) <= 500 for v in values.values())), 400, "請按問卷欄位填寫")
        a["survey"] = dict(status="略過" if skipped else "已填答", answers={} if skipped else values)
        save(db, a)
        return 200, view(a)
    require(method == "POST", 405, "方法不適用")
    command_id = body.get("commandId")
    require(isinstance(command_id, str) and 0 < len(command_id) <= 80, 400, "缺少指令識別碼")
    signature = hashlib.sha256(json.dumps([action, body], sort_keys=True).encode()).hexdigest()
    if command_id in a["commands"]:
        previous = a["commands"][command_id]
        require(previous["signature"] == signature, 409, "同一指令識別碼的內容不同")
        return 200, view(a)
    require(body.get("version") == a["version"], 409, "畫面版本已更新，請重新載入")
    record = dict(signature=signature, status="COMMITTED")
    if action != "commands":
        a.setdefault("operations", []).append(dict(action=action, at=time.time(), commandId=command_id))
    transitions = {"start": ("READY", "RUNNING"), "pause": ("RUNNING", "PAUSED"),
                   "resume": ("PAUSED", "RUNNING"), "recover": ("RUNNING", "PAUSED")}
    if action in transitions:
        old, new = transitions[action]
        require(a["status"] == old, 409, "目前狀態無法執行此操作")
        a["status"] = new
    elif action == "end":
        require(a["status"] in ("RUNNING", "PAUSED"), 409, "目前無法結束")
        a["status"], a["completedReason"] = "COMPLETED", "USER_ENDED"
    elif action == "commands":
        require(a["status"] == "RUNNING", 409, "演練目前未進行")
        audience, target = body.get("audience"), body.get("target")
        original = body.get("text")
        if body.get("kind") == "OBSERVE":
            audience, target, original = "PUBLIC", None, ""
        else:
            require(body.get("kind") == "SPEAK" and isinstance(original, str)
                    and original.strip() and len(original) <= 1000, 400, "請輸入1至1000字的教師發言")
            require(audience == "PUBLIC" and target is None or audience in ("TARGET_PUBLIC", "TARGET_PRIVATE")
                    and isinstance(target, str) and target in a["scenario"]["roles"], 400, "請選擇有效受眾")
        turn, a["events"] = advance(a, dict(text=original, audience=audience, target=target))
        turn.update(committedAt=time.time(), commandId=command_id)
        a["turns"].append(turn)
        record["turn"] = turn["number"]
        if turn["number"] == 24:
            a["status"], a["completedReason"] = "COMPLETED", "TURN_LIMIT"
    else:
        raise ApiError(404, "找不到功能")
    a["commands"][command_id] = record
    a["version"] += 1
    save(db, a)
    return 200, view(a)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def respond(self, status, payload, mime="application/json; charset=utf-8", cookie=None, filename=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self):
        path = urlsplit(self.path).path
        if path in ("/healthz", "/api/healthz") and self.command == "GET":
            return self.respond(200, dict(ok=True, **ai.mode_info(), mail=mailer.status()))
        if path == "/api/mode" and self.command == "GET":
            return self.respond(200, ai.mode_info())
        assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if path in assets and self.command == "GET":
            file, mime = assets[path]
            return self.respond(200, (ROOT / "web" / file).read_bytes(), mime + "; charset=utf-8")
        cookie, result, deferred = None, None, None
        try:
            require(path.startswith("/api/"), 404, "找不到頁面")
            if self.command != "GET":
                origin = self.headers.get("Origin")
                allowed = {value for value in (self.headers.get("Host"), PUBLIC_HOST) if value}
                require(not origin or urlsplit(origin).netloc in allowed, 403, "不允許跨站寫入")
            length = int(self.headers.get("Content-Length", "0"))
            require(0 <= length <= 65536, 413, "請求太大")
            if length:
                require(self.headers.get_content_type() == "application/json", 415, "請使用JSON")
            body = json.loads(self.rfile.read(length)) if length else {}
            require(isinstance(body, dict), 400, "請提供JSON物件")
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            token = cookies["poc"].value if "poc" in cookies else ""
            digest = hashlib.sha256(token.encode()).hexdigest()
            with transaction() as db:
                # Commit expiry cleanup independently of the requested operation.
                db.execute("PRAGMA secure_delete=ON")
                db.execute("DELETE FROM attempts WHERE expires<=?", (time.time(),))
                db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
            with transaction() as db:
                db.execute("PRAGMA secure_delete=ON")
                if path == "/api/login" and self.command == "POST":
                    ip = self.client_address[0]
                    now = time.time()
                    state = LOGIN_FAILURES.get(ip)
                    if state and now - state["since"] > LOGIN_WINDOW:
                        LOGIN_FAILURES.pop(ip, None)
                        state = None
                    require(not state or state["count"] < LOGIN_MAX, 429, "登入失敗次數過多，請稍後再試")
                    name, password = body.get("name"), body.get("password")
                    require(isinstance(name, str) and isinstance(password, str) and len(password) <= 256,
                            401, "登入資料有誤")
                    row = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
                    hashed = password_hash(password, row["salt"] if row else "00" * 16)
                    if not (row and hmac.compare_digest(row["hash"], hashed)):
                        state = LOGIN_FAILURES.setdefault(ip, {"count": 0, "since": now})
                        state["count"] += 1
                        raise ApiError(401, "登入資料有誤")
                    LOGIN_FAILURES.pop(ip, None)
                    fresh = secrets.token_urlsafe(32)
                    db.execute("INSERT INTO sessions VALUES(?,?,?)",
                               (hashlib.sha256(fresh.encode()).hexdigest(), name, time.time() + DAY))
                    cookie = session_cookie(fresh, 86400)
                    result = 200, {"name": name, "role": row["role"], "cohort": row["cohort"]}
                elif path == "/api/logout" and self.command == "POST":
                    db.execute("DELETE FROM sessions WHERE token=?", (digest,))
                    cookie = session_cookie("", 0)
                    result = 200, {"ok": True}
                else:
                    row = db.execute("""SELECT u.name,u.role,u.cohort FROM sessions s JOIN users u
                                     ON s.name=u.name WHERE s.token=? AND s.expires>?""", (digest, time.time())).fetchone()
                    require(row, 401, "請重新登入")
                    user = dict(row)
                    parts = path.split("/")[2:]
                    if (self.command == "POST" and len(parts) == 3 and parts[0] == "attempts"
                            and parts[2] in ("commands", "feedback")):
                        deferred = (user, parts[1], parts[2], body)
                    else:
                        result = api(db, self.command, parts, body, user)
            if deferred is not None:
                result = submit_attempt_action(*deferred)
        except (ValueError, UnicodeError):
            result = 400, {"code": "BAD_REQUEST", "message": "無法讀取請求"}
        except ApiError as error:
            result = error.status, {"code": HTTPStatus(error.status).name, "message": error.message}
        except sqlite3.Error:
            result = 503, {"code": "NOT_SAVED", "message": "資料未保存，請重試原指令"}
        try:
            self.respond(*result, cookie=cookie, filename="classroom-record.json"
                         if result[0] == 200 and path.endswith("/export") else None)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = dispatch


if __name__ == "__main__":
    os.umask(0o077)
    print("啟動：初始化", file=sys.stderr, flush=True)
    setup()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "add-user" and len(sys.argv) == 5:
        _, _, name, role, cohort = sys.argv
        if role not in ("trainee", "instructor") or not name.strip() or not cohort.strip():
            sys.exit("用法：add-user 帳號 trainee|instructor 班群")
        password, salt = secrets.token_urlsafe(12), secrets.token_hex(16)
        with transaction() as db:
            if db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
                sys.exit("帳號已存在")
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                       (name, role, cohort, salt, password_hash(password, salt)))
        print(f"邀請帳號  {name}  {role}  {cohort}  {password}")
        sys.exit(0)
    if command == "reset-password" and len(sys.argv) == 3:
        name = sys.argv[2]
        password, salt = secrets.token_urlsafe(12), secrets.token_hex(16)
        with transaction() as db:
            changed = db.execute("UPDATE users SET salt=?,hash=? WHERE name=?",
                                 (salt, password_hash(password, salt), name)).rowcount
            if not changed:
                sys.exit("找不到本機示範帳號")
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
        print(f"邀請帳號新密碼  {name}  {password}")
        sys.exit(0)
    if command == "list-users" and len(sys.argv) == 2:
        with transaction() as db:
            for row in db.execute("SELECT name,role,cohort FROM users ORDER BY name"):
                print(f"{row['name']}\t{row['role']}\t{row['cohort']}")
        sys.exit(0)
    if bool(CERT) != bool(KEY):
        sys.exit("POC_CERT 與 POC_KEY 必須同時設定")
    context = None
    if CERT:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(CERT, KEY)

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            sock, address = super().get_request()
            if context:
                try:
                    sock = context.wrap_socket(sock, server_side=True)
                except (ssl.SSLError, OSError):
                    sock.close()
                    raise
            return sock, address

    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else int(os.environ.get("PORT") or (10000 if RENDER else 8000))
    httpd = Server((HOST, port), Handler)
    print(f"監聽：{HOST}:{port}", flush=True)
    if RENDER and os.environ.get("POC_HOST") not in (None, "", "0.0.0.0"):
        print(f"警告：Render需要監聽0.0.0.0，已忽略POC_HOST={os.environ['POC_HOST']}", flush=True)
    scheme = "https" if context or PUBLIC_SCHEME == "https" else "http"
    public = PUBLIC_HOST or HOST
    suffix = "" if (scheme == "https" and not context and ":" not in public) else f":{port}"
    print(f"{scheme}://{public}{suffix}", flush=True)
    print(f"資料庫：{DB}", flush=True)
    mode = ai.mode_info()
    print(f"AI模式：{mode['mode']}" + (f"（{mode.get('provider')}/{mode.get('model')}）"
                                     if mode['mode'] == "AI" else "（未設定AIKEY）"), flush=True)
    mail = mailer.status()
    if mail["enabled"]:
        print(f"郵件：啟用（每回合寄送至{mailer.config()['to']}）", flush=True)
    else:
        print(f"郵件：未啟用（{mail['problem'] or 'POC_MAIL=off'}）", flush=True)
    if HOST == "0.0.0.0":
        print("警告：監聽所有介面。對外服務請使用HTTPS與邀請帳號。", flush=True)
    httpd.serve_forever()
