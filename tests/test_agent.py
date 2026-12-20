"""Checks Bitloom's own agent against a stand-in AI service on this computer, which plays back
prepared answers. No model is called."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest import mock

from bitloom import agent, optimize
from bitloom.engines import JobError


def use(name, **inputs):
    """A model's answer that asks for one tool."""
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(inputs)}}]}


class AgentTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)
        for name in ("copy/.git", "home", "project"):
            (self.top / name).mkdir(parents=True)
        (self.top / "copy/a.c").write_text("one two two\n")
        (self.top / "secret").write_text("plum")
        self.seen, self.answers = [], []
        test = self

        class Service(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.seen.append((self.path, self.headers.get("Authorization"), body))
                answer = test.answers.pop(0)
                status = answer if isinstance(answer, int) else 200
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"{}" if status != 200 else json.dumps(
                    answer if "output" in answer else {"choices": [{"message": answer}]}).encode())

            def log_message(self, *words):
                pass

        server = HTTPServer(("127.0.0.1", 0), Service)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1"

    def ask(self, *answers, **environment):
        """Have the agent work through these answers. Returns what it said and each tool's result."""
        self.answers[:] = [*answers, {"role": "assistant", "content": "All done."}]
        run = optimize.Run("x", [], self.top / "project", None)
        with mock.patch.dict(os.environ, environment), mock.patch.object(agent.time, "sleep"):
            said = optimize.ask_agent("api", "some-model", "Do it", self.top / "copy", run, self.top / "home", self.url)
        return said, [m["content"] for m in self.seen[-1][2]["messages"] if m["role"] == "tool"]

    def test_tools_change_the_copy(self):
        said, results = self.ask(use("replace", path="a.c", old="one", new="1"), use("write", path="new/b.c", text="é"),
                                 use("shell", command="cat a.c new/b.c; exit 3", seconds=9), BITLOOM_API_KEY="the-key")
        self.assertEqual(said, "All done.")
        self.assertEqual(results, ["Done\n", "Done\n", "1 two two\né\n[exit code 3]"])
        path, key, body = self.seen[0]
        self.assertEqual((path, key, body["model"]), ("/v1/chat/completions", "Bearer the-key", "some-model"))

    def test_nothing_outside_the_copy_is_reachable(self):
        secret = self.top / "secret"
        _, results = self.ask(use("shell", command=f"cat {secret}; env", seconds=9), use("write", path=str(secret), text="x"),
                              use("write", path=str(self.top / "project/x"), text="x"),
                              use("write", path=".git/config", text="x"), BITLOOM_API_KEY="the-key")
        self.assertNotIn("plum", results[0])
        self.assertNotIn("the-key", results[0])
        self.assertEqual(secret.read_text(), "plum")
        self.assertEqual(list((self.top / "project").iterdir()) + list((self.top / "copy/.git").iterdir()), [])

    def test_mistakes_are_explained_to_the_model(self):
        broken = use("shell")
        broken["tool_calls"][0]["function"]["arguments"] = '{"command": '
        _, results = self.ask(use("replace", path="a.c", old="two", new="2"), use("fly"), broken, use("shell"),
                              use("shell", command="echo begun; sleep 30", seconds=1))
        for result, part in zip(results, ("2 times", "no tool named", "not usable", "not usable", "begun\n\n[stopped")):
            self.assertIn(part, result)
        self.assertEqual((self.top / "copy/a.c").read_text(), "one two two\n")

    def test_busy_service_and_long_conversation(self):
        said, results = self.ask(503, 429, use("shell", command="seq 9000", seconds=9), 400)
        self.assertEqual(said, "All done.")
        self.assertIn("dropped to save space", results[0])
        with self.assertRaisesRegex(JobError, "HTTP 401"):
            self.ask(401)
        with self.assertRaisesRegex(JobError, "refused the request"):
            self.ask(400)

    def test_openai_format(self):
        thinking = {"type": "reasoning", "encrypted_content": "abc"}
        self.answers[:] = [
            {"output": [thinking, {"type": "function_call", "call_id": "7", "name": "shell",
                                   "arguments": '{"command": "echo hi", "seconds": 9}'}]},
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "All done."}]}]}]
        with mock.patch.object(agent, "OPENAI", self.url):
            self.assertEqual(agent.work(self.url, "k", "m", "s", "p", []), "All done.")
        path, _, body = self.seen[1]
        self.assertEqual(path, "/v1/responses")
        self.assertIn(thinking, body["input"])
        self.assertEqual(body["input"][-1], {"type": "function_call_output", "call_id": "7", "output": "hi\n"})

    def test_openai_key_goes_only_to_openai(self):
        self.ask(OPENAI_API_KEY="own", BITLOOM_API_KEY="")
        self.assertIsNone(self.seen[0][1])


if __name__ == "__main__":
    unittest.main()
