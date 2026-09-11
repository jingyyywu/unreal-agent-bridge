"""Entry point: a session with the agent.

    python run.py                                    start the session, then type instructions
    python run.py "describe the task in one sentence" run this instruction first, then keep going

The session stays open after every reply: type the next instruction, an answer
to the agent's question, or a follow-up; the model keeps the whole
conversation. A reply that ends with a question keeps the job (and its card in
the editor's Agent Bridge Monitor) open; your next message continues it.
'exit' or Ctrl+C ends the session.
"""
import atexit
import sys
import loop


def instruct(task, session):
    """One instruction. An exception (rate limit, bad tool argument) is printed and the session goes on;
    Ctrl+C is not an Exception and still ends the session."""
    try:
        print(loop.run(task, session=session))
    except Exception as e:
        print(f"error: {type(e).__name__}: {e}")


if __name__ == "__main__":
    session = loop.Session()
    atexit.register(loop.close_session, session)   # the window closed on us: finish the open job's card
    first = " ".join(sys.argv[1:]).strip()
    print("AgentBridge session. Type an instruction; 'exit' to quit.")
    if first:
        instruct(first, session)
    try:
        while True:
            try:
                task = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if task.lower() in ("exit", "quit"):
                break
            if task:
                instruct(task, session)
    finally:
        loop.close_session(session)      # a job left open by a question gets its card finished
