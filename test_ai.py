"""AI adapter tests: real HTTP flow against a local fake model server."""
import http.cookiejar
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

KEY = "test-secret-key-do-not-leak"
SLOW_ARMED = threading.Event()
SLOW_STARTED = threading.Event()
SLOW_RELEASE = threading.Event()


class FakeAIHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        messages = payload.get("messages") or []
        system = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
        user = messages[-1].get("content", "") if messages else ""
        if "MOVE_INTERPRETATION" in system and "慢" in user and SLOW_ARMED.is_set():
            SLOW_ARMED.clear()
            SLOW_STARTED.set()
            SLOW_RELEASE.wait(10)
        broken = "壞掉" in user
        if "MOVE_INTERPRETATION" in system:
            content = ("不是JSON" if broken else json.dumps(
                {"uncertain": False, "moves": [{"tag": "CLARIFY_TASK", "quote": "每組"}]},
                ensure_ascii=False))
        elif "STUDENT_DIALOGUE" in system:
            content = ("不是JSON" if broken else json.dumps(
                {"text": "（AI）我先想一下，再照下一步做。"}, ensure_ascii=False))
        elif "FORMATION_FEEDBACK" in system:
            content = json.dumps({"domains": [
                {"code": code, "description": "AI觀察描述" if not broken else "壞掉",
                 "next": "AI下一步"} for code in ("R-A", "R-B", "R-C", "R-D")]}, ensure_ascii=False)
        else:
            content = "{}"
        body = json.dumps({"choices": [{"message": {"content": content}}],
                           "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _AppCase(unittest.TestCase):
    ai_env = {}

    @classmethod
    def start_app(cls, env_overrides):
        cls.temp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.temp.name) / "test.sqlite3"

        def cleanup_temp():
            for _ in range(10):
                try:
                    cls.temp.cleanup()
                    return
                except PermissionError:
                    time.sleep(0.1)

        cls.addClassCleanup(cleanup_temp)
        runner = ("from server import setup, Handler, ThreadingHTTPServer; setup(); "
                  "s=ThreadingHTTPServer(('127.0.0.1',0),Handler); "
                  "print(s.server_port,flush=True); s.serve_forever()")
        env = dict(os.environ, POC_DB=str(cls.db), PYTHONIOENCODING="utf-8",
                   POC_ENV_FILE=str(Path(cls.temp.name) / "no.env"),
                   POC_ACCOUNTS=str(Path(cls.temp.name) / "no-accounts.txt"),
                   **env_overrides)
        for name in ("AIKEY", "AI_PROVIDER", "AI_MODEL", "AI_BASE_URL", "POC_AI",
                     "POC_MAIL", "POC_MAIL_PASS", "POC_MAIL_TO", "POC_MAIL_FROM",
                     "POC_MAIL_USER", "POC_MAIL_SMTP", "POC_MAIL_PORT", "POC_MAIL_SECURITY",
                     "POC_MAIL_TIMEOUT", "POC_MAIL_AUTH"):
            env.pop(name, None)
        env["POC_MAIL"] = "off"
        env.update(env_overrides)
        cls.server = subprocess.Popen([sys.executable, "-c", runner], stdout=subprocess.PIPE,
                                      text=True, encoding="utf-8", env=env)
        cls.addClassCleanup(cls.server.stdout.close)
        cls.addClassCleanup(cls.server.wait)
        cls.addClassCleanup(cls.server.terminate)
        cls.passwords = {}
        for _ in range(4):
            _, name, password = cls.server.stdout.readline().split()
            cls.passwords[name] = password
        cls.endpoint = "http://127.0.0.1:" + cls.server.stdout.readline().strip()

    def send(self, client, path, method="GET", body=None, expected=200):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.endpoint + "/api/" + path, data=data, method=method,
                          headers={"Content-Type": "application/json"})
        try:
            response = client.open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            assert response.code == expected, (response.code, response.reason)
            return json.load(response)

    def raw_get(self, path):
        with build_opener().open(self.endpoint + path, timeout=10) as response:
            return response.status, response.read().decode()

    def login(self, name):
        client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.send(client, "login", "POST", dict(name=name, password=self.passwords[name]))
        return client

    def make(self, client):
        return self.send(client, "attempts", "POST", {"scenario": "SC-01", "version": "1"}, 201)

    def action(self, client, a, action, expected=200, **body):
        command = dict(commandId=uuid.uuid4().hex, version=a["version"], **body)
        return self.send(client, f"attempts/{a['id']}/{action}", "POST", command, expected)


class AIModeHTTP(_AppCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeAIHandler)
        cls.fake_thread = threading.Thread(target=cls.fake.serve_forever, daemon=True)
        cls.fake_thread.start()
        cls.addClassCleanup(cls.fake.server_close)
        cls.addClassCleanup(cls.fake.shutdown)
        port = cls.fake.server_address[1]
        cls.start_app({"AIKEY": KEY, "AI_PROVIDER": "openai", "AI_MODEL": "fake-model",
                       "AI_BASE_URL": f"http://127.0.0.1:{port}/v1",
                       "AI_TIMEOUT": "5", "AI_ATTEMPTS": "1"})

    def test_ai_mode_and_sources(self):
        status, text = self.raw_get("/api/mode")
        self.assertEqual(200, status)
        assert KEY not in text
        info = json.loads(text)
        self.assertEqual("AI", info["mode"])
        self.assertEqual("openai", info["provider"])
        self.assertEqual("fake-model", info["model"])

        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="SPEAK", audience="PUBLIC", target=None,
                        text="請每組先寫下兩項做法與理由。")
        self.assertEqual("AI語意解讀", a["turns"][0]["interpretation"])
        student = [m for m in a["turns"][0]["messages"] if m["speaker"].startswith("S")]
        self.assertTrue(student)
        self.assertTrue(any(m["source"] == "AI生成" and m["text"].startswith("（AI）") for m in student))
        self.assertEqual("AI", a["turns"][0]["ai"]["dialogue"])

        a = self.action(trainee, a, "end")
        a = self.action(trainee, a, "feedback")
        self.assertEqual(4, len(a["feedback"]))
        self.assertTrue(all(r["draftSource"].startswith("AI生成") for r in a["feedback"]))

        with trainee.open(self.endpoint + "/api/attempts/" + a["id"] + "/export") as response:
            export = response.read().decode()
        assert KEY not in export

        with sqlite3.connect(self.db) as connection:
            rows = connection.execute("SELECT role,status FROM model_calls").fetchall()
        self.assertIn(("interpret", "ok"), rows)
        self.assertIn(("feedback", "ok"), rows)

    def test_invalid_ai_output_falls_back(self):
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="SPEAK", audience="PUBLIC", target=None,
                        text="壞掉，請每組先寫下兩項做法與理由。")
        turn = a["turns"][0]
        self.assertTrue(turn["interpretation"].startswith("AI解讀失敗"))
        self.assertEqual("fallback", turn["ai"]["dialogue"])
        self.assertTrue(any(m["source"] == "示範替補" for m in turn["messages"] if m["speaker"].startswith("S")))
        self.assertTrue(all("aiError" in m for m in turn["messages"] if m["speaker"].startswith("S")))

    def test_model_usage_recorded_when_commit_loses_race(self):
        slow = self.login("trainee")
        other = self.login("trainee")
        a = self.action(slow, self.make(slow), "start")
        with sqlite3.connect(self.db) as connection:
            before = connection.execute(
                "SELECT COUNT(*) FROM model_calls WHERE role='interpret' AND status='ok'").fetchone()[0]
        SLOW_STARTED.clear()
        SLOW_RELEASE.clear()
        SLOW_ARMED.set()
        outcome = {}

        def submit_slow():
            try:
                self.send(slow, f"attempts/{a['id']}/commands", "POST",
                          dict(commandId=uuid.uuid4().hex, version=a["version"], kind="SPEAK",
                               audience="PUBLIC", target=None,
                               text="慢，請每組先寫下兩項做法與理由。"), expected=409)
                outcome["ok"] = True
            except BaseException as error:  # noqa: BLE001 - surface in main thread
                outcome["error"] = error

        worker = threading.Thread(target=submit_slow)
        worker.start()
        try:
            self.assertTrue(SLOW_STARTED.wait(5), "fake model was not called")
            self.action(other, a, "pause")
        finally:
            SLOW_ARMED.clear()
            SLOW_RELEASE.set()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("ok"))
        with sqlite3.connect(self.db) as connection:
            after = connection.execute(
                "SELECT COUNT(*) FROM model_calls WHERE role='interpret' AND status='ok'").fetchone()[0]
        self.assertGreater(after, before)


class DemoModeHTTP(_AppCase):
    @classmethod
    def setUpClass(cls):
        cls.start_app({"POC_AI": "off"})

    def test_demo_mode_without_key(self):
        status, text = self.raw_get("/api/mode")
        self.assertEqual(200, status)
        self.assertEqual("DEMO", json.loads(text)["mode"])
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="SPEAK", audience="PUBLIC", target=None,
                        text="請每組先寫下兩項做法與理由。")
        self.assertEqual("示範線索", a["turns"][0]["interpretation"])
        self.assertTrue(all(m["source"] != "AI生成" for m in a["turns"][0]["messages"]))
        a = self.action(trainee, a, "end")
        a = self.action(trainee, a, "feedback")
        self.assertTrue(all(r["draftSource"] == "示範規則" for r in a["feedback"]))


class RenderAccountGuard(unittest.TestCase):
    def render_env(self, temp, db):
        env = dict(os.environ)
        for name in ("POC_ACCOUNTS", "POC_DB", "RENDER", "AIKEY", "POC_AI",
                     "POC_MAIL", "POC_MAIL_PASS"):
            env.pop(name, None)
        env.update(POC_DB=str(db), POC_ACCOUNTS=str(Path(temp) / "missing-accounts.txt"),
                   POC_ENV_FILE=str(Path(temp) / "no.env"), PYTHONIOENCODING="utf-8",
                   RENDER_EXTERNAL_HOSTNAME="poc.onrender.com")
        return env

    def test_render_without_accounts_fails_without_printing_passwords(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "render.sqlite3"
            env = self.render_env(temp, db)
            result = subprocess.run([sys.executable, "-c", "from server import setup; setup()"],
                                    capture_output=True, text=True, encoding="utf-8",
                                    env=env, timeout=30)
            self.assertNotEqual(0, result.returncode)
            self.assertIn("accounts.local.txt", result.stderr)
            self.assertNotIn("本機示範登入", result.stdout)
            self.assertFalse(db.exists())

    def test_render_admin_commands_provision_without_accounts(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "render.sqlite3"
            env = self.render_env(temp, db)
            created = subprocess.run([sys.executable, "server.py", "add-user", "teacher", "instructor", "demo"],
                                     capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
            self.assertEqual(0, created.returncode, created.stderr)
            self.assertIn("teacher", created.stdout)
            listed = subprocess.run([sys.executable, "server.py", "list-users"],
                                    capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
            self.assertEqual(0, listed.returncode, listed.stderr)
            names = [line.split("\t")[0] for line in listed.stdout.splitlines() if line.strip()]
            self.assertEqual(["teacher"], names)

    def test_render_existing_db_user_allows_startup(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "render.sqlite3"
            env = self.render_env(temp, db)
            created = subprocess.run([sys.executable, "server.py", "add-user", "teacher", "instructor", "demo"],
                                     capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
            self.assertEqual(0, created.returncode, created.stderr)
            started = subprocess.run([sys.executable, "-c", "from server import setup; setup()"],
                                     capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
            self.assertEqual(0, started.returncode, started.stderr)
            self.assertNotIn("本機示範登入", started.stdout)

    def test_render_binds_public_interface(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            accounts = temp / "accounts.txt"
            accounts.write_text("teacher instructor demo pass1234\n", encoding="utf-8")
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            env = self.render_env(temp, temp / "render.sqlite3")
            env.update(POC_ACCOUNTS=str(accounts), POC_HOST="127.0.0.1", PORT=str(port))
            proc = subprocess.Popen([sys.executable, "server.py"], env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8")
            try:
                ok = False
                deadline = time.time() + 20
                while time.time() < deadline and proc.poll() is None:
                    try:
                        with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as resp:
                            ok = resp.status == 200
                            break
                    except Exception:
                        time.sleep(0.3)
            finally:
                proc.terminate()
                out, err = proc.communicate(timeout=10)
            self.assertTrue(ok, err)
            self.assertIn("監聽：0.0.0.0:", out)
            self.assertIn("忽略POC_HOST=127.0.0.1", out)


if __name__ == "__main__":
    unittest.main()
