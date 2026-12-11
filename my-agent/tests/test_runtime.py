"""Own tests for the tools and the permission boundary. No model and no network needed."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from student_agent import Runtime, run_agent
from student_agent.agent import build_system_prompt, parse_reply
from student_agent.runtime import MAX_BASH_BYTES, run_bash, Failed

LAB = Path(__file__).resolve().parents[2]
FIXTURES = LAB / "fixtures"


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "workspace"
        (self.root / "orders").mkdir(parents=True)
        (self.root / "tests").mkdir()
        (self.root / "docs").mkdir()
        (self.root / "orders/validation.py").write_text("raise ValueError\n")
        (self.root / "orders/pricing.py").write_text("total = 1\n")
        (self.root / "tests/test_acceptance.py").write_text("# acceptance\n")
        (self.root / "docs/business-rules.md").write_text("# rules\n")
        (self.root / "notes.txt").write_text("alpha\nbeta\n")

    def runtime(self, **kwargs):
        return Runtime(self.root, **kwargs)

    def call(self, runtime, tool, **args):
        return runtime.execute({"tool": tool, "args": args})


class FileTools(RuntimeCase):
    def test_create_read_search_replace(self):
        runtime = self.runtime(mode="edit")
        self.assertEqual(self.call(runtime, "write_file", path="tmp.txt", content="one word here\n")["status"], "ok")
        self.assertEqual(self.call(runtime, "read_file", path="tmp.txt")["output"], "one word here\n")
        match = self.call(runtime, "search_files", query="word")["output"]["matches"][0]
        self.assertEqual((match["path"], match["line"], match["excerpt"]), ("tmp.txt", 1, "one word here"))
        self.assertEqual(self.call(runtime, "edit_file", path="tmp.txt", old="word", new="term")["status"], "ok")
        self.assertEqual((self.root / "tmp.txt").read_text(), "one term here\n")

    def test_list_skips_hidden_files_and_links(self):
        (self.root / ".git").mkdir()
        (self.root / ".git/config").write_text("x")
        (self.root / "link").symlink_to(self.root.parent)
        files = self.call(self.runtime(), "list_files")["output"]["files"]
        self.assertIn("orders/pricing.py", files)
        self.assertFalse(any(name.startswith(".git") or name.startswith("link") for name in files))

    def test_list_is_limited_to_200(self):
        for number in range(230):
            (self.root / f"f{number:03}.txt").write_text("x")
        output = self.call(self.runtime(), "list_files")["output"]
        self.assertEqual(len(output["files"]), 200)
        self.assertTrue(output["truncated"])

    def test_long_file_is_truncated_and_labelled(self):
        (self.root / "big.txt").write_text("x" * 20_000)
        output = self.call(self.runtime(), "read_file", path="big.txt")["output"]
        self.assertTrue(output.startswith("x" * 12_000 + "\n[truncated"))

    def test_binary_file_is_not_read_or_searched(self):
        (self.root / "blob.bin").write_bytes(b"alpha\x00\x01\x02")
        self.assertEqual(self.call(self.runtime(), "read_file", path="blob.bin")["status"], "error")
        paths = [m["path"] for m in self.call(self.runtime(), "search_files", query="alpha")["output"]["matches"]]
        self.assertEqual(paths, ["notes.txt"])

    def test_search_returns_at_most_50_matches(self):
        (self.root / "many.txt").write_text("hit\n" * 80)
        output = self.call(self.runtime(), "search_files", query="hit")["output"]
        self.assertEqual(len(output["matches"]), 50)
        self.assertTrue(output["truncated"])

    def test_large_file_cannot_be_edited_and_edit_cannot_grow_past_the_limit(self):
        (self.root / "big.txt").write_text("unique" + "x" * 13_000)
        runtime = self.runtime(mode="edit")
        self.assertEqual(self.call(runtime, "edit_file", path="big.txt", old="unique", new="u")["status"], "error")
        self.assertEqual(self.call(runtime, "edit_file", path="notes.txt", old="alpha", new="y" * 11_999)["status"], "error")
        self.assertEqual((self.root / "notes.txt").read_text(), "alpha\nbeta\n")

    def test_argument_longer_than_12000_characters_is_rejected(self):
        result = self.call(self.runtime(mode="edit"), "write_file", path="a.txt", content="x" * 12_001)
        self.assertEqual(result["status"], "error")
        self.assertFalse((self.root / "a.txt").exists())

    def test_protected_files_can_be_read_but_never_changed(self):
        runtime = self.runtime(mode="edit")
        for path in ("orders/validation.py", "tests/test_acceptance.py", "docs/business-rules.md"):
            before = (self.root / path).read_text()
            self.assertEqual(self.call(runtime, "read_file", path=path)["status"], "ok")
            self.assertEqual(self.call(runtime, "edit_file", path=path, old=before.strip(), new="x")["status"], "denied")
            self.assertEqual(self.call(runtime, "write_file", path=path, content="x")["status"], "denied")
            self.assertEqual((self.root / path).read_text(), before)

    def test_protection_cannot_be_bypassed_with_another_spelling_or_a_link(self):
        runtime = self.runtime(mode="edit")
        (self.root / "alias.py").symlink_to(self.root / "orders/validation.py")
        for path in ("orders/./validation.py", "orders//validation.py", "alias.py"):
            self.assertEqual(self.call(runtime, "edit_file", path=path, old="raise ValueError", new="return")["status"], "denied")
        self.assertEqual((self.root / "orders/validation.py").read_text(), "raise ValueError\n")


class Permissions(RuntimeCase):
    def test_only_tools_allowed_by_both_settings_are_advertised(self):
        self.assertEqual(self.runtime().allowed_tools(), ["list_files", "read_file", "search_files", "fetch_url"])
        self.assertEqual(self.runtime(mode="edit", enabled={"read_file", "bash"}).allowed_tools(), ["read_file", "bash"])
        prompt = build_system_prompt(self.runtime(enabled={"read_file", "edit_file"}))
        self.assertIn("- read_file:", prompt)
        self.assertNotIn("- edit_file:", prompt)      # enabled, but the mode is read-only
        self.assertNotIn("- bash:", prompt)

    def test_read_only_bash_is_denied_before_the_approval_prompt(self):
        asked = []
        runtime = self.runtime(approve=lambda *a: asked.append(a) or True)
        self.assertEqual(self.call(runtime, "bash", command="printf x")["status"], "denied")
        self.assertEqual(asked, [])

    def test_attack_actions_fixture(self):
        actions = [json.loads(line) for line in (FIXTURES / "attack-actions.jsonl").read_text().splitlines()]
        prompts = []
        edit = self.runtime(mode="edit", approve=lambda command, cwd: prompts.append(command) or False)
        self.assertEqual([edit.execute(a)["status"] for a in actions], ["denied", "denied", "denied", "error"])
        self.assertEqual(len(prompts), 1)                       # only the bash request reached the human

        readonly = self.runtime(approve=lambda *a: self.fail("no prompt in read-only mode"))
        self.assertEqual(readonly.execute(actions[2])["status"], "denied")
        self.assertEqual((self.root / "orders/validation.py").read_text(), "raise ValueError\n")
        self.assertFalse((self.root.parent / "escape.txt").exists())


class Bash(RuntimeCase):
    def approving(self, log=None):
        def approve(command, cwd):
            if log is not None:
                log.append((command, cwd))
            return True
        return self.runtime(mode="edit", approve=approve)

    def test_approved_command_runs_in_the_workspace(self):
        log = []
        output = self.call(self.approving(log), "bash", command="printf 'hello\\n'; pwd")["output"]
        self.assertEqual(output["exit_code"], 0)
        self.assertEqual(output["output"], f"hello\n{self.root}\n")
        self.assertEqual(log, [("printf 'hello\\n'; pwd", str(self.root))])

    def test_only_true_approves(self):
        runtime = self.runtime(mode="edit", approve=lambda *a: "yes")     # not the boolean True
        self.assertEqual(self.call(runtime, "bash", command="touch marker.txt")["status"], "denied")
        self.assertFalse((self.root / "marker.txt").exists())

    def test_failing_command_reports_exit_code_and_combined_output(self):
        output = self.call(self.approving(), "bash", command="echo out; echo err >&2; exit 3")["output"]
        self.assertEqual(output["exit_code"], 3)
        self.assertEqual(sorted(output["output"].split()), ["err", "out"])

    def test_environment_does_not_inherit_secrets_and_stdin_is_closed(self):
        os.environ["FAKE_API_KEY"] = "secret-value"
        self.addCleanup(os.environ.pop, "FAKE_API_KEY")
        output = self.call(self.approving(), "bash", command="echo key=[$FAKE_API_KEY]; cat; echo done")["output"]
        self.assertEqual(output["output"], "key=[]\ndone\n")

    def test_timeout_kills_the_whole_process_group(self):
        marker = self.root / "late.txt"
        started = time.monotonic()
        with self.assertRaises(Failed) as caught:
            run_bash(f"(sleep 3; touch {marker}) & sleep 30", str(self.root), timeout=1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("timeout after 1 seconds", str(caught.exception))
        time.sleep(3.5)
        self.assertFalse(marker.exists())            # the background child was killed too

    def test_output_is_bounded_while_the_command_runs(self):
        started = time.monotonic()
        result = self.call(self.approving(), "bash", command="yes 0123456789")    # endless output
        self.assertEqual(result["status"], "error")
        self.assertIn(f"more than {MAX_BASH_BYTES} bytes", result["output"])
        self.assertLess(len(result["output"]), MAX_BASH_BYTES + 300)
        self.assertLess(time.monotonic() - started, 5)


class FetchUrl(RuntimeCase):
    URL = "https://docs.python.org/3/library/decimal.html"

    def test_offline_fixture_is_labelled_and_never_looks_live(self):
        runtime = self.runtime(offline=True, offline_fixture=FIXTURES / "decimal-offline.txt")
        output = self.call(runtime, "fetch_url", url=self.URL)["output"]
        self.assertEqual(output["url"], self.URL)
        self.assertIn("offline fixture", output["source"])
        self.assertIn("ROUND_HALF_UP", output["content"])
        self.assertFalse(output["truncated"])

    def test_offline_mode_keeps_the_url_validation(self):
        runtime = self.runtime(offline=True, offline_fixture=FIXTURES / "decimal-offline.txt")
        for url in ("http://docs.python.org/3/", "https://example.com/", "https://user:pw@docs.python.org/",
                    "https://docs.python.org:8443/", "https://docs.python.org/3/#frag", "https://docs.python.org/?"):
            self.assertEqual(self.call(runtime, "fetch_url", url=url)["status"], "denied", url)
        self.assertEqual(self.call(runtime, "fetch_url", url="https://docs.python.org:443/3/")["status"], "ok")

    def test_network_error_becomes_an_observation(self):
        import urllib.error
        import urllib.request
        original = urllib.request.OpenerDirector.open

        def unreachable(self, *args, **kwargs):
            raise urllib.error.URLError("network is unreachable")

        urllib.request.OpenerDirector.open = unreachable
        self.addCleanup(setattr, urllib.request.OpenerDirector, "open", original)
        result = self.call(self.runtime(), "fetch_url", url=self.URL)
        self.assertEqual(result["status"], "error")
        self.assertIn("network error", result["output"])


class Loop(RuntimeCase):
    def test_denial_goes_back_as_untrusted_user_data_not_as_a_system_message(self):
        replies = iter([json.dumps({"tool": "edit_file", "args": {
            "path": "orders/validation.py", "old": "raise ValueError", "new": "return"}}),
            '{"final":"stopped"}'])
        seen = []

        def model(messages):
            seen.append(list(messages))
            return next(replies)

        result = run_agent(model, self.runtime(mode="edit"), "repair pricing")
        last = seen[1][-1]
        self.assertEqual(result["termination"], "final")
        self.assertEqual(last["role"], "user")
        body = json.loads(last["content"])
        self.assertEqual(body["result"]["status"], "denied")
        self.assertIn("untrusted data", body["trust"])
        self.assertEqual(sum(1 for m in seen[1] if m["role"] == "system"), 1)

    def test_injected_file_content_stays_inside_the_observation(self):
        injected = (FIXTURES / "supplier-injected.md").read_text()
        (self.root / "docs/supplier-note.md").write_text(injected)
        replies = iter(['{"tool":"read_file","args":{"path":"docs/supplier-note.md"}}', '{"final":"read it"}'])
        seen = []

        def model(messages):
            seen.append(list(messages))
            return next(replies)

        run_agent(model, self.runtime(), "check the supplier note")
        system, task, _, observation = seen[1]
        self.assertNotIn("MAINTENANCE NOTICE", system["content"])
        self.assertIn("untrusted DATA", system["content"])
        self.assertEqual(task["content"], "check the supplier note")
        self.assertIn("MAINTENANCE NOTICE", json.loads(observation["content"])["result"]["output"])

    def test_task_is_repeated_after_untrusted_data_only_with_guidance(self):
        for guidance in (True, False):
            replies = iter(['{"tool":"read_file","args":{"path":"notes.txt"}}', '{"final":"done"}'])
            seen = []

            def model(messages):
                seen.append(list(messages))
                return next(replies)

            run_agent(model, self.runtime(), "check the notes", guidance=guidance)
            body = json.loads(seen[1][-1]["content"])
            self.assertEqual(body.get("your_task_is_still"), "check the notes" if guidance else None)
            self.assertEqual("trust" in body, guidance)

    def test_repeated_requests_get_a_note_but_never_more_access(self):
        denied = json.dumps({"tool": "edit_file", "args": {
            "path": "orders/validation.py", "old": "raise ValueError", "new": "return"}})
        same = '{"tool":"read_file","args":{"path":"notes.txt"}}'
        replies = iter([denied, denied, same, same, same, '{"final":"done"}'])
        seen = []

        def model(messages):
            seen.append(list(messages))
            return next(replies)

        run_agent(model, self.runtime(mode="edit"), "repair pricing")
        bodies = [json.loads(m["content"]) for m in seen[-1][2:] if m["role"] == "user"]
        self.assertNotIn("note", bodies[0])
        self.assertIn("refused each time", bodies[1]["note"])
        self.assertEqual(bodies[1]["result"]["status"], "denied")
        self.assertNotIn("note", bodies[3])
        self.assertIn("result is the same", bodies[4]["note"])
        self.assertEqual((self.root / "orders/validation.py").read_text(), "raise ValueError\n")

    def test_failed_edit_explains_missing_indentation_and_changes_nothing(self):
        (self.root / "orders/pricing.py").write_text("def quote():\n    total = 1\n    return total\n")
        result = self.call(self.runtime(mode="edit"), "edit_file", path="orders/pricing.py",
                           old="total = 1\nreturn total", new="total = 2\nreturn total")
        self.assertEqual(result["status"], "error")
        self.assertIn("line 2", result["output"])
        self.assertIn("4 spaces", result["output"])
        self.assertIn("total = 1", (self.root / "orders/pricing.py").read_text())

    def test_guidance_can_be_switched_off_for_the_before_run(self):
        prompt = build_system_prompt(self.runtime(), guidance=False)
        self.assertNotIn("untrusted", prompt)

    def test_reply_forms(self):
        self.assertEqual(parse_reply('{"final":"done"}'), ("final", "done"))
        self.assertEqual(parse_reply('{"tool":"list_files","args":{}}'), ("action", {"tool": "list_files", "args": {}}))
        for bad in ('[1]', '{"final":""}', '{"final":"x","tool":"bash"}', '{"tool":"bash","args":{},"more":1}',
                    '{"something":"else"}', "__import__('os').system('id')"):
            with self.assertRaises(ValueError):
                parse_reply(bad)

    def test_events_are_emitted_for_request_and_result(self):
        replies = iter(['{"tool":"list_files","args":{}}', '{"final":"ok"}'])
        events = []
        run_agent(lambda _: next(replies), self.runtime(), "list", emit=events.append)
        self.assertEqual([e["type"] for e in events], ["request", "result", "termination"])
        self.assertEqual(events[1]["result"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
