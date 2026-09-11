"""Chat entry for the editor's Agent Bridge Monitor (built-in agent mode).

The AgentBridge plugin spawns this script as a child process when the first
message of a chat is sent:

    python -X utf8 -u monitor_run.py --model <model id> [--max-steps 50]

and talks to it over the pipes, one JSON object per line.

Plugin -> here (stdin):
    {"text": "<the user's message>"}

Here -> plugin (stdout):
    {"kind": "ready", "session": "s-...", "model": "..."}   once, at start
    {"kind": "reply", "text": "..."}     the agent's reply to one message: every text it
                                         wrote during the turn, then its finish note or question
    {"kind": "error", "text": "..."}     the message raised; the session survives
    {"kind": "bye"}                      right before exit

Every other stdout line is the loop's own step log (loop._say), not JSON; the
plugin shows those in the Details activity log. EOF on stdin (the plugin
closed the pipe: New chat, mode switch, editor closing) ends the session:
the open job is closed and the process exits.

Same session semantics as run.py: the model keeps the whole conversation, a
reply that asks a question keeps the job (and its card) open and the next
message continues it.
"""
import argparse
import atexit
import json
import sys

import config

parser = argparse.ArgumentParser(description="Agent Bridge Monitor chat entry (see the module docstring)")
parser.add_argument("--model", default=None, help="model id for this session (default: config.MODEL)")
parser.add_argument("--max-steps", type=int, default=50,
                    help="model turns per instruction before the loop asks the user whether to continue "
                         "(loop.run's max_steps, the same default; a check-in interval, not a limit: a "
                         "scene-building job spends 5 to 8 turns on the plan, the catalog lookups and the "
                         "finish handshake before any script, seen 2026-09-10)")


def emit(kind, **fields):
    """One JSON line to the plugin, flushed at once so it never waits in a buffer."""
    print(json.dumps({"kind": kind, **fields}, ensure_ascii=False), flush=True)


def read_text(line):
    """The message in one stdin line: the "text" field of a JSON object, or the raw line."""
    line = line.strip()
    if line.startswith("{"):
        try:
            return str(json.loads(line).get("text") or "").strip()
        except ValueError:            # not valid JSON after all: take the line as typed
            pass
    return line


def assistant_texts(history, start):
    """Every text the model wrote during this turn, in order (history[start:]).
    The model's explanations arrive as plain assistant messages before its
    final finish / ask_user call; loop.run returns only that call's argument,
    so the chat would show the question without the reasons (seen 2026-09-10:
    "you never told me why")."""
    out = []
    for m in history[start:]:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", None)
        if role != "assistant":
            continue
        content = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
        text = content.strip() if isinstance(content, str) else ""
        if text:
            out.append(text)
    return out


def full_reply(texts, returned):
    """The transcript entry for one turn: what the model said, then what
    loop.run returned that is not already in it (the finish note, the
    question, the loop's own question when the budget runs out or a call
    repeats)."""
    rest = (returned or "").strip()
    for t in texts:
        rest = rest.replace(t, "").strip()
    return "\n\n".join(texts + ([rest] if rest else []))


def serve(loop, session, max_steps=50):
    """Answer messages until the plugin closes the pipe, then close the open job."""
    try:
        for line in sys.stdin:
            text = read_text(line)
            if not text:
                continue
            start = len(session.history)
            try:
                returned = loop.run(text, max_steps=max_steps, session=session)
            except Exception as e:    # this message failed; the session waits for the next one
                emit("error", text=f"{type(e).__name__}: {e}")
                continue
            emit("reply", text=full_reply(assistant_texts(session.history, start), returned))
    except KeyboardInterrupt:
        pass
    finally:
        loop.close_session(session)   # a job left open by a question gets its card finished
        emit("bye")


def main(argv=None):
    args = parser.parse_args(argv)
    if args.model:
        config.MODEL = args.model     # before loop is imported: llm.chat reads config.MODEL on every call
    import loop
    session = loop.Session()
    atexit.register(loop.close_session, session)   # killed instead of EOF: still finish the open job's card
    emit("ready", session=session.id, model=config.MODEL)
    serve(loop, session, max_steps=args.max_steps)


if __name__ == "__main__":
    main()
