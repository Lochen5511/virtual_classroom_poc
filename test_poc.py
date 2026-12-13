"""Local HTTP smoke tests for demo functionality."""
import http.cookiejar
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from engine import SCENARIO, visible


class DemoHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.temp.name) / "test.sqlite3"
        runner = ("from server import setup, Handler, ThreadingHTTPServer; setup(); "
                  "s=ThreadingHTTPServer(('127.0.0.1',0),Handler); "
                  "print(s.server_port,flush=True); s.serve_forever()")
        cls.server = subprocess.Popen([sys.executable, "-c", runner], stdout=subprocess.PIPE,
                                      text=True, encoding="utf-8",
                                      env=dict(os.environ, POC_DB=str(cls.db), PYTHONIOENCODING="utf-8",
                                               POC_AI="off", POC_MAIL="off",
                                               POC_ENV_FILE=str(Path(cls.temp.name) / "no.env"),
                                               POC_ACCOUNTS=str(Path(cls.temp.name) / "no-accounts.txt")))
        def cleanup_temp():
            for _ in range(10):
                try:
                    cls.temp.cleanup()
                    return
                except PermissionError:
                    time.sleep(0.1)

        cls.addClassCleanup(cleanup_temp)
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
            response = client.open(request, timeout=5)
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

    def test_permissions_and_workflow(self):
        self.send(build_opener(), "attempts", expected=401)
        trainee = self.login("trainee")
        other = self.login("trainee2")
        mentor = self.login("instructor")
        outside = self.login("outside")
        a = self.make(trainee)
        path = "attempts/" + a["id"]
        for client in (other, outside):
            for suffix in ("", "/feedback", "/export"):
                self.send(client, path + suffix, expected=404)
        self.send(mentor, path)
        a = self.action(trainee, a, "start")
        self.action(trainee, a, "commands", 400, kind="SPEAK", text=" ", audience="PUBLIC", target=None)
        speech = dict(kind="SPEAK", text="先寫下想法，只有你看得到。", audience="TARGET_PRIVATE", target="S05")
        payload = dict(commandId="private-1",version=a["version"], **speech)
        a = self.send(trainee, path + "/commands", "POST", payload)
        duplicate = self.send(trainee, path + "/commands", "POST", payload)
        self.assertEqual(a, duplicate)
        self.assertEqual(len(a["turns"]), 1)
        self.assertEqual(a["turns"][0]["seconds"], 30)
        self.assertEqual([], visible(a["turns"][0]["messages"], "S01"))
        self.assertEqual(2, len(visible(a["turns"][0]["messages"], "S05")))
        self.send(trainee, path + "/commands", "POST", dict(payload, text="changed"), 409)
        a = self.action(trainee, a, "pause")
        self.action(trainee, a, "commands", 409, kind="OBSERVE")
        a = self.action(trainee, a, "resume")
        a = self.action(trainee, a, "end")
        a = self.action(trainee, a, "feedback")
        self.assertEqual(len(a["feedback"]),4)
        self.assertEqual(a["feedback"][0]["evidence"],a["turns"][0]["messages"][0])
        saved = self.send(mentor, path + "/review", "PUT", {"text":"請核對引導是否適用。","revision":0})
        refreshed = self.action(trainee, saved, "feedback")
        self.assertEqual(saved["reviews"], refreshed["reviews"])
        self.assertEqual(a["turns"], self.send(trainee, path + "/replay")["turns"])
        self.send(trainee, path + "/survey", "PUT", {"skipped":True})
        retry = self.send(trainee, path + "/retry", "POST", {}, 201)
        self.assertEqual(retry["retry_of"], a["id"])
        self.assertEqual(retry["turns"], [])
        self.assertEqual(retry["scenario"], a["scenario"])
        self.send(trainee, path, "DELETE")
        self.assertIsNone(self.send(trainee, "attempts/" + retry["id"] + "/compare")["previous"])

    def test_clock_window_and_expiry(self):
        trainee = self.login("trainee")
        a = self.action(trainee, self.make(trainee), "start")
        a = self.action(trainee, a, "commands", kind="SPEAK", audience="PUBLIC",
                        target=None, text="請先寫下點子，每組兩項節水做法及理由。")
        self.assertEqual(a["events"][0]["status"], "已預防")
        for _ in range(23):
            a = self.action(trainee, a, "commands", kind="OBSERVE")
        self.assertEqual(a["turns"][-1]["seconds"], 720)
        self.assertEqual(a["status"], "COMPLETED")
        self.assertEqual(a["events"][4]["status"], "待反思")
        self.action(trainee, a, "commands", 409, kind="OBSERVE")
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE attempts SET expires=0 WHERE id=?", (a["id"],))
        self.send(trainee, "attempts/" + a["id"] + "/export", expected=404)
        with sqlite3.connect(self.db) as connection:
            self.assertFalse(connection.execute("SELECT 1 FROM attempts WHERE id=?", (a["id"],)).fetchone())

    def test_race_and_failed_write(self):
        one, two = self.login("trainee"), self.login("trainee")
        a = self.action(one, self.make(one), "start")
        path = "attempts/" + a["id"]
        body = dict(kind="OBSERVE", version=a["version"], commandId="write-check")
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TRIGGER fault BEFORE UPDATE ON attempts
                               BEGIN SELECT RAISE(ABORT,'test write failure'); END""")
        self.send(one, path + "/commands", "POST", body, 503)
        self.assertEqual(self.send(one, path)["turns"], [])
        with sqlite3.connect(self.db) as connection:
            connection.execute("DROP TRIGGER fault")
        with ThreadPoolExecutor(2) as pool:
            responses = [pool.submit(self.send, client, path + "/commands", "POST", body)
                         for client in (one, two)]
            results = [response.result() for response in responses]
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(results[0]["turns"]), 1)
        self.send(two, path + "/commands", "POST", dict(body,commandId="stale"), 409)

    def test_publication_and_snapshot(self):
        trainee = self.login("trainee")
        mentor = self.login("instructor")
        profile = self.send(mentor, "class-profiles", "POST", {}, 201)
        route = "class-profiles/" + profile["id"]
        self.send(mentor, route + "/publish", "POST", {"revision":0,"confirmed":True}, 400)
        self.send(trainee,"attempts","POST",{"scenario":profile["id"],"version":"1"},404)
        updated = self.send(mentor, route, "PATCH", dict(SCENARIO,revision=0))
        published = self.send(mentor, route + "/publish", "POST", {"revision":updated["revision"],"confirmed":True})
        a = self.send(trainee,"attempts","POST",{"scenario":profile["id"],"version":"1"},201)
        updated = self.send(mentor,route,"PATCH",dict(SCENARIO,revision=published["revision"],title="新版名稱"))
        self.send(mentor,route + "/publish","POST",{"revision":updated["revision"],"confirmed":True})
        self.assertEqual(self.send(trainee,"attempts/" + a["id"])["scenario"],a["scenario"])


if __name__ == "__main__":
    unittest.main()
