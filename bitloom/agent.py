"""A small AI agent that works with any service offering OpenAI's chat format: OpenAI itself,
OpenRouter, or a model on one's own computer through Ollama, LM Studio, vLLM or llama.cpp.
For OpenAI itself the newer "Responses" format is used, because its current models do not
think and use tools together in the chat format.

The model is sent the task and three tools. It answers with the tools it wants to use, this file
uses them and sends back the results, and so on until it answers in plain words. Every tool
runs inside the sandbox that sandbox.py describes, so file edits are confined like commands are.
"""

import json
import subprocess
import time
import urllib.error
import urllib.request

from .engines import JobError

OPENAI = "https://api.openai.com/v1"
HOURS = 1
LONGEST = 12000    # characters of one result that the model gets to see
MOST_STEPS = 300   # answers from the model in one task


def tool(name, about, **inputs):
    """Describe one tool in the form the API expects. All inputs are required."""
    kinds = {key: {"type": kind, "description": text} for key, (kind, text) in inputs.items()}
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": kinds, "required": list(kinds)}}}


TOOLS = [
    tool("shell", "Run a bash command in the project copy and get what it prints. Use it to read, search, build, "
         "test and time. Each call starts a new shell. Long output loses its middle.",
         command=("string", "the command"), seconds=("integer", "stop it after this long, 1800 at most")),
    tool("replace", "Replace text in a file. The old text must occur exactly once.", path=("string", "the file"),
         old=("string", "text now in the file, with its exact spaces"), new=("string", "text to put there")),
    tool("write", "Create a file, or replace all of it.", path=("string", "the file"), text=("string", "its content")),
]

# Runs inside the sandbox. Reads which change to make, as JSON, and makes it.
EDIT = """
import json, pathlib, sys
asked = json.load(sys.stdin)
file = pathlib.Path(asked["path"])
if "text" in asked:
    file.parent.mkdir(parents=True, exist_ok=True)
    content = asked["text"].encode()
else:
    content, old = file.read_bytes(), asked["old"].encode()
    if not old or content.count(old) != 1:
        sys.exit(f"Nothing changed: the old text occurs {content.count(old) if old else 0} times, not once")
    content = content.replace(old, asked["new"].encode())
file.write_bytes(content)
print("Done")
"""


def shorten(text, most=LONGEST):
    """Cut the middle out of a long text."""
    if len(text) <= most:
        return text
    return f"{text[:most // 2]}\n[... {len(text) - most} characters left out ...]\n{text[-most // 2:]}"


def use_tool(name, inputs, sandbox):
    """Do what the model asked for and return the text to send back. Mistakes are explained to
    the model instead of stopping the work. `sandbox` is the start of a command that runs the
    rest of it inside the sandbox."""
    try:
        asked = json.loads(inputs or "{}")
        if name == "shell":
            command, given, limit = ["bash", "-c", asked["command"]], "", min(int(asked.get("seconds") or 600), 1800)
        elif name in ("replace", "write"):
            for key in ("path", "text") if name == "write" else ("path", "old", "new"):
                asked[key] = str(asked[key])
            command, given, limit = ["python3", "-I", "-c", EDIT], json.dumps(asked), 60
        else:
            return f"There is no tool named {name}"
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return f"The inputs were not usable: {type(exc).__name__} {exc}"
    try:
        done = subprocess.run([*sandbox, *command], input=given.encode(), timeout=limit,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired as exc:
        return f"{shorten((exc.stdout or b'').decode(errors='replace'))}\n[stopped after {limit} seconds]"
    except (OSError, ValueError) as exc:  # such as a command that is too long
        return f"It could not be started: {exc}"
    ending = f"\n[exit code {done.returncode}]" if done.returncode else ""
    return (shorten(done.stdout.decode(errors="replace")) + ending) or "[no output]"


def send(url, key, request, until):
    """Send one request and return the answer. Tries again when the service is busy.
    Raises OverflowError when the service says the request itself is bad, which it
    also does when the conversation has become too long for the model."""
    headers = {"Content-Type": "application/json", "User-Agent": "bitloom"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    for wait in (5, 15, 30, 60, None):
        try:
            asked = urllib.request.Request(url, json.dumps(request).encode(), headers)
            with urllib.request.urlopen(asked, timeout=max(1, until - time.monotonic())) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as exc:
            with exc:
                problem = f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:800]}"
            if exc.code in (400, 413, 422):
                raise OverflowError(problem) from None
            if exc.code not in (408, 409, 429) and exc.code < 500:
                break
        except (OSError, ValueError) as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if wait is None or time.monotonic() + wait > until:
            break
        time.sleep(wait)
    raise JobError(f"the AI service at {url} did not answer properly. {problem}")


class Chat:
    """The conversation in the common chat format.

    `results` lists every tool result sent so far, and RESULT names the field that holds its text."""
    PATH, RESULT = "/chat/completions", "content"

    def __init__(self, system, prompt):
        self.items = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        self.results = []

    def request(self, model):
        return {"model": model, "messages": self.items, "tools": TOOLS}

    def take(self, answer):
        """Add the model's answer. Returns (the tools it wants as (id, name, inputs), what it said)."""
        message = answer["choices"][0]["message"]
        # Sent back as it came, since some services add fields that they want to see again.
        self.items.append({"role": "assistant", **{k: v for k, v in message.items() if v is not None}})
        calls = [(c.get("id", ""), c["function"]["name"], c["function"].get("arguments"))
                 for c in message.get("tool_calls") or []]
        return calls, message.get("content") or ""

    def add_result(self, call, text):
        self.items.append({"role": "tool", "tool_call_id": call, "content": text})
        self.results.append(self.items[-1])


class Responses(Chat):
    """The same conversation in OpenAI's Responses format."""
    PATH, RESULT = "/responses", "output"

    def request(self, model):
        # Nothing is kept at OpenAI for later. So the model's thinking comes back in locked form,
        # and is sent along again with the next request.
        return {"model": model, "input": self.items, "tools": [{"type": "function", **t["function"]} for t in TOOLS],
                "store": False, "include": ["reasoning.encrypted_content"]}

    def take(self, answer):
        self.items += answer["output"]
        calls = [(i["call_id"], i["name"], i["arguments"]) for i in answer["output"] if i["type"] == "function_call"]
        return calls, "".join(part.get("text", "") for i in answer["output"] if i["type"] == "message"
                              for part in i["content"])

    def add_result(self, call, text):
        self.items.append({"type": "function_call_output", "call_id": call, "output": text})
        self.results.append(self.items[-1])


def forget(talk):
    """Make room by dropping the older half of the tool results that are still in the
    conversation. Returns whether there was anything to drop."""
    dropped = "[dropped to save space. Run it again if needed]"
    full = [r for r in talk.results if len(r[talk.RESULT]) > len(dropped)]
    for result in full[:(len(full) + 1) // 2]:
        result[talk.RESULT] = dropped
    return bool(full)


def work(url, key, model, system, prompt, sandbox):
    """Let the model work until it answers without using a tool. Returns that answer."""
    until = time.monotonic() + HOURS * 3600
    talk = (Responses if url.rstrip("/") == OPENAI else Chat)(system, prompt)
    address = url.rstrip("/") + talk.PATH
    for _ in range(MOST_STEPS):
        if time.monotonic() > until:
            raise JobError(f"the model did not finish within {HOURS} hour")
        try:
            wanted, said = talk.take(send(address, key, talk.request(model), until))
        except OverflowError as exc:
            if not forget(talk):
                raise JobError(f"the AI service at {url} refused the request. {exc}") from None
            continue
        except (LookupError, TypeError, AttributeError):
            raise JobError(f"the AI service at {url} sent an answer in an unknown form") from None
        if not wanted:
            return said.strip()
        for call, name, inputs in wanted:
            talk.add_result(call, use_tool(name, inputs, sandbox))
    raise JobError(f"the model did not finish within {MOST_STEPS} steps")
