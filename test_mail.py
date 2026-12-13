"""郵件寄送測試：主旨與內容、成功寄送、重送不重寄、失敗不回滾。"""
import email
import http.cookiejar
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

import mailer

ATTEMPT = {
    "id": "a" * 24, "owner": "trainee", "cohort": "demo",
    "scenario": {"id": "SC-01", "version": "1"},
    "events": [{"id": "E1", "name": "任務理解", "status": "候選", "reason": "尚未到達適用條件"}],
}
TURN = {
    "number": 3, "seconds": 90, "phase": "任務說明", "interpretation": "示範線索",
    "ai": {"interpretation": "demo", "dialogue": "demo"},
    "messages": [
        {"speaker": "S01", "audience": "PUBLIC", "target": None,
         "source": "示範規則", "text": "老師，是要分組嗎？"},
        {"speaker": "S05", "audience": "TARGET_PRIVATE", "target": "S05",
         "source": "示範替補", "text": "先從第一步開始。"},
    ],
    "moves": {"clarify": "每組"},
    "changes": [{"id": "E1", "status": "已預防", "reason": "教師先說明任務"}],
}
SECRET = "unit-test-app-password"


def mail_env(**overrides):
    env = dict(POC_MAIL="on", POC_MAIL_PASS=SECRET, POC_MAIL_TO="records@example.test",
               POC_MAIL_FROM="sender@example.test", POC_MAIL_USER="sender@example.test",
               POC_MAIL_SMTP="smtp.example.test", POC_MAIL_PORT="465",
               POC_MAIL_SECURITY="ssl", POC_MAIL_TIMEOUT="5", POC_MAIL_AUTH="on")
    env.update(overrides)
    return env


class MailContent(unittest.TestCase):
    def test_message_contains_turn_and_never_password(self):
        with mock.patch.dict(os.environ, mail_env(), clear=False):
            message = mailer.build_message(ATTEMPT, TURN)
        subject = str(message["Subject"])
        self.assertIn("第3回合", subject)
        self.assertIn("trainee", subject)
        body = message.get_content()
        self.assertIn("老師，是要分組嗎？", body)
        self.assertIn("先從第一步開始。", body)
        self.assertIn("私下給S05", body)
        self.assertIn("已預防", body)
        self.assertNotIn(SECRET, subject + body)
        self.assertNotIn("AIKEY", body)

    def test_password_spaces_removed_only_for_gmail_app_password(self):
        with mock.patch.dict(os.environ, {"POC_MAIL_PASS": "abcd efgh ijkl mnop"}, clear=False):
            self.assertEqual("abcdefghijklmnop", mailer._password())
        with mock.patch.dict(os.environ, {"POC_MAIL_PASS": "keep spaces"}, clear=False):
            self.assertEqual("keep spaces", mailer._password())

    def test_missing_password_disables_without_leaking(self):
        env = mail_env(POC_MAIL_PASS="")
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertFalse(mailer.enabled())
            self.assertEqual({"enabled": False, "problem": "未設定POC_MAIL_PASS"}, mailer.status())
            self.assertEqual((False, "config"), mailer.send_turn_record(ATTEMPT, TURN))

    def test_off_switch_and_local_plaintext_guard(self):
        with mock.patch.dict(os.environ, mail_env(POC_MAIL="off"), clear=False):
            self.assertFalse(mailer.enabled())
            self.assertEqual((False, "disabled"), mailer.send_turn_record(ATTEMPT, TURN))
        with mock.patch.dict(os.environ, mail_env(POC_MAIL_SECURITY="none",
                                                  POC_MAIL_SMTP="smtp.example.test"), clear=False):
            self.assertEqual("POC_MAIL_SECURITY=none只允許本機測試", mailer.problem())


class SinkHandler(socketserver.StreamRequestHandler):
    """只實作測試所需的SMTP對話，保存DATA內容。"""

    def handle(self):
        self.wfile.write(b"220 sink\r\n")
        reading_data, buffer = False, b""
        while True:
            line = self.rfile.readline()
            if not line:
                return
            if reading_data:
                if line in (b".\r\n", b".\n"):
                    with self.server.lock:
                        self.server.messages.append(buffer)
                    self.wfile.write(b"250 ok\r\n")
                    reading_data = False
                else:
                    buffer += line[1:] if line.startswith(b"..") else line
                continue
            command = line.decode("ascii", "replace").strip().upper()
            if command.startswith("EHLO") or command.startswith("HELO"):
                self.wfile.write(b"250-sink\r\n250 8BITMIME\r\n")
            elif command == "DATA":
                reading_data, buffer = True, b""
                self.wfile.write(b"354 go\r\n")
            elif command == "QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 ok\r\n")


class Sink(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, SinkHandler)
        self.messages = []
        self.lock = threading.Lock()


class _AppCase(unittest.TestCase):
    mail_overrides = {}

    @classmethod
    def start_app(cls, extra_env):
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
        env = dict(os.environ, POC_DB=str(cls.db), PYTHONIOENCODING="utf-8", POC_AI="off",
                   POC_ENV_FILE=str(Path(cls.temp.name) / "no.env"),
                   POC_ACCOUNTS=str(Path(cls.temp.name) / "no-accounts.txt"), **extra_env)
        # 不允許父行程或本機.env的郵件設定滲入測試。
        for name in ("POC_MAIL", "POC_MAIL_PASS", "POC_MAIL_TO", "POC_MAIL_FROM",
                     "POC_MAIL_USER", "POC_MAIL_SMTP", "POC_MAIL_PORT", "POC_MAIL_SECURITY",
                     "POC_MAIL_TIMEOUT", "POC_MAIL_AUTH", "AIKEY"):
            env.pop(name, None)
        env.update(extra_env)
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
            response = client.open(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.code, expected, response.reason)
            return json.load(response)

    def login(self, name):
        client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.send(client, "login", "POST", dict(name=name, password=self.passwords[name]))
        return client

    def make(self, client):
        return self.send(client, "attempts", "POST", {"scenario": "SC-01", "version": "1"}, 201)

    def action(self, client, a, action, expected=200, **body):
        command = dict(commandId=uuid.uuid4().hex, version=a["version"], **body)
        return self.send(client, f"attempts/{a['id']}/{action}", "POST", command, expected)


class MailHTTP(_AppCase):
    @classmethod
    def setUpClass(cls):
        cls.sink = Sink(("127.0.0.1", 0))
        cls.sink_thread = threading.Thread(target=cls.sink.serve_forever, daemon=True)
        cls.sink_thread.start()
        cls.addClassCleanup(cls.sink.server_close)
        cls.addClassCleanup(cls.sink.shutdown)
        cls.start_app(mail_env(POC_MAIL_SMTP="127.0.0.1",
                               POC_MAIL_PORT=str(cls.sink.server_address[1]),
                               POC_MAIL_SECURITY="none", POC_MAIL_AUTH="off",
                               POC_MAIL_TO="mcuser5511@gmail.com"))

    def messages(self):
        with self.sink.lock:
            return list(self.sink.messages)

    def test_each_turn_is_mailed_once_and_feedback_is_not(self):
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        payload = dict(commandId="mail-1", version=a["version"], kind="SPEAK",
                       audience="PUBLIC", target=None,
                       text="請每組先寫下兩項做法與理由。")
        a = self.send(trainee, f"attempts/{a['id']}/commands", "POST", payload)
        self.assertEqual({"sent": True, "status": "sent"}, a["mail"])
        self.assertEqual(1, len(self.messages()))
        raw = self.messages()[0]
        self.assertNotIn(SECRET.encode(), raw)
        parsed = email.message_from_bytes(raw, policy=email.policy.default)
        body = parsed.get_content()
        self.assertIn("請每組先寫下兩項做法與理由。", body)
        self.assertIn("回合：1／24", body)
        self.assertIn("第1回合", str(parsed["Subject"]))
        self.assertTrue(any(m["speaker"].startswith("S") for m in a["turns"][0]["messages"]))

        duplicate = self.send(trainee, f"attempts/{a['id']}/commands", "POST", payload)
        self.assertEqual(a, duplicate)
        self.assertEqual(1, len(self.messages()), "同一command_id不應重複寄信")

        a = self.action(trainee, a, "end")
        a = self.action(trainee, a, "feedback")
        self.assertEqual(1, len(self.messages()), "feedback不寄信")
        self.assertTrue(a["feedback"])

        status, text = self._raw("/healthz")
        self.assertEqual(200, status)
        self.assertTrue(json.loads(text)["mail"]["enabled"])

    def _raw(self, path):
        with build_opener().open(self.endpoint + path, timeout=10) as response:
            return response.status, response.read().decode()


class MailFailureHTTP(_AppCase):
    @classmethod
    def setUpClass(cls):
        probe = Sink(("127.0.0.1", 0))
        closed_port = probe.server_address[1]
        probe.server_close()
        cls.start_app(mail_env(POC_MAIL_SMTP="127.0.0.1", POC_MAIL_PORT=str(closed_port),
                               POC_MAIL_SECURITY="none", POC_MAIL_AUTH="off",
                               POC_MAIL_TIMEOUT="2"))

    def test_failed_mail_keeps_committed_turn(self):
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="SPEAK", audience="PUBLIC", target=None,
                        text="請每組先寫下兩項做法與理由。")
        self.assertFalse(a["mail"]["sent"])
        self.assertNotEqual("sent", a["mail"]["status"])
        self.assertEqual(1, len(a["turns"]))
        saved = self.send(trainee, "attempts/" + a["id"])
        self.assertEqual(1, len(saved["turns"]))
        self.assertEqual(a["turns"], saved["turns"])


class MailDisabledHTTP(_AppCase):
    @classmethod
    def setUpClass(cls):
        cls.start_app({"POC_MAIL": "off"})

    def test_disabled_mail_does_not_attempt_or_annotate(self):
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="OBSERVE")
        self.assertNotIn("mail", a)
        status, text = self._raw("/healthz")
        self.assertEqual(200, status)
        self.assertFalse(json.loads(text)["mail"]["enabled"])

    def _raw(self, path):
        with build_opener().open(self.endpoint + path, timeout=10) as response:
            return response.status, response.read().decode()


if __name__ == "__main__":
    unittest.main()
