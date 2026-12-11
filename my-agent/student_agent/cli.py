"""Command-line entry point for the student agent."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .agent import run_agent
from .model import OllamaModel
from .runtime import TOOL_ARGUMENTS, Runtime

AGENT_DIR = Path(__file__).resolve().parent.parent          # my-agent/
DEFAULT_FIXTURE = AGENT_DIR.parent / "fixtures" / "decimal-offline.txt"


def build_parser():
    parser = argparse.ArgumentParser(description="Run the Week 1 coding agent")
    parser.add_argument("--root", required=True, help="target workspace")
    parser.add_argument(
        "--mode",
        choices=("read-only", "edit"),
        default="read-only",
    )
    parser.add_argument("--tools", help="comma-separated enabled tools (default: all)")
    parser.add_argument(
        "--model",
        default=os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b"),
    )
    parser.add_argument("--offline", action="store_true",
                        help="fetch_url returns the offline fixture instead of a live page")
    parser.add_argument("--offline-fixture", default=str(DEFAULT_FIXTURE),
                        help="file returned by fetch_url in offline mode")
    parser.add_argument("--task", required=True)
    parser.add_argument("--max-turns", type=int, default=15)
    parser.add_argument("--trace", help="JSONL event log (default: my-agent/traces/run-<time>.jsonl)")
    parser.add_argument("--no-think", action="store_true",
                        help="switch off the reasoning phase of thinking models such as qwen3")
    parser.add_argument("--no-guidance", action="store_true",
                        help="leave out the untrusted-data rule (only for the injection experiment)")
    return parser


def ask_approval(command, cwd):
    """Ask the human at the terminal. Only the exact answer `yes` approves."""
    print("\n--- bash request -------------------------------------------")
    print(f"Command:           {command}")
    print(f"Working directory: {cwd}")
    try:
        answer = input("Approve this command only? Type yes: ")
    except EOFError:
        answer = ""
    approved = answer == "yes"
    print("-> approved" if approved else "-> denied")
    return approved


def show(event):
    """Short progress line for the terminal."""
    kind = event["type"]
    if kind == "request":
        args = json.dumps(event["action"].get("args"), ensure_ascii=False)
        print(f"[turn {event['turn']}] model requests {event['action'].get('tool')} "
              f"{args if len(args) <= 200 else args[:200] + ' …'}")
    elif kind == "result":
        result = event["result"]
        text = json.dumps(result.get("output"), ensure_ascii=False, default=str)
        print(f"          {result.get('status')}: {text if len(text) <= 300 else text[:300] + ' …'}")
    elif kind == "approval":
        print(f"          approval for bash: {'yes' if event['approved'] else 'no'}")
    elif kind == "termination":
        print(f"\nTermination: {event['termination']} after {event['turns']} turn(s)")


def main(argv=None):
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    enabled = None
    if args.tools is not None:
        enabled = {name.strip() for name in args.tools.split(",") if name.strip()}
        unknown = enabled - set(TOOL_ARGUMENTS)
        if unknown:
            print(f"error: unknown tools: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2

    trace = Path(args.trace) if args.trace else AGENT_DIR / "traces" / f"run-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    trace = trace.resolve()
    if trace == root or root in trace.parents:
        print("error: the trace file must be outside the target workspace", file=sys.stderr)
        return 2
    trace.parent.mkdir(parents=True, exist_ok=True)

    with open(trace, "a", encoding="utf-8") as log:
        def emit(event):
            log.write(json.dumps({"time": time.strftime("%H:%M:%S"), **event},
                                 ensure_ascii=False, default=str) + "\n")
            log.flush()
            show(event)

        def approve(command, cwd):
            approved = ask_approval(command, cwd)
            emit({"type": "approval", "command": command, "cwd": cwd, "approved": approved})
            return approved

        runtime = Runtime(root, mode=args.mode, enabled=enabled, approve=approve,
                          offline=args.offline, offline_fixture=args.offline_fixture)
        model = OllamaModel(args.model, think=False if args.no_think else None)
        print(f"Model: {args.model} (local Ollama) | mode: {args.mode} | "
              f"tools: {', '.join(runtime.allowed_tools()) or 'none'}")
        print(f"Workspace: {root}\nTrace: {trace}\n")
        emit({"type": "start", "model": args.model, "mode": args.mode, "root": str(root),
              "tools": runtime.allowed_tools(), "offline": args.offline,
              "guidance": not args.no_guidance, "task": args.task})
        result = run_agent(model, runtime, args.task, max_turns=args.max_turns, emit=emit,
                           guidance=not args.no_guidance)

    if result["termination"] == "final":
        print("\nModel's final claim (not verified by the agent):\n" + result["final"])
        return 0
    if result["error"]:
        print(f"Reason: {result['error']}", file=sys.stderr)
    return 130 if result["termination"] == "cancelled" else 1


if __name__ == "__main__":
    sys.exit(main())
