# Lab 1: a small coding agent with a local Ollama model

A coding agent written from scratch with only the Python standard library. A local model
(Ollama) proposes one action per turn as JSON; the program checks permissions, runs the
tool and sends the result back. The agent repaired a pricing bug in `target-service/`,
and its permission checks blocked a prompt-injection attempt.

- New to agents? Start with [START-HERE.md](START-HERE.md), then [DETAILS.md](DETAILS.md)
  (simple explanations and diagrams).
- The agent, how to run it, and honest results: [my-agent/README.md](my-agent/README.md).
- Try the service yourself: `python3 playground/try_service.py`
  (add `--baseline` to see the original, broken version).
- The service before and after the repair: `git diff baseline -- target-service/orders/pricing.py`.

---

## Original course package notes

Start with HANDOUT.md (or the accompanying Word handout). Local Ollama only;
no API key, cloud model, or paid API is needed.

- target-service: deliberately defective service and customer acceptance tests.
- fixtures: offline documentation and harmless injection examples.
- checks: public behavior checks; these contain no completed agent.
- questionnaire.md: answer and submit this with your code and four-minute video.

Create my-agent/student_agent.py or a student_agent package yourself. Keep it
outside target-service. Use Python 3.10+, bash, Git, and local Ollama on macOS,
Linux, or a preconfigured Windows WSL2 environment.

By default this project uses `qwen3:8b`.
acceptable. Configure the choice with `--model` or `OLLAMA_MODEL`.

The baseline intentionally has five failing tests out of nine. The agent contract
checks are separate and run against the implementation.

## Credits and AI Usage
Ollama, Qwen3 8B, Qwen2.5-Coder 7B, Python standard library.
AI (Claude Code) was used in this project. 
