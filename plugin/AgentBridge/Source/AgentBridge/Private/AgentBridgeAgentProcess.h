// The built-in agent as a child process of the editor.
//
// One FAgentBridgeAgentProcess = one chat session. Start() spawns
//   "<python>" -X utf8 -u "<monitor_run.py>" --model <model id>
// with a hidden window, the agent_loop folder as working directory, and both
// standard streams piped: we WRITE the child's stdin (one JSON line per user
// message) and READ its stdout (one JSON line per event, plus the agent's own
// step-log lines). The pipe protocol is spelled out at the top of
// AgentBridgeModule.cpp; this class only moves bytes and watches the process.
//
// Lifecycle: Start -> Send... -> RequestStop (close the child's stdin: EOF is
// the end-of-session signal, the child closes its open job and exits) ->
// Poll sees the exit (or terminates the child 5 s after the request) ->
// handles closed. Kill() is the module-shutdown path: terminate and close now.
//
// Threading: game thread only. Poll() never blocks: the pipe is read with the
// platform's non-blocking read (PeekNamedPipe on Windows) and the exit is
// detected with IsProcRunning, so a busy child costs the editor nothing.

#pragma once

#include "CoreMinimal.h"
#include "HAL/PlatformProcess.h"

class FAgentBridgeAgentProcess
{
public:
	~FAgentBridgeAgentProcess();

	/**
	 * Spawn the agent. Python, Script and WorkingDir are absolute paths (the
	 * settings' Resolved* helpers); Model is passed as "--model <id>". False
	 * with a reason in OutError when a path is missing or the process could
	 * not be created; nothing is left open then.
	 */
	bool Start(const FString& Python, const FString& Script, const FString& WorkingDir, const FString& Model, FString& OutError);

	/**
	 * Spawn any command with the same pipes and polling (used for the catalog
	 * index build: "<python> -X utf8 -u <retrieval.py> build-index <dir>").
	 * Exe and WorkingDir absolute; Parms is the full argument string.
	 */
	bool StartCommand(const FString& Exe, const FString& Parms, const FString& WorkingDir, FString& OutError);

	/** Write {"text": Text} plus a newline to the child's stdin as UTF-8. False when there is no open stdin. */
	bool Send(const FString& Text);

	/**
	 * Graceful end of the session: close ONLY the stdin pair (the child reads
	 * EOF, closes its job and exits) and remember when. Poll() terminates the
	 * child if it is still alive 5 s later. Safe to call twice.
	 */
	void RequestStop();

	/**
	 * Every game-thread tick. Reads what the child wrote (non-blocking), appends
	 * complete lines (without their newline) to OutLines, and returns true once
	 * when the process has exited: OutExitCode is then its return code and every
	 * handle is closed (IsRunning() turns false). A partial last line is kept
	 * until its newline arrives, or flushed when the process exits.
	 */
	bool Poll(TArray<FString>& OutLines, int32& OutExitCode);

	/** Module shutdown: terminate the child (and its tree) if alive, close everything. */
	void Kill();

	/** True from a successful Start until Poll() reported the exit (or Kill). */
	bool IsRunning() const { return Proc.IsValid(); }

	/** True after RequestStop() while the process is still around. */
	bool IsStopping() const { return Proc.IsValid() && bStopRequested; }

private:
	void ReadAvailable();                       // stdout pipe -> Tail
	void TakeLines(TArray<FString>& OutLines);  // Tail -> complete lines
	void CloseStdin();
	void Finish();                              // close every handle, reset state

	FProcHandle Proc;
	uint32 Pid = 0;
	void* StdoutRead = nullptr;   // ours: the child's stdout (and stderr)
	void* StdoutWrite = nullptr;  // the child's end, kept so ClosePipe can release it
	void* StdinRead = nullptr;    // the child's end
	void* StdinWrite = nullptr;   // ours: the child's stdin
	TArray<uint8> Tail;           // bytes read but not yet terminated by a newline
	bool bStopRequested = false;
	double StopRequestedAt = 0.0;
	bool bTerminated = false;     // TerminateProc was sent after the grace period
};
