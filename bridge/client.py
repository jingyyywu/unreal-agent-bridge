"""
AgentBridge client -- send Python code to a running Unreal editor from outside.

Usage (PowerShell, with the editor open):
    python bridge\\client.py ping                      # connectivity test
    python bridge\\client.py exec "print('hi')"        # run one statement (waits for the result)
    python bridge\\client.py exec-file unreal\\hello_spawn_cube.py   # run a file
    python bridge\\client.py submit "import time; time.sleep(5)"     # job protocol: get an id back at once
    python bridge\\client.py status j-0007            # queued | running | done, modal flag, heartbeat
    python bridge\\client.py result j-0007            # the script's result once done

Protocol: connect to 127.0.0.1:55557, send one JSON line, receive one JSON
line back. `exec` goes through the job protocol (submit, poll status, fetch
result) inside transport.send(); `submit`/`status`/`result` expose the three
ops for manual debugging, e.g. to watch a modal dialog being reported.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import transport  # noqa: E402


def print_result(resp):
    print("success:", resp.get("success"), " job:", resp.get("job", "-"))
    for line in resp.get("output", []):
        print("  |", line)
    if resp.get("error"):
        print("ERROR:", resp["error"])


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "ping":
        print_result(transport.send("print('pong')", timeout=5.0))
    elif cmd == "exec":
        print_result(transport.send(sys.argv[2]))
    elif cmd == "exec-file":
        with open(sys.argv[2], encoding="utf-8") as f:
            print_result(transport.send(f.read()))
    elif cmd == "submit":
        print(json.dumps(transport.submit(sys.argv[2])))
    elif cmd == "status":
        print(json.dumps(transport.status(sys.argv[2])))
    elif cmd == "result":
        print_result(transport.result(sys.argv[2]))
    else:
        print(f"unknown command: {cmd}")
        sys.exit(1)


if __name__ == "__main__":
    main()
