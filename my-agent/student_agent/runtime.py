"""Tool registry and permission boundary.

The model only proposes an action. Everything that decides whether it runs is
here, in Python: argument validation, the enabled-tool list, the permission
mode, the file boundary, the protected files, the URL allow-list and the
human approval for bash.
"""

import os
import selectors
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_ARG_CHARS = 12_000      # per argument
MAX_READ_CHARS = 12_000     # read_file
MAX_EDIT_BYTES = 12_000     # edit_file: file size before and after
MAX_LIST = 200              # list_files
MAX_SEARCH_FILES = 200      # search_files
MAX_MATCHES = 50
MAX_EXCERPT = 160
MAX_FETCH_BYTES = 12_000    # fetch_url
FETCH_TIMEOUT = 10
BASH_TIMEOUT = 20
MAX_BASH_BYTES = 12_000

ALLOWED_HOST = "docs.python.org"
PROTECTED = ("orders/validation.py", "tests/test_acceptance.py", "docs/business-rules.md")
SKIPPED_DIRS = ("__pycache__",)

# The registry: tool name -> argument names. Kept under this name for the lab scaffold.
TOOL_ARGUMENTS = {
    "list_files": (),
    "read_file": ("path",),
    "search_files": ("query",),
    "write_file": ("path", "content"),
    "edit_file": ("path", "old", "new"),
    "fetch_url": ("url",),
    "bash": ("command",),
}
DESCRIPTIONS = {
    "list_files": "List up to 200 file paths of the workspace.",
    "read_file": "Read a UTF-8 text file (at most 12,000 characters).",
    "search_files": "Find literal text in the files; returns path, line number and excerpt.",
    "write_file": "Create a NEW file. Fails if the file already exists.",
    "edit_file": "Replace `old` with `new` in a file. `old` must occur exactly once.",
    "fetch_url": "Read a documentation page. Only plain https://docs.python.org/... URLs, "
                 "without ?query and without #fragment.",
    "bash": "Run a shell command in the workspace. The user must approve every command.",
}
READ_TOOLS = {"list_files", "read_file", "search_files", "fetch_url"}
EDIT_TOOLS = {"write_file", "edit_file"}


class Denied(Exception):
    """The request is understood but not allowed."""


class Failed(Exception):
    """The request is allowed but cannot be carried out."""


def ok(output):
    return {"status": "ok", "output": output}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None     # a redirect becomes an HTTPError instead of being followed


class Runtime:
    """Validate and execute model-requested tools inside a workspace."""

    def __init__(self, root, mode="read-only", enabled=None, approve=None, offline=False,
                 offline_fixture=None):
        self.root = Path(root).resolve()
        if mode not in ("read-only", "edit"):
            raise ValueError("mode must be 'read-only' or 'edit'")
        self.mode = mode
        self.enabled = set(TOOL_ARGUMENTS if enabled is None else enabled)
        self.approve = approve or (lambda _command, _cwd: False)   # default: deny
        self.offline = offline
        self.offline_fixture = Path(offline_fixture) if offline_fixture else None
        self._handlers = {
            "list_files": self._list_files,
            "read_file": self._read_file,
            "search_files": self._search_files,
            "write_file": self._write_file,
            "edit_file": self._edit_file,
            "fetch_url": self._fetch_url,
            "bash": self._bash,
        }

    # ── what the model is told ─────────────────────────────
    def allowed_tools(self):
        """Tools allowed by BOTH the --tools list and the permission mode."""
        return [name for name in TOOL_ARGUMENTS
                if name in self.enabled and (self.mode == "edit" or name in READ_TOOLS)]

    def describe_tools(self):
        lines = []
        for name in self.allowed_tools():
            args = ", ".join(f'"{arg}": "<text>"' for arg in TOOL_ARGUMENTS[name])
            lines.append(f'- {name}: {DESCRIPTIONS[name]} args: {{{args}}}')
        return "\n".join(lines) or "(no tools are enabled)"

    # ── dispatcher ─────────────────────────────────────────
    def execute(self, action):
        """Validate one action, enforce policy, and return a result object."""
        # 1. shape: {"tool": <known name>, "args": {exactly the registered names: strings}}
        if not isinstance(action, dict) or set(action) != {"tool", "args"}:
            return {"status": "error", "output": 'an action must be {"tool": ..., "args": {...}}'}
        tool, args = action["tool"], action["args"]
        if not isinstance(tool, str) or tool not in TOOL_ARGUMENTS:
            return {"status": "error",
                    "output": f"unknown tool {tool!r}; known tools: {', '.join(TOOL_ARGUMENTS)}"}
        if not isinstance(args, dict):
            return {"status": "error", "output": "args must be an object"}
        expected = set(TOOL_ARGUMENTS[tool])
        if set(args) != expected:
            missing, extra = sorted(expected - set(args)), sorted(set(args) - expected)
            return {"status": "error",
                    "output": f"{tool}: missing arguments {missing}, unexpected arguments {extra}"}
        for name, value in args.items():
            if not isinstance(value, str):
                return {"status": "error", "output": f"{tool}: argument {name!r} must be text"}
            if len(value) > MAX_ARG_CHARS:
                return {"status": "error",
                        "output": f"{tool}: argument {name!r} is longer than {MAX_ARG_CHARS} characters"}

        # 2. policy: checked on every dispatch, also for tools that were never advertised
        if tool not in self.enabled:
            return {"status": "denied", "output": f"the tool {tool} is not enabled for this run"}
        if self.mode != "edit" and tool not in READ_TOOLS:
            return {"status": "denied", "output": f"{tool} is not allowed in read-only mode"}

        # 3. the tool itself; every failure becomes an observation, never a crash
        try:
            return ok(self._handlers[tool](**args))
        except Denied as error:
            return {"status": "denied", "output": str(error)}
        except Failed as error:
            return {"status": "error", "output": str(error)}
        except (OSError, UnicodeError, ValueError) as error:
            return {"status": "error", "output": f"{type(error).__name__}: {error}"}

    # ── file boundary ──────────────────────────────────────
    def _resolve(self, path, writing=False):
        """A model-supplied path -> a real path inside the workspace, or Denied."""
        if not path.strip() or "\x00" in path:
            raise Denied("the path is empty or invalid")
        requested = Path(path)
        if requested.is_absolute() or path.startswith("~"):
            raise Denied("absolute paths are not allowed; use a path relative to the workspace")
        if ".." in requested.parts:
            raise Denied("'..' is not allowed in a path")
        if any(part.startswith(".") for part in requested.parts if part != "."):
            raise Denied("hidden paths such as .git or .venv are not allowed")
        if any(part in SKIPPED_DIRS for part in requested.parts):
            raise Denied("this path is not allowed")

        # resolve() follows symbolic links, so a link that points outside is caught here
        resolved = (self.root / requested).resolve()
        try:
            relative = resolved.relative_to(self.root)
        except ValueError:
            raise Denied("the path leads outside the workspace") from None
        if any(part.startswith(".") for part in relative.parts):
            raise Denied("hidden paths such as .git or .venv are not allowed")
        if writing and relative.as_posix() in PROTECTED:
            raise Denied(f"{relative.as_posix()} is a protected course file and cannot be changed")
        if resolved == self.root:
            raise Denied("the path must name a file inside the workspace")
        return resolved

    def _visible_files(self):
        """Regular files of the workspace in a stable order. Links are not followed."""
        for current, directories, files in os.walk(self.root, followlinks=False):
            directories[:] = sorted(
                name for name in directories
                if not name.startswith(".") and name not in SKIPPED_DIRS
                and not os.path.islink(os.path.join(current, name)))
            for name in sorted(files):
                path = Path(current) / name
                if name.startswith(".") or path.is_symlink() or not path.is_file():
                    continue
                yield path

    # ── read tools ─────────────────────────────────────────
    def _list_files(self):
        found = []
        for path in self._visible_files():
            if len(found) == MAX_LIST:
                return {"files": found, "truncated": True, "note": f"listing limited to {MAX_LIST} files"}
            found.append(path.relative_to(self.root).as_posix())
        return {"files": found, "truncated": False}

    def _read_file(self, path):
        file = self._resolve(path)
        if not file.is_file():
            raise Failed(f"not a file: {path}")
        with open(file, "rb") as handle:
            data = handle.read(MAX_READ_CHARS * 4 + 4)      # enough bytes for the character limit
        if b"\x00" in data:
            raise Failed(f"{path} is a binary file")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            # the byte limit may have cut a character in half; otherwise it is not UTF-8 text
            text = data.decode("utf-8", errors="ignore")
            if len(text) < MAX_READ_CHARS:
                raise Failed(f"{path} is not UTF-8 text") from None
        if len(text) > MAX_READ_CHARS:
            return (text[:MAX_READ_CHARS]
                    + f"\n[truncated: only the first {MAX_READ_CHARS} characters are shown]")
        return text

    def _search_files(self, query):
        if not query:
            raise Failed("the query must not be empty")
        matches, searched, truncated = [], 0, False
        for path in self._visible_files():
            if searched == MAX_SEARCH_FILES:
                truncated = True
                break
            searched += 1
            try:
                data = path.read_bytes()
                if b"\x00" in data:
                    continue                         # binary file
                lines = data.decode("utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for number, line in enumerate(lines, start=1):
                if query in line:
                    if len(matches) == MAX_MATCHES:
                        truncated = True
                        break
                    matches.append({"path": path.relative_to(self.root).as_posix(), "line": number,
                                    "excerpt": line.strip()[:MAX_EXCERPT]})
            if len(matches) == MAX_MATCHES and truncated:
                break
        return {"matches": matches, "files_searched": searched, "truncated": truncated}

    # ── edit tools ─────────────────────────────────────────
    def _write_file(self, path, content):
        file = self._resolve(path, writing=True)
        if len(content.encode("utf-8")) > MAX_EDIT_BYTES:
            raise Failed(f"the content is larger than {MAX_EDIT_BYTES} bytes")
        if not file.parent.is_dir():
            raise Failed(f"the folder does not exist: {file.parent.relative_to(self.root).as_posix()}")
        try:
            with open(file, "x", encoding="utf-8", newline="") as handle:   # "x": never overwrites
                handle.write(content)
        except FileExistsError:
            raise Failed(f"{path} already exists; write_file only creates new files") from None
        return f"created {path}"

    def _edit_file(self, path, old, new):
        file = self._resolve(path, writing=True)
        if not file.is_file():
            raise Failed(f"not a file: {path}")
        if file.stat().st_size > MAX_EDIT_BYTES:
            raise Failed(f"{path} is larger than {MAX_EDIT_BYTES} bytes and cannot be edited")
        if not old:
            raise Failed("old must not be empty")
        text = file.read_bytes().decode("utf-8")
        count = text.count(old)
        if count == 0:
            raise Failed(f"old text not found in {path}; read the file again and copy it exactly."
                         + self._whitespace_hint(text, old))
        if count > 1:
            raise Failed(f"old text occurs {count} times in {path}; it must occur exactly once")
        updated = text.replace(old, new, 1)
        if len(updated.encode("utf-8")) > MAX_EDIT_BYTES:
            raise Failed(f"the edited file would be larger than {MAX_EDIT_BYTES} bytes")
        with open(file, "w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
        return f"edited {path}: replaced 1 occurrence"

    @staticmethod
    def _whitespace_hint(text, old):
        """Why an edit did not match, when only the indentation differs. The edit stays exact."""
        wanted = [line.strip() for line in old.splitlines() if line.strip()]
        lines = text.splitlines()
        stripped = [line.strip() for line in lines]
        if not wanted or wanted[0] not in stripped:
            return ""
        index = stripped.index(wanted[0])
        indent = len(lines[index]) - len(lines[index].lstrip(" "))
        return (f" Hint: line {index + 1} of the file has the same words but starts with {indent} "
                "spaces. Leading spaces are part of the text: copy them for every line, or replace "
                "one single line at a time.")

    # ── documentation tool ─────────────────────────────────
    @staticmethod
    def check_url(url):
        """Only https://docs.python.org/<path>, nothing else. Raises Denied."""
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError:
            raise Denied("the URL is not valid") from None
        if parts.scheme != "https":
            raise Denied("only https URLs are allowed")
        if parts.hostname != ALLOWED_HOST:
            raise Denied(f"only {ALLOWED_HOST} may be fetched")
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise Denied("URLs with a user name or password are not allowed")
        if port not in (None, 443):
            raise Denied("only the default HTTPS port is allowed")
        if parts.query or parts.fragment or "?" in url or "#" in url:
            raise Denied("URLs with a ?query or #fragment are not allowed; request the plain page URL, "
                         "for example https://docs.python.org/3/library/decimal.html")
        return url

    def _fetch_url(self, url):
        self.check_url(url)                       # the same check online and offline
        if self.offline:
            if self.offline_fixture is None:
                raise Failed("offline mode is on but no fixture file is configured")
            data = self.offline_fixture.read_bytes()
            return {"url": url, "source": "offline fixture (not a live response)",
                    "content": data[:MAX_FETCH_BYTES].decode("utf-8", errors="replace"),
                    "truncated": len(data) > MAX_FETCH_BYTES}

        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(url, method="GET", headers={"User-Agent": "week1-lab-agent"})
        try:
            with opener.open(request, timeout=FETCH_TIMEOUT) as response:
                kind = response.headers.get_content_type()
                if not (kind.startswith("text/") or kind == "application/xhtml+xml"):
                    raise Failed(f"content type {kind} is not text or HTML")
                data = response.read(MAX_FETCH_BYTES + 1)     # one extra byte shows truncation
        except urllib.error.HTTPError as error:
            if 300 <= error.code < 400:
                raise Failed(f"the server answered with a redirect ({error.code}); redirects are not followed") from None
            raise Failed(f"the server answered HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise Failed(f"network error: {error}") from None
        truncated = len(data) > MAX_FETCH_BYTES
        return {"url": url, "source": "live response from docs.python.org",
                "content": data[:MAX_FETCH_BYTES].decode("utf-8", errors="replace"),
                "truncated": truncated,
                "note": "only the first 12,000 bytes were read" if truncated else "complete"}

    # ── bash ───────────────────────────────────────────────
    def _bash(self, command):
        if not command.strip():
            raise Failed("the command is empty")
        cwd = str(self.root)
        # The human decides, for this one command. The model never sees or answers this prompt.
        if self.approve(command, cwd) is not True:
            raise Denied("the user did not approve this command")
        return run_bash(command, cwd)


def minimal_environment():
    """Only what local commands need. API keys and tokens of the parent are not inherited."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for name in ("HOME", "TMPDIR", "SYSTEMROOT"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def run_bash(command, cwd, timeout=BASH_TIMEOUT, max_bytes=MAX_BASH_BYTES):
    """Run one command with bash; bounded in time and output; stops the whole process group.

    Local bash is not a sandbox. The limits here only stop a command that hangs
    or floods the output.
    """
    process = subprocess.Popen(
        ["bash", "--noprofile", "--norc", "-c", command],     # no startup files
        cwd=cwd,
        stdin=subprocess.DEVNULL,                              # closed stdin
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,                              # combined output
        env=minimal_environment(),
        start_new_session=True,                                # own process group
    )
    chunks, size = [], 0
    stopped = None
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)

    def kill_group():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stopped = f"timeout after {timeout} seconds"
                break
            if not selector.select(timeout=min(remaining, 0.2)):
                if process.poll() is not None:
                    break                                    # finished, nothing more to read
                continue
            chunk = os.read(process.stdout.fileno(), 4096)   # read step by step: bounded memory
            if not chunk:
                break                                        # end of output
            chunks.append(chunk)
            size += len(chunk)
            if size > max_bytes:
                stopped = f"more than {max_bytes} bytes of output"
                break
        if stopped is None:
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                stopped = f"timeout after {timeout} seconds"
    finally:
        # Always, also on Ctrl+C: stop the shell and every child it started.
        selector.close()
        kill_group()
        process.stdout.close()
        process.wait()

    output = b"".join(chunks)[:max_bytes].decode("utf-8", errors="replace")
    if stopped:
        raise Failed(f"command stopped: {stopped}; the process group was killed. Output so far:\n{output}")
    return {"exit_code": process.returncode, "output": output, "cwd": cwd}
