// AgentBridge module v0.4 -- the whole transport layer in one file.
//
// On editor startup, open a TCP listener on 127.0.0.1:55557. An external program
// connects and sends one line of JSON. Two protocols share the port:
//
//   v1 (kept as is):   {"script": "<python>"}
//                      -> executed on the game thread, answered in the same
//                         connection: {"success": true, "output": [...], "error": ""}
//
//   v2 job protocol:   {"op": "submit", "script": "<python>"}  -> {"accepted": true, "job": "j-0007", ...}
//     (job protocol)   {"op": "status", "job": "j-0007"}       -> {"state": "queued|running|done", "modal": false, ...}
//                      {"op": "result", "job": "j-0007"}       -> the v1 result line, once done
//                      {"op": "ask", "question": "...", "options": ["Undo","Keep"]}  -> {"accepted": true, "question": "q-0001"}
//                      {"op": "status", "job": "q-0001"}       -> {"state": "waiting_user|answered", "answer": "..."}
//                      (11.1b: the question shows in the Monitor window with one button per option;
//                       {"op": "answer", ...} exists for tests; people answer with the buttons.
//                       An optional "title" names the banner, e.g. "Run finished". An optional
//                       "undo_to": "<transaction id>" makes an answer starting with "Undo" undo
//                       every transaction above that marker, executed by the plugin itself on
//                       the game thread, so the click works even after the agent process has
//                       exited. The outcome ("undid 7 of 7") is reported by status.)
//                      {"op": "attach", "session": "s-..."}  -> {"ok": true, "session": "s-..."}, and the
//                       connection STAYS OPEN: it is the agent's presence. When it drops, every running
//                       or waiting card whose "session" is that id is finished by the editor at once.
//                      {"op": "run", "run": {"id": "r-0001", "session": "s-...", "title": "...", "label": "<the instruction>",
//                                            "state": "running|finished", "duration_s": 14.0, "started": "00:31:02",
//                                            "steps": [{"label": "...", "status": "pending|active|done|failed|skipped",
//                                                       "attempt": 1}],
//                                            "summary": "..."}}       -> {"ok": true} | {"ok": false, "error": "..."}
//                      (2026-09-09: one run of the agent = one CARD in the Monitor, newest on top, 30 kept.
//                       Upsert by id: an unknown id inserts a card (and opens the window when the run is
//                       running), a known id replaces the card's data in place; the card keeps any question
//                       attached to it. Missing fields default: title from the label or "Untitled", state
//                       running, attempt 1. Malformed = no "run" object or no "id".
//                       "ask" takes an optional "run": "r-0001": the question's buttons then sit inside that
//                       card instead of the top banner, and after the click the card reads "Kept" or
//                       "Undone: <outcome>". An unknown run id falls back to the banner. The question table
//                       entry, ids, status/answer/outcome and undo_to work exactly as without "run".)
//
// Monitor status line: the game thread sets "running j-0007 since ..." BEFORE a
// job and "last job ... done in N s" after it. While the Monitor tab is open and
// the editor is the active application, the job is armed in one frame and
// executed in the next, so the "running" line is painted before the editor
// freezes inside the script (Slate cannot repaint while the game thread runs
// Python). One frame per job is the whole cost. Scripts that start with
// "# agentbridge:internal" (the executor's own snapshots, markers, undo steps)
// are neither logged nor announced nor armed: the Monitor is the user's window
// and shows the agent's work, not the tool's bookkeeping.
//
// Why v2 exists: in v1 the game thread ran the script and sent the answer in the
// same call, so a slow script and a modal dialog looked identical to the client
// (silence, a timeout, then a retry that re-executes). v2 separates execution
// from the answer: submit returns an id at once, a game-thread ticker drains one
// job per frame, and status is answered OFF the game thread from a job table, a
// heartbeat counter and a modal flag that Slate keeps current even while the
// game thread sits inside a dialog. The client polls; nothing is lost.
//
// Threading model (an iron rule of UE: only the game thread touches the engine):
//   listener thread    FTcpListener's accept callback; hands the socket off at once
//   background thread  reads the request line; answers submit/status/result itself
//                      (job table + atomics only, no engine access); v1 requests
//                      hop to the game thread
//   game thread        FTSTicker callback each frame: heartbeat++, pop one job,
//                      ExecPythonCommandEx (may take seconds, may open a dialog),
//                      store the result; Slate's OnPreTick callback records
//                      whether a modal window is open (Slate keeps ticking inside
//                      a modal loop; the core ticker's script execution does not)
//
// Locking: one FCriticalSection guards the job table. Every access is a few
// microseconds (read or write a few fields) and the lock is NEVER held while a
// script runs, so status is never stuck behind execution.
//
// Shutdown (S6, 2026-09-10): every connection task captures a raw this, and an
// attach reader lives as long as the agent. ShutdownModule sets bShuttingDown,
// stops the listener, closes every socket a task is reading (Wait/Recv return
// at once) and waits, at most 3 s, for the in-flight task count to reach zero
// before the rest of the module is torn down. Game-thread hops posted by those
// tasks carry a shared "alive" flag and do nothing once the module is gone.
//
// ---- 0.4: the Monitor as the user's workplace (2026-09-09) ----
// The Monitor window carries a chat pane and a session dot, and the module
// runs the BUILT-IN AGENT for it (Project Settings > Plugins > Agent Bridge;
// settings in AgentBridgeSettings.h, the process in AgentBridgeAgentProcess.h).
// Both kinds of agent are clients of this same server: the built-in one is a
// child process of the editor, an external one is whatever the user runs; the
// port needs nothing.
//
//   Session dot     the set of open "attach" connections. HandleAttach adds the
//                   session id after its ok reply and removes it when the
//                   connection drops; every change is posted to the game thread
//                   as FAgentBridgeMonitor::SetPresence(count, newest id). The dot
//                   follows PRESENCE, not the child process: the built-in agent
//                   attaches on its first job, so the dot lights after the first
//                   message and goes off when the child exits.
//   Built-in agent  the first message of a chat spawns
//                     "<python>" -X utf8 -u "<monitor_run.py>" --model <model id>
//                   hidden, working directory = the agent_loop folder, stdin and
//                   stdout piped (UTF-8 both ways). "New chat" ends the session
//                   (stdin closed = EOF, the child closes its job and exits; after
//                   5 s without exit it is terminated) and clears the transcript,
//                   the next message starts a new one. Switching the mode to
//                   External ends a live session the same way. Module shutdown
//                   kills the child.
//   Pipe protocol   plugin -> child, one JSON object per line on stdin:
//                     {"text": "<the user's message>"}
//                   child -> plugin, one JSON object per line on stdout, "kind":
//                     {"kind":"ready","session":"s-...","model":"..."}   once at start
//                     {"kind":"reply","text":"..."}                     after each instruction
//                     {"kind":"error","text":"..."}                     the instruction raised; the child waits for the next line
//                     {"kind":"bye"}                                    right before exit
//                   Any stdout line that is NOT a JSON object with "kind" is a
//                   step-log line of the agent loop and goes to the Details
//                   activity log as "agent: <line>". stderr is merged into stdout.
//                   The child is polled every game-thread tick (never while a
//                   script executes); reads never block.
//   Unattended      {"op":"dismiss_modal"} -> {"ok":true,"modal_title":"..."} | {"ok":false,"error":"no modal window is open"}:
//                   the next Slate tick destroys the active modal window (a message box closes with its
//                   default answer, a save prompt cancels) so a script that opened a dialog can finish
//                   with nobody at the editor (2026-09-10: a Blueprint factory's "Cannot create a
//                   blueprint" box blocked a whole eval batch). transport.send uses it when
//                   AGENTBRIDGE_AUTO_DISMISS=1, which the eval sets; interactive use never dismisses.
//   Test doors      {"op":"chat","text":"..."} sends a message exactly like the Monitor's
//                   input box (refused in External mode); {"op":"chat","new":true} is the
//                   New chat button. {"op":"chat_state"} -> {"live","pending","builtin",
//                   "model","presence","session","transcript":[...]} from a mirror the
//                   module keeps of the pane, so bridge/test_jobs.py can drive the chat.

#include "Modules/ModuleManager.h"
#include "AgentBridgeMonitor.h"                 // in-editor observation window
#include "AgentBridgeSettings.h"                // Project Settings > Plugins > Agent Bridge
#include "AgentBridgeAgentProcess.h"            // the built-in agent as a child process
#include "AgentBridgeBPLibrary.h"               // CountTransactionsAbove (end-of-run "Undo all")
#include "Editor.h"                             // GEditor->UndoTransaction
#include "Common/TcpListener.h"                 // FTcpListener (Networking module)
#include "Interfaces/IPv4/IPv4Endpoint.h"       // FIPv4Endpoint / FIPv4Address
#include "Sockets.h"                            // FSocket
#include "SocketSubsystem.h"                    // Socket destruction
#include "IPythonScriptPlugin.h"                // ExecPythonCommandEx
#include "Dom/JsonObject.h"
#include "Serialization/JsonSerializer.h"
#include "Async/Async.h"                        // AsyncTask(thread, lambda)
#include "Containers/Ticker.h"                  // FTSTicker (game-thread per-frame callback)
#include "Framework/Application/SlateApplication.h"   // modal window detection
#include "Widgets/SWindow.h"
#include "HAL/CriticalSection.h"
#include "HAL/FileManager.h"                    // IFileManager (catalog file stamps)
#include "Misc/Paths.h"                         // FPaths (the catalog folder)
#include "CoreGlobals.h"                        // GIsSlowTask (progress window vs dialog)
#include "HAL/PlatformProcess.h"                // Sleep (shutdown drain)
#include "Misc/ScopeLock.h"
#include <atomic>

DEFINE_LOG_CATEGORY_STATIC(LogAgentBridge, Log, All);

static constexpr uint16 BRIDGE_PORT = 55557;
static constexpr double JOB_RETENTION_SECONDS = 600.0;   // finished jobs are forgotten after this
static const TCHAR* INTERNAL_PREFIX = TEXT("# agentbridge:internal");   // executor bookkeeping: not shown in the Monitor

enum class EBridgeJobState : uint8 { Queued, Running, Done };

static const TCHAR* JobStateName(EBridgeJobState S)
{
	switch (S)
	{
	case EBridgeJobState::Queued:  return TEXT("queued");
	case EBridgeJobState::Running: return TEXT("running");
	default:                       return TEXT("done");
	}
}

struct FBridgeJob
{
	FString Id;
	FString Script;                 // cleared once executed (results keep memory, scripts do not)
	EBridgeJobState State = EBridgeJobState::Queued;
	double SubmittedAt = 0.0;
	double StartedAt = 0.0;
	double FinishedAt = 0.0;
	FString ResultJson;             // the v1 result line, valid once Done
};

// A question for the user, shown in the Monitor window with one button per
// option (2026-09-08). First consumer: the end-of-run "Keep / Undo all"
// (decision, 2026-09-09: never ask in the middle of a job; the user reviews
// once, when the whole job is done). There is no timeout: the user answers
// when they look at the editor, and an "Undo ..." answer is executed here.
struct FBridgeQuestion
{
	FString Id;
	FString Text;
	TArray<FString> Options;
	FString Answer;                 // empty until the user clicked AND the plugin acted on it
	double AskedAt = 0.0;
	double AnsweredAt = 0.0;
	bool bDeciding = false;         // Decide() is acting on a click; a second answer is ignored
	// Rule (2026-09-09): "Undo all" belongs to the newest finished job
	// while the undo history is untouched. The top of the stack when the buttons
	// appeared is remembered; when it moves (the user's own edit or selection, or
	// the next job's first change) the question is answered Keep automatically;
	// an "Undo all" click re-checks the top at click time as well (m4, 2026-09-10).
	bool bWatchHistory = false;
	FString TopAtAsk;               // "" = the stack was empty then
	bool bHasUndoTarget = false;    // "undo_to" was given (an empty marker = the stack was empty then)
	FString UndoToMarker;
	FString Outcome;                // what the plugin did on the answer, e.g. "undid 7 of 7"
};

class FAgentBridgeModule : public IModuleInterface
{
public:
	virtual void StartupModule() override
	{
		FAgentBridgeMonitor::OnDecision.BindRaw(this, &FAgentBridgeModule::OnDecision);
		// Chat pane: the Monitor owns the transcript, the module owns the agent process
		FAgentBridgeMonitor::OnChatSend.BindRaw(this, &FAgentBridgeModule::OnChatSend);
		FAgentBridgeMonitor::OnNewChat.BindRaw(this, &FAgentBridgeModule::OnNewChat);
		FAgentBridgeMonitor::OnModeChanged.BindRaw(this, &FAgentBridgeModule::OnModeChanged);
		FAgentBridgeMonitor::OnModelChanged.BindRaw(this, &FAgentBridgeModule::OnModelChanged);
		FAgentBridgeMonitor::OnPrepareCatalog.BindRaw(this, &FAgentBridgeModule::OnPrepareCatalog);
		RefreshCatalogState();
		{
			const UAgentBridgeSettings* Settings = UAgentBridgeSettings::Get();
			FAgentBridgeMonitor::SetBuiltInMode(Settings->bBuiltInAgent);
			FAgentBridgeMonitor::SetModels(Settings->Models, Settings->DefaultModel);
		}
		// Loopback only: local machine access
		const FIPv4Endpoint Endpoint(FIPv4Address(127, 0, 0, 1), BRIDGE_PORT);
		Listener = MakeUnique<FTcpListener>(Endpoint);
		Listener->OnConnectionAccepted().BindRaw(this, &FAgentBridgeModule::OnConnection);

		// Game-thread per-frame callback: heartbeat + one job per frame
		TickHandle = FTSTicker::GetCoreTicker().AddTicker(
			FTickerDelegate::CreateRaw(this, &FAgentBridgeModule::Tick), 0.0f);

		// Slate keeps ticking inside a modal window's own loop, so this callback
		// can report a dialog even while the game thread is stuck in a script.
		if (FSlateApplication::IsInitialized())
		{
			SlateTickHandle = FSlateApplication::Get().OnPreTick().AddRaw(this, &FAgentBridgeModule::OnSlateTick);
		}

		FAgentBridgeMonitor::Register(); // Window > Agent Bridge Monitor
		UE_LOG(LogAgentBridge, Log, TEXT("AgentBridge listening on 127.0.0.1:%d (job protocol v2)"), BRIDGE_PORT);
	}

	virtual void ShutdownModule() override
	{
		bShuttingDown.store(true);
		*Alive = false;   // game-thread hops posted earlier find the module gone and do nothing
		Agent.Kill();   // the built-in agent must not outlive the editor
		Listener.Reset(); // destruction stops the listener thread: no new connection from here on

		// S6 drain (2026-09-10): every background task captured a raw this. Close
		// the sockets they read (Wait/Recv return at once on a closed socket, the
		// attach loop then sees bShuttingDown), then wait, bounded, until every
		// task has ended. Only then is it safe to tear the rest down.
		{
			FScopeLock Lock(&SocketLock);
			for (FSocket* S : OpenSockets)
			{
				if (S) S->Close();
			}
		}
		const double Deadline = FPlatformTime::Seconds() + 3.0;
		while (InFlightTasks.load() > 0 && FPlatformTime::Seconds() < Deadline)
		{
			FPlatformProcess::Sleep(0.01f);
		}
		if (InFlightTasks.load() > 0)
		{
			UE_LOG(LogAgentBridge, Warning, TEXT("shutdown: %d connection task(s) still running after 3 s; continuing"), InFlightTasks.load());
		}

		FAgentBridgeMonitor::OnDecision.Unbind();
		FAgentBridgeMonitor::OnChatSend.Unbind();
		FAgentBridgeMonitor::OnNewChat.Unbind();
		FAgentBridgeMonitor::OnModeChanged.Unbind();
		FAgentBridgeMonitor::OnModelChanged.Unbind();
		FAgentBridgeMonitor::OnPrepareCatalog.Unbind();
		Indexer.Kill();
		FAgentBridgeMonitor::Unregister();
		if (TickHandle.IsValid())
		{
			FTSTicker::GetCoreTicker().RemoveTicker(TickHandle);
		}
		if (FSlateApplication::IsInitialized() && SlateTickHandle.IsValid())
		{
			FSlateApplication::Get().OnPreTick().Remove(SlateTickHandle);
		}
	}

private:
	TUniquePtr<FTcpListener> Listener;
	FTSTicker::FDelegateHandle TickHandle;
	FDelegateHandle SlateTickHandle;

	// ---- job table: any thread, always under JobLock, never held during execution ----
	FCriticalSection JobLock;
	TMap<FString, FBridgeJob> Jobs;
	TArray<FString> Pending;        // FIFO of queued ids
	uint32 NextJobNumber = 1;
	TMap<FString, FBridgeQuestion> Questions;   // under JobLock as well
	uint32 NextQuestionNumber = 1;
	TSet<FString> AttachedSessions;             // under JobLock: open presence connections (the session dot)
	FString NewestAttachedSession;              // under JobLock: the id shown next to the dot

	// ---- the built-in agent: game thread only ----
	FAgentBridgeAgentProcess Agent;
	// ---- the catalog index build ("Prepare catalog"): game thread only ----
	FAgentBridgeAgentProcess Indexer;
	FString IndexerSummary;                     // the last stdout line of the build (its one-line result)

	// ---- chat test door: a mirror of the chat pane, under JobLock ----
	// The "chat" op sends a message exactly like the Monitor's input box and
	// "chat_state" reads this mirror on the background thread, so the whole
	// path (spawn, pipes, presence, reply) is testable without a click.
	TArray<FString> ChatMirror;        // "user: ...", "agent: ...", "error: ...", "system: ..." (last 50)
	bool bChatLive = false;            // the agent process is running
	bool bChatPending = false;         // a reply is expected

	// ---- liveness: game thread writes, background threads read ----
	std::atomic<uint64> Heartbeat{0};           // +1 per game-thread tick
	std::atomic<double> LastTickSeconds{0.0};   // when the game thread last ticked
	std::atomic<bool> ModalOpen{false};         // Slate: a modal window is up
	std::atomic<bool> SlowTaskOpen{false};      // ... and it is a progress window (GIsSlowTask), not a dialog
	std::atomic<bool> bShuttingDown{false};     // lets attached-session reads return at module shutdown
	// ---- shutdown drain (S6): what ShutdownModule waits for ----
	std::atomic<int32> InFlightTasks{0};        // background connection tasks alive (they hold a raw this)
	FCriticalSection SocketLock;
	TSet<FSocket*> OpenSockets;                 // under SocketLock: sockets a background task is reading
	// Game-thread hops (ask, answer, chat, v1) capture this and may still sit in
	// the game thread's queue when ShutdownModule (also game thread) has run:
	// they check this flag first. Written and read on the game thread only.
	TSharedRef<bool> Alive = MakeShared<bool>(true);
	FCriticalSection ModalLock;
	FString ModalTitle;                         // under ModalLock
	std::atomic<bool> DismissModalRequested{false};   // "dismiss_modal" op: OnSlateTick closes the active modal window
	FString DismissModalTitle;                        // the title that window had when the op was received (under ModalLock)
	bool bExecuting = false;                    // game thread only: re-entrancy guard
	FString ArmedId, ArmedScript;               // game thread only: job announced this frame, runs next frame

	// ================= listener thread =================
	bool OnConnection(FSocket* Socket, const FIPv4Endpoint& RemoteEndpoint)
	{
		if (bShuttingDown.load())
		{
			return false; // refused: the listener closes and destroys the socket itself
		}
		// Read on a background thread (network reads may block; never stall the
		// listener). v2 ops are answered right there; v1 hops to the game thread.
		// The task is counted and its socket registered before it starts, so
		// ShutdownModule can close the socket and wait for the task to end (S6).
		InFlightTasks.fetch_add(1);
		{
			FScopeLock Lock(&SocketLock);
			OpenSockets.Add(Socket);
		}
		AsyncTask(ENamedThreads::AnyBackgroundThreadNormalTask, [this, Socket]()
		{
			ServeConnection(Socket);
			InFlightTasks.fetch_sub(1);   // last touch of this from the task
		});
		return true; // true = accept the connection
	}

	// The body of one connection task (background thread). Every path removes
	// the socket from OpenSockets before it is destroyed or handed to the game thread.
	void ServeConnection(FSocket* Socket)
	{
		const FString Request = ReadLine(Socket);

		TSharedPtr<FJsonObject> Json;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Request);
		const bool bParsed = FJsonSerializer::Deserialize(Reader, Json) && Json.IsValid();
		FString Op;
		const bool bHasOp = bParsed && Json->TryGetStringField(TEXT("op"), Op);
		if (bHasOp && Op == TEXT("attach"))
		{
			HandleAttach(Socket, Json.ToSharedRef());   // stays on this thread until the agent is gone
			ForgetSocket(Socket);
			ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(Socket);
			return;
		}
		if (bHasOp)
		{
			const FString Response = HandleOp(Op, Json.ToSharedRef());   // background thread
			SendAll(Socket, Response + TEXT("\n"));
			ForgetSocket(Socket);
			ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(Socket);
			return;
		}

		ForgetSocket(Socket);
		if (bShuttingDown.load())
		{
			// The game thread is tearing the module down: no hop, answer here.
			SendAll(Socket, ErrorLine(TEXT("editor is shutting down")) + TEXT("\n"));
			ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(Socket);
			return;
		}
		const TSharedRef<bool> AliveRef = Alive;
		AsyncTask(ENamedThreads::GameThread, [this, AliveRef, Socket, Request]()
		{
			if (!*AliveRef)
			{
				ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(Socket);
				return;   // the module is gone; the process is exiting
			}
			const FString Response = HandleLegacyRequest(Request);
			SendAll(Socket, Response + TEXT("\n"));
			ISocketSubsystem::Get(PLATFORM_SOCKETSUBSYSTEM)->DestroySocket(Socket);
		});
	}

	void ForgetSocket(FSocket* Socket)
	{
		FScopeLock Lock(&SocketLock);
		OpenSockets.Remove(Socket);
	}

	// ================= background thread: the agent's presence =================
	// {"op": "attach", "session": "s-..."}: the agent keeps this connection open for
	// the life of its session and never sends anything else on it. Presence IS the
	// connection: when it drops (the process was killed, the window closed), the
	// operating system closes the socket, this read returns, and every running or
	// waiting card of that session is finished at once. No heartbeat, no timer,
	// no guessing about slow scripts (decision, 2026-09-09: "how do we detect that
	// the agent side is gone", not "how long has it been quiet").
	// The socket is owned by ServeConnection: registered in OpenSockets before this
	// runs (ShutdownModule closes it, which ends the Wait below at once) and
	// destroyed after this returns.
	void HandleAttach(FSocket* Socket, const TSharedRef<FJsonObject>& Json)
	{
		FString SessionId;
		Json->TryGetStringField(TEXT("session"), SessionId);
		{
			const TSharedRef<FJsonObject> Resp = MakeShared<FJsonObject>();
			Resp->SetBoolField(TEXT("ok"), !SessionId.IsEmpty());
			Resp->SetStringField(TEXT("session"), SessionId);
			if (SessionId.IsEmpty()) Resp->SetStringField(TEXT("error"), TEXT("attach needs a \"session\" id"));
			SendAll(Socket, ToJsonLine(Resp) + TEXT("\n"));
		}
		if (!SessionId.IsEmpty())
		{
			UE_LOG(LogAgentBridge, Log, TEXT("agent session %s attached"), *SessionId);
			SessionAttached(SessionId, /*bAttached*/ true);   // the session dot turns green
			uint8 Buf[64];
			while (!bShuttingDown.load())
			{
				if (!Socket->Wait(ESocketWaitConditions::WaitForRead, FTimespan::FromMilliseconds(500)))
				{
					continue;                          // quiet, still connected
				}
				int32 Read = 0;
				if (!Socket->Recv(Buf, sizeof(Buf), Read) || Read <= 0)
				{
					break;                             // closed by the peer, or the peer is gone
				}
			}
			SessionAttached(SessionId, /*bAttached*/ false);  // disconnect and shutdown alike
			if (!bShuttingDown.load())
			{
				UE_LOG(LogAgentBridge, Log, TEXT("agent session %s disconnected: its live cards are finished"), *SessionId);
				AsyncTask(ENamedThreads::GameThread, [SessionId]()
				{
					FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("agent session %s disconnected"), *SessionId));
					FAgentBridgeMonitor::FinishRunsOfSession(SessionId,
						TEXT("The agent disconnected before finishing this job. Untouched steps were not started."));
				});
			}
		}
	}

	// The set of open presence connections (any thread, under JobLock). Every
	// change is posted to the game thread for the Monitor's session dot; at
	// module shutdown the set is still kept right but nothing is posted, since
	// the Monitor is being torn down on the game thread at that moment.
	void SessionAttached(const FString& SessionId, bool bAttached)
	{
		int32 Count = 0;
		FString Newest;
		{
			FScopeLock Lock(&JobLock);
			if (bAttached)
			{
				AttachedSessions.Add(SessionId);
				NewestAttachedSession = SessionId;
			}
			else
			{
				AttachedSessions.Remove(SessionId);
				if (NewestAttachedSession == SessionId)
				{
					NewestAttachedSession.Empty();
					for (const FString& S : AttachedSessions) NewestAttachedSession = S;   // any survivor
				}
			}
			Count = AttachedSessions.Num();
			Newest = NewestAttachedSession;
		}
		if (bShuttingDown.load()) return;
		AsyncTask(ENamedThreads::GameThread, [Count, Newest]()
		{
			FAgentBridgeMonitor::SetPresence(Count, Newest);
		});
	}

	// ================= background thread: the three ops =================
	FString HandleOp(const FString& Op, const TSharedRef<FJsonObject>& Json)
	{
		const TSharedRef<FJsonObject> Resp = MakeShared<FJsonObject>();
		const double Now = FPlatformTime::Seconds();

		if (Op == TEXT("submit"))
		{
			FString Script;
			if (!Json->TryGetStringField(TEXT("script"), Script))
			{
				Resp->SetBoolField(TEXT("accepted"), false);
				Resp->SetStringField(TEXT("error"), TEXT("bad request: submit needs a \"script\" field"));
				return ToJsonLine(Resp);
			}
			FString Id;
			int32 QueuedAhead = 0;
			{
				FScopeLock Lock(&JobLock);
				Id = FString::Printf(TEXT("j-%04u"), NextJobNumber++);
				FBridgeJob& Job = Jobs.Add(Id);
				Job.Id = Id;
				Job.Script = Script;
				Job.State = EBridgeJobState::Queued;
				Job.SubmittedAt = Now;
				QueuedAhead = Pending.Num();
				Pending.Add(Id);
			}
			Resp->SetBoolField(TEXT("accepted"), true);
			Resp->SetStringField(TEXT("job"), Id);
			Resp->SetNumberField(TEXT("queued_ahead"), QueuedAhead);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("ask"))
		{
			FString Text;
			if (!Json->TryGetStringField(TEXT("question"), Text))
			{
				Resp->SetBoolField(TEXT("accepted"), false);
				Resp->SetStringField(TEXT("error"), TEXT("bad request: ask needs a \"question\" field"));
				return ToJsonLine(Resp);
			}
			TArray<FString> Options;
			const TArray<TSharedPtr<FJsonValue>>* Arr = nullptr;
			if (Json->TryGetArrayField(TEXT("options"), Arr))
			{
				for (const TSharedPtr<FJsonValue>& V : *Arr) { FString O; if (V->TryGetString(O) && !O.IsEmpty()) Options.Add(O); }
			}
			if (Options.Num() == 0) { Options = { TEXT("Yes"), TEXT("No") }; }
			FString Title;                                   // optional: names the banner
			Json->TryGetStringField(TEXT("title"), Title);
			FString UndoTo;                                  // optional: an "Undo ..." answer undoes above this marker
			const bool bHasUndoTarget = Json->HasField(TEXT("undo_to")) && Json->TryGetStringField(TEXT("undo_to"), UndoTo);
			FString RunId;                                   // optional: show the buttons inside that run's card
			Json->TryGetStringField(TEXT("run"), RunId);
			FString QId;
			{
				FScopeLock Lock(&JobLock);
				QId = FString::Printf(TEXT("q-%04u"), NextQuestionNumber++);
				FBridgeQuestion& Q = Questions.Add(QId);
				Q.Id = QId; Q.Text = Text; Q.Options = Options; Q.AskedAt = Now;
				Q.bHasUndoTarget = bHasUndoTarget; Q.UndoToMarker = UndoTo;
			}
			// Slate only on the game thread; also open the Monitor so the user sees it.
			// The card's buttons when the run is known, else the generic top banner.
			const TSharedRef<bool> AliveRef = Alive;
			AsyncTask(ENamedThreads::GameThread, [this, AliveRef, QId, Text, Options, Title, RunId, bHasUndoTarget]()
			{
				if (!*AliveRef) return;   // module shut down before this hop ran
				if (RunId.IsEmpty() || !FAgentBridgeMonitor::SetRunQuestion(RunId, QId, Text, Options))
				{
					FAgentBridgeMonitor::SetQuestion(QId, Text, Options, Title);
				}
				FAgentBridgeMonitor::Show();
				if (bHasUndoTarget)
				{
					// Where the undo stack stands now; Tick watches it (game thread, no lock held while reading the engine)
					const FString Top = UAgentBridgeBPLibrary::GetLastTransactionId();
					FScopeLock Lock(&JobLock);
					if (FBridgeQuestion* Q = Questions.Find(QId)) { Q->TopAtAsk = Top; Q->bWatchHistory = true; }
				}
			});
			Resp->SetBoolField(TEXT("accepted"), true);
			Resp->SetStringField(TEXT("question"), QId);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("answer"))   // automation and tests; a person answers with the Monitor's buttons
		{
			FString QId, Answer;
			if (!Json->TryGetStringField(TEXT("question"), QId) || !Json->TryGetStringField(TEXT("answer"), Answer))
			{
				Resp->SetBoolField(TEXT("ok"), false);
				Resp->SetStringField(TEXT("error"), TEXT("bad request: answer needs \"question\" and \"answer\""));
				return ToJsonLine(Resp);
			}
			bool bOk = false;
			{
				FScopeLock Lock(&JobLock);
				const FBridgeQuestion* Q = Questions.Find(QId);
				bOk = Q && Q->Answer.IsEmpty();
			}
			if (bOk)
			{
				// Same path as a Monitor click: recorded, acted on (undo) and cleared on the game thread
				const TSharedRef<bool> AliveRef = Alive;
				AsyncTask(ENamedThreads::GameThread, [this, AliveRef, QId, Answer]() { if (*AliveRef) Decide(QId, Answer); });
			}
			Resp->SetBoolField(TEXT("ok"), bOk);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("run"))   // the executor's run card (see the protocol block above)
		{
			const TSharedPtr<FJsonObject>* RunObj = nullptr;
			if (!Json->TryGetObjectField(TEXT("run"), RunObj) || !RunObj->IsValid())
			{
				Resp->SetBoolField(TEXT("ok"), false);
				Resp->SetStringField(TEXT("error"), TEXT("bad request: run needs a \"run\" object"));
				return ToJsonLine(Resp);
			}
			// Parsed here (pure, no engine access) so a bad request is refused in the reply;
			// the card itself is Slate and goes to the game thread.
			FAgentBridgeRun Run;
			FString Error;
			if (!FAgentBridgeMonitor::ParseRunJson(RunObj->ToSharedRef(), Run, Error))
			{
				Resp->SetBoolField(TEXT("ok"), false);
				Resp->SetStringField(TEXT("error"), Error);
				return ToJsonLine(Resp);
			}
			AsyncTask(ENamedThreads::GameThread, [Run]() { FAgentBridgeMonitor::SetRun(Run); });
			Resp->SetBoolField(TEXT("ok"), true);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("dismiss_modal"))   // unattended runs: close the modal window a script opened
		{
			if (!ModalOpen.load())
			{
				Resp->SetBoolField(TEXT("ok"), false);
				Resp->SetStringField(TEXT("error"), TEXT("no modal window is open"));
				return ToJsonLine(Resp);
			}
			if (SlowTaskOpen.load())
			{
				Resp->SetBoolField(TEXT("ok"), false);
				Resp->SetStringField(TEXT("error"), TEXT("the modal window is a progress dialog (slow task): it closes by itself when the work is done"));
				return ToJsonLine(Resp);
			}
			FString Title;
			{
				FScopeLock Lock(&ModalLock);
				Title = ModalTitle;
				DismissModalTitle = Title;   // the request is for THIS window only (see OnSlateTick)
			}
			DismissModalRequested.store(true);
			Resp->SetBoolField(TEXT("ok"), true);
			Resp->SetStringField(TEXT("modal_title"), Title);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("chat"))   // test door: the same path as the Monitor's input box and its New chat button
		{
			bool bNew = false;
			Json->TryGetBoolField(TEXT("new"), bNew);
			FString Text;
			Json->TryGetStringField(TEXT("text"), Text);
			Text = Text.TrimStartAndEnd();
			if (!bNew && Text.IsEmpty())
			{
				Resp->SetBoolField(TEXT("accepted"), false);
				Resp->SetStringField(TEXT("error"), TEXT("bad request: chat needs a \"text\" field, or \"new\": true"));
				return ToJsonLine(Resp);
			}
			if (!FAgentBridgeMonitor::IsBuiltInMode())
			{
				Resp->SetBoolField(TEXT("accepted"), false);
				Resp->SetStringField(TEXT("error"), TEXT("agent mode is External: the chat pane is disabled"));
				return ToJsonLine(Resp);
			}
			const TSharedRef<bool> AliveRef = Alive;
			AsyncTask(ENamedThreads::GameThread, [this, AliveRef, bNew, Text]()
			{
				if (!*AliveRef) return;   // module shut down before this hop ran
				if (bNew)
				{
					FAgentBridgeMonitor::ClearChat();
					OnNewChat();
					return;
				}
				// Exactly what SendFromInput does in the Monitor
				FAgentBridgeMonitor::AppendChat(EAgentChatRole::User, Text);
				FAgentBridgeMonitor::SetReplyPending(true);
				OnChatSend(Text);
			});
			Resp->SetBoolField(TEXT("accepted"), true);
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("chat_state"))   // test door: the chat pane's state, from the module's mirror
		{
			FScopeLock Lock(&JobLock);
			Resp->SetBoolField(TEXT("live"), bChatLive);
			Resp->SetBoolField(TEXT("pending"), bChatPending);
			Resp->SetBoolField(TEXT("builtin"), FAgentBridgeMonitor::IsBuiltInMode());
			Resp->SetStringField(TEXT("model"), FAgentBridgeMonitor::CurrentModel());
			Resp->SetNumberField(TEXT("presence"), AttachedSessions.Num());
			Resp->SetStringField(TEXT("session"), NewestAttachedSession);
			TArray<TSharedPtr<FJsonValue>> Lines;
			for (const FString& L : ChatMirror) Lines.Add(MakeShared<FJsonValueString>(L));
			Resp->SetArrayField(TEXT("transcript"), Lines);
			return ToJsonLine(Resp);
		}

		FString Id;
		if (!Json->TryGetStringField(TEXT("job"), Id))
		{
			Resp->SetStringField(TEXT("state"), TEXT("unknown"));
			Resp->SetStringField(TEXT("error"), TEXT("bad request: ") + Op + TEXT(" needs a \"job\" field"));
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("status") && Id.StartsWith(TEXT("q-")))
		{
			FScopeLock Lock(&JobLock);
			Resp->SetStringField(TEXT("question"), Id);
			if (const FBridgeQuestion* Q = Questions.Find(Id))
			{
				const bool bAnswered = !Q->Answer.IsEmpty();
				Resp->SetStringField(TEXT("state"), bAnswered ? TEXT("answered") : TEXT("waiting_user"));
				Resp->SetStringField(TEXT("answer"), Q->Answer);
				Resp->SetStringField(TEXT("outcome"), Q->Outcome);
				Resp->SetNumberField(TEXT("waiting_for"), (bAnswered ? Q->AnsweredAt : Now) - Q->AskedAt);
			}
			else
			{
				Resp->SetStringField(TEXT("state"), TEXT("unknown"));
			}
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("status"))
		{
			EBridgeJobState State = EBridgeJobState::Queued;
			double SubmittedAt = 0.0, StartedAt = 0.0, FinishedAt = 0.0;
			bool bKnown = false;
			int32 QueuedAhead = 0;
			{
				FScopeLock Lock(&JobLock);
				if (const FBridgeJob* Job = Jobs.Find(Id))
				{
					bKnown = true;
					State = Job->State;
					SubmittedAt = Job->SubmittedAt;
					StartedAt = Job->StartedAt;
					FinishedAt = Job->FinishedAt;
					QueuedAhead = Pending.IndexOfByKey(Id);
				}
			}
			Resp->SetStringField(TEXT("job"), Id);
			if (!bKnown)
			{
				Resp->SetStringField(TEXT("state"), TEXT("unknown"));
				return ToJsonLine(Resp);
			}
			Resp->SetStringField(TEXT("state"), JobStateName(State));
			Resp->SetNumberField(TEXT("elapsed"), Now - SubmittedAt);
			Resp->SetNumberField(TEXT("running_for"), State == EBridgeJobState::Running ? Now - StartedAt : 0.0);
			Resp->SetNumberField(TEXT("queued_ahead"), QueuedAhead < 0 ? 0 : QueuedAhead);
			Resp->SetNumberField(TEXT("heartbeat"), static_cast<double>(Heartbeat.load()));
			Resp->SetNumberField(TEXT("game_thread_stalled_s"), Now - LastTickSeconds.load());
			const bool bModal = ModalOpen.load();
			Resp->SetBoolField(TEXT("modal"), bModal);
			// A progress window (FScopedSlowTask with a dialog: imports, cooks, saves) is a modal
			// window too, but it needs no click and goes away by itself; GIsSlowTask tells the
			// two apart at the engine level, so the client can wait instead of reporting BLOCKED.
			Resp->SetBoolField(TEXT("slow_task"), SlowTaskOpen.load());
			if (bModal)
			{
				FScopeLock Lock(&ModalLock);
				Resp->SetStringField(TEXT("modal_title"), ModalTitle);
			}
			return ToJsonLine(Resp);
		}

		if (Op == TEXT("result"))
		{
			FString ResultJson;
			EBridgeJobState State = EBridgeJobState::Queued;
			bool bKnown = false;
			{
				FScopeLock Lock(&JobLock);
				if (const FBridgeJob* Job = Jobs.Find(Id))
				{
					bKnown = true;
					State = Job->State;
					if (State == EBridgeJobState::Done)
					{
						ResultJson = Job->ResultJson;
					}
				}
			}
			if (bKnown && State == EBridgeJobState::Done)
			{
				return ResultJson;   // already a complete v1 line
			}
			Resp->SetBoolField(TEXT("success"), false);
			Resp->SetArrayField(TEXT("output"), {});
			Resp->SetStringField(TEXT("state"), bKnown ? JobStateName(State) : TEXT("unknown"));
			Resp->SetStringField(TEXT("error"), bKnown
				? FString::Printf(TEXT("job %s is %s, not done"), *Id, JobStateName(State))
				: FString::Printf(TEXT("unknown job %s (forgotten after %.0f s, or the editor restarted)"), *Id, JOB_RETENTION_SECONDS));
			return ToJsonLine(Resp);
		}

		Resp->SetStringField(TEXT("error"), TEXT("unknown op: ") + Op + TEXT(" (submit | status | result | ask | answer | run | attach | chat | chat_state | dismiss_modal)"));
		return ToJsonLine(Resp);
	}

	// ================= game thread: one job per frame =================
	bool Tick(float DeltaTime)
	{
		Heartbeat.fetch_add(1);
		LastTickSeconds.store(FPlatformTime::Seconds());

		if (bExecuting)
		{
			return true;   // a modal loop inside a running script can pump this ticker; never re-enter
		}
		PollAgent();       // the built-in agent's stdout and exit (non-blocking)
		PollIndexer();     // the catalog index build, when one runs
		AutoKeepIfHistoryMoved();

		// A job armed last frame: its "running" line has been painted, run it now.
		if (!ArmedId.IsEmpty())
		{
			const FString Id = ArmedId, Script = ArmedScript;
			ArmedId.Empty();
			ArmedScript.Empty();
			Execute(Id, Script, /*bLog*/ true);
			return true;
		}

		FString Id, Script;
		int32 QueuedBehind = 0;
		{
			FScopeLock Lock(&JobLock);
			if (Pending.Num() > 0)
			{
				Id = Pending[0];
				Pending.RemoveAt(0);
				if (FBridgeJob* Job = Jobs.Find(Id))
				{
					Job->State = EBridgeJobState::Running;
					Job->StartedAt = FPlatformTime::Seconds();
					Script = Job->Script;
				}
				else
				{
					Id.Empty();
				}
				QueuedBehind = Pending.Num();
			}
		}
		if (Id.IsEmpty())
		{
			PruneFinishedJobs();
			return true;
		}

		if (Script.StartsWith(INTERNAL_PREFIX))
		{
			Execute(Id, Script, /*bLog*/ false);   // the executor's own bookkeeping: silent, no frame spent
			return true;
		}

		FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("job %s start: %s"), *Id, *Summarize(Script)));
		FAgentBridgeMonitor::SetStatus(FString::Printf(TEXT("running %s since %s%s: %s"), *Id,
			*FDateTime::Now().ToString(TEXT("%H:%M:%S")),
			QueuedBehind > 0 ? *FString::Printf(TEXT(" (%d more queued)"), QueuedBehind) : TEXT(""),
			*Summarize(Script)));
		const bool bWatched = FAgentBridgeMonitor::IsOpen() &&
			FSlateApplication::IsInitialized() && FSlateApplication::Get().IsActive();
		if (bWatched)
		{
			ArmedId = Id;            // give Slate this frame to paint the line; execute next frame
			ArmedScript = Script;
			return true;
		}
		Execute(Id, Script, /*bLog*/ true);   // nobody is watching (tab closed or editor in the background): no frame spent
		return true;
	}

	// Runs one job on the game thread and files its result (lock NOT held while the script runs).
	void Execute(const FString& Id, const FString& Script, bool bLog)
	{
		const double T0 = FPlatformTime::Seconds();
		bExecuting = true;
		const FString ResultJson = ExecuteScript(Script, bLog);   // may take long, may open a dialog
		bExecuting = false;

		bool bSuccess = false;
		int32 Queued = 0;
		{
			FScopeLock Lock(&JobLock);
			if (FBridgeJob* Job = Jobs.Find(Id))
			{
				Job->ResultJson = ResultJson;
				Job->State = EBridgeJobState::Done;
				Job->FinishedAt = FPlatformTime::Seconds();
				Job->Script.Empty();
				bSuccess = ResultJson.Contains(TEXT("\"success\":true"));
			}
			Queued = Pending.Num();
		}
		if (!bLog) return;
		FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("job %s %s"), *Id, bSuccess ? TEXT("done") : TEXT("FAILED (see Output Log)")));
		FAgentBridgeMonitor::SetStatus(FString::Printf(TEXT("%s. last job %s %s in %.1f s"),
			Queued > 0 ? *FString::Printf(TEXT("%d queued"), Queued) : TEXT("idle"),
			*Id, bSuccess ? TEXT("done") : TEXT("FAILED"), FPlatformTime::Seconds() - T0));
	}

	// The user's answer, from a Monitor button or the answer op (game thread):
	// record it, act on it, then resolve it where it is shown (the run card
	// turns its buttons into "Kept" / "Undone: ...", the banner clears).
	// "Undo ..." on a question that carries an undo target undoes exactly the
	// transactions above the marker; a marker that is gone (history reset or
	// trimmed) undoes nothing and says so.
	// Every half second: an open Keep / Undo all whose undo stack has moved since the
	// buttons appeared is answered Keep by the plugin itself (decision, 2026-09-09).
	double LastHistoryCheck = 0.0;
	void AutoKeepIfHistoryMoved()
	{
		const double Now = FPlatformTime::Seconds();
		if (Now - LastHistoryCheck < 0.5) return;
		LastHistoryCheck = Now;
		{
			FScopeLock Lock(&JobLock);
			bool bAnyWatched = false;
			for (const auto& It : Questions)
			{
				const FBridgeQuestion& Q = It.Value;
				if (Q.bWatchHistory && Q.Answer.IsEmpty() && !Q.bDeciding) { bAnyWatched = true; break; }
			}
			if (!bAnyWatched) return;
		}
		const FString Top = UAgentBridgeBPLibrary::GetLastTransactionId();   // engine read outside the lock
		TArray<FString> Moved;
		{
			FScopeLock Lock(&JobLock);
			for (const auto& It : Questions)
			{
				const FBridgeQuestion& Q = It.Value;
				if (Q.bWatchHistory && Q.Answer.IsEmpty() && !Q.bDeciding && Q.TopAtAsk != Top) Moved.Add(Q.Id);
			}
		}
		for (const FString& QId : Moved)
		{
			Decide(QId, TEXT("Keep"), TEXT("Kept automatically: the level changed after this job"));
		}
	}

	void Decide(const FString& QId, const FString& InAnswer, const FString& AutoOutcome = FString())
	{
		FString Answer = InAnswer;
		FString Auto = AutoOutcome;
		bool bUndo = false;
		bool bWatchHistory = false;
		FString Marker, TopAtAsk;
		{
			FScopeLock Lock(&JobLock);
			FBridgeQuestion* Q = Questions.Find(QId);
			if (!Q || !Q->Answer.IsEmpty() || Q->bDeciding) return;   // unknown, answered, or being acted on
			Q->bDeciding = true;
			bUndo = Q->bHasUndoTarget && Answer.StartsWith(TEXT("Undo"));
			Marker = Q->UndoToMarker;
			bWatchHistory = Q->bWatchHistory;
			TopAtAsk = Q->TopAtAsk;
		}
		// m4 (2026-09-10): AutoKeepIfHistoryMoved polls every 0.5 s, so a click can
		// land after the user's own edit but before the poll noticed it. Re-check
		// the stack top at click time: if it moved, this "Undo all" would undo the
		// user's transaction, so it becomes the automatic Keep instead.
		if (bUndo && bWatchHistory)
		{
			const FString TopNow = UAgentBridgeBPLibrary::GetLastTransactionId();   // engine read, game thread, no lock held
			if (TopNow != TopAtAsk)
			{
				bUndo = false;
				Answer = TEXT("Keep");
				Auto = TEXT("Kept automatically: the level changed after this job");
			}
		}
		// The answer is published together with its outcome, below: a status poll
		// must never see "answered" before the undo has been done (seen 2026-09-09
		// as an empty outcome in test_jobs part 8).
		FString Outcome;
		if (bUndo)
		{
			const int32 N = UAgentBridgeBPLibrary::CountTransactionsAbove(Marker);
			if (N < 0)
			{
				Outcome = TEXT("undo refused: the undo history was reset or trimmed since the run started");
			}
			else
			{
				int32 Done = 0;
				for (; Done < N; ++Done)
				{
					if (!GEditor || !GEditor->UndoTransaction()) break;
				}
				Outcome = FString::Printf(TEXT("undid %d of %d transaction(s)"), Done, N);
			}
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("%s: %s"), *QId, *Outcome));
		}
		else if (!Auto.IsEmpty())
		{
			Outcome = Auto;
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("%s: %s"), *QId, *Outcome));
		}
		{
			FScopeLock Lock(&JobLock);
			if (FBridgeQuestion* Q = Questions.Find(QId))
			{
				Q->Answer = Answer;
				Q->AnsweredAt = FPlatformTime::Seconds();
				Q->Outcome = Outcome;
				Q->bDeciding = false;
			}
		}
		FAgentBridgeMonitor::ResolveQuestion(QId, Answer, Outcome);
	}

	// Monitor button clicked (game thread)
	void OnDecision(const FString& QId, const FString& Answer)
	{
		Decide(QId, Answer);
	}

	// ================= game thread: the built-in agent (chat pane) =================
	// The mirror for the "chat_state" op (game thread writes under JobLock).
	void MirrorChat(const TCHAR* Role, const FString& Text)
	{
		FScopeLock Lock(&JobLock);
		ChatMirror.Add(FString(Role) + TEXT(": ") + Text);
		if (ChatMirror.Num() > 50) ChatMirror.RemoveAt(0, ChatMirror.Num() - 50);
	}
	void SetChatState(bool bLive, bool bPending)
	{
		FScopeLock Lock(&JobLock);
		bChatLive = bLive;
		bChatPending = bPending;
	}
	void MirrorClear()
	{
		FScopeLock Lock(&JobLock);
		ChatMirror.Reset();
		bChatPending = false;
	}

	// The Monitor has already put the user's message in the transcript and set the
	// "working" row. The first message of a chat starts the process; every message
	// is one {"text": ...} line on its stdin.
	void OnChatSend(const FString& Text)
	{
		if (!FAgentBridgeMonitor::IsBuiltInMode()) return;   // External: the user's own agent answers elsewhere
		if (Agent.IsStopping())
		{
			// "New chat" a moment ago and the old process has not exited yet. Its
			// stdin is closed, so it cannot take this message: end it now and start fresh.
			Agent.Kill();
			FAgentBridgeMonitor::SetSessionLive(false);
			FAgentBridgeMonitor::AppendActivity(TEXT("previous agent process ended (it was still shutting down when the next chat began)"));
		}
		if (!Agent.IsRunning())
		{
			const FString Python = UAgentBridgeSettings::ResolvedPython();
			const FString Script = UAgentBridgeSettings::ResolvedScript();
			const FString WorkDir = UAgentBridgeSettings::ResolvedWorkingDir();
			const FString Model = FAgentBridgeMonitor::CurrentModel();
			FString Error;
			if (!Agent.Start(Python, Script, WorkDir, Model, Error))
			{
				FAgentBridgeMonitor::SetReplyPending(false);
				FAgentBridgeMonitor::AppendChat(EAgentChatRole::Error, FString::Printf(
					TEXT("Could not start the built-in agent: %s\nPython: %s\nScript: %s\nWorking directory: %s\nCheck Project Settings > Plugins > Agent Bridge."),
					*Error, *Python, *Script, *WorkDir));
				UE_LOG(LogAgentBridge, Warning, TEXT("built-in agent could not start: %s"), *Error);
				return;
			}
			FAgentBridgeMonitor::SetSessionLive(true);
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("built-in agent started (model %s): %s"), *Model, *Script));
			UE_LOG(LogAgentBridge, Log, TEXT("built-in agent started: \"%s\" %s (model %s)"), *Python, *Script, *Model);
		}
		if (!Agent.Send(Text))
		{
			FAgentBridgeMonitor::SetReplyPending(false);
			FAgentBridgeMonitor::AppendChat(EAgentChatRole::Error, TEXT("The message could not be handed to the agent process."));
			MirrorChat(TEXT("error"), TEXT("The message could not be handed to the agent process."));
			SetChatState(Agent.IsRunning(), false);
			return;
		}
		FAgentBridgeMonitor::SetReplyPending(true);
		MirrorChat(TEXT("user"), Text);
		SetChatState(true, true);
	}

	// "New chat": the transcript is already cleared by the Monitor. End the session
	// gracefully; the next message starts a new one (never here).
	void OnNewChat()
	{
		MirrorClear();
		if (Agent.IsRunning() && !Agent.IsStopping())
		{
			Agent.RequestStop();
			FAgentBridgeMonitor::AppendActivity(TEXT("chat ended: the agent process was asked to exit"));
		}
	}

	// The agent mode control (or the same setting edited in Project Settings).
	void OnModeChanged(bool bBuiltIn)
	{
		UAgentBridgeSettings* Settings = UAgentBridgeSettings::GetMutable();
		if (Settings->bBuiltInAgent != bBuiltIn)
		{
			Settings->bBuiltInAgent = bBuiltIn;
			Settings->SaveConfig();
		}
		if (!bBuiltIn && Agent.IsRunning() && !Agent.IsStopping())
		{
			Agent.RequestStop();
			FAgentBridgeMonitor::AppendActivity(TEXT("agent mode: external; the built-in agent process was asked to exit"));
		}
	}

	// The model picker: remembered for the next editor session.
	void OnModelChanged(const FString& Model)
	{
		UAgentBridgeSettings* Settings = UAgentBridgeSettings::GetMutable();
		if (Settings->DefaultModel != Model)
		{
			Settings->DefaultModel = Model;
			Settings->SaveConfig();
		}
	}

	// Every frame: what the child wrote, and whether it is gone.
	// ---- the catalog: scanned in the editor, indexed by the agent-side Python ----

	static FString CatalogDir()
	{
		return FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir()) / TEXT("AgentBridge") / TEXT("catalog");
	}

	// The row's text from what is on disk. Called at start-up, after every
	// prepare, and never while one runs (the run sets its own text).
	void RefreshCatalogState()
	{
		const FString Dir = CatalogDir();
		const FString Index = Dir / TEXT("index.json");
		if (!FPaths::FileExists(Index))
		{
			FAgentBridgeMonitor::SetCatalogState(TEXT("Catalog: not prepared for this project"), false, false);
			return;
		}
		const bool bRecords = FPaths::FileExists(Dir / TEXT("retrieval") / TEXT("records.jsonl"));
		const bool bEmbeddings = FPaths::FileExists(Dir / TEXT("retrieval") / TEXT("embeddings.npy"));
		const FDateTime Stamp = IFileManager::Get().GetTimeStamp(*Index);
		// One line on the row; the facts go to the activity log where they can be read when wanted.
		FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("catalog: scanned %s, retrieval index %s, embeddings %s (%s)"),
			*Stamp.ToString(TEXT("%Y-%m-%d %H:%M")), bRecords ? TEXT("yes") : TEXT("no"),
			bEmbeddings ? TEXT("yes") : TEXT("no, BM25 only"), *Dir));
		if (!bRecords)
		{
			FAgentBridgeMonitor::SetCatalogState(IndexerSummary.IsEmpty()
				? TEXT("Catalog: scanned, retrieval index missing")
				: TEXT("Catalog: index build failed (see Details)"), false, false);
			return;
		}
		FAgentBridgeMonitor::SetCatalogState(TEXT("Catalog: ready"), true, false);
	}

	// "Prepare catalog" / "Rescan catalog": scan on the game thread (the editor
	// pauses a few seconds), then build the retrieval index in a child process
	// with the agent-side Python, exactly what the agent's own first call would
	// otherwise do at the worst moment.
	void OnPrepareCatalog()
	{
		if (Indexer.IsRunning() || bExecuting || !ArmedId.IsEmpty())
		{
			FAgentBridgeMonitor::AppendActivity(TEXT("catalog: busy, try again in a moment"));
			return;
		}
		IndexerSummary.Reset();
		FAgentBridgeMonitor::SetCatalogState(TEXT("Catalog: scanning"), false, true);
		FAgentBridgeMonitor::AppendActivity(TEXT("catalog: scan started (agent_bridge_scan.run)"));
		bExecuting = true;
		const FString Out = ExecuteScript(TEXT("import agent_bridge_scan\nprint('CATALOG ' + agent_bridge_scan.run())\n"), /*bLog*/ false);
		bExecuting = false;
		TSharedPtr<FJsonObject> Json;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Out);
		const bool bOk = FJsonSerializer::Deserialize(Reader, Json) && Json.IsValid() && Json->GetBoolField(TEXT("success"));
		if (!bOk)
		{
			FString Err;
			if (Json.IsValid()) Json->TryGetStringField(TEXT("error"), Err);
			FAgentBridgeMonitor::SetCatalogState(TEXT("Catalog: scan failed (see Details)"), false, false);
			FAgentBridgeMonitor::AppendActivity(TEXT("catalog: scan failed: ") + Err.Left(300));
			UE_LOG(LogAgentBridge, Warning, TEXT("catalog scan failed: %s"), *Err);
			return;
		}
		FAgentBridgeMonitor::AppendActivity(TEXT("catalog: scan done -> ") + CatalogDir());

		const FString Python = UAgentBridgeSettings::ResolvedPython();
		const FString Script = UAgentBridgeSettings::ResolvedIndexScript();
		const FString WorkDir = FPaths::GetPath(Script);
		FString ScriptPath = Script, Dir = CatalogDir();
		FPaths::MakePlatformFilename(ScriptPath);
		FPaths::MakePlatformFilename(Dir);
		FString Error;
		FAgentBridgeMonitor::SetCatalogState(TEXT("Catalog: building the retrieval index"), false, true);
		if (!Indexer.StartCommand(Python, FString::Printf(TEXT("-X utf8 -u \"%s\" build-index \"%s\""), *ScriptPath, *Dir), WorkDir, Error))
		{
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("catalog: index build could not start: %s (Python %s, script %s). Run setup.ps1 in the repository, or set the paths in Project Settings > Plugins > Agent Bridge."), *Error, *Python, *Script));
			UE_LOG(LogAgentBridge, Warning, TEXT("catalog index build could not start: %s"), *Error);
			RefreshCatalogState();
			return;
		}
		FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("catalog: index build started: \"%s\" %s build-index"), *Python, *Script));
	}

	void PollIndexer()
	{
		if (!Indexer.IsRunning()) return;
		TArray<FString> Lines;
		int32 ExitCode = 0;
		const bool bExited = Indexer.Poll(Lines, ExitCode);
		for (const FString& Raw : Lines)
		{
			// the encoder prints its progress with carriage returns: keep the last piece of such a line
			FString Line = Raw;
			int32 Cr = INDEX_NONE;
			if (Line.FindLastChar(TEXT('\r'), Cr)) Line = Line.Mid(Cr + 1);
			Line.TrimStartAndEndInline();
			if (Line.IsEmpty()) continue;
			FAgentBridgeMonitor::AppendActivity(TEXT("catalog: ") + Line);
			if (Line.StartsWith(TEXT("catalog index ready"))) IndexerSummary = Line;
		}
		if (bExited)
		{
			if (ExitCode != 0)
			{
				IndexerSummary = FString::Printf(TEXT("index build failed (exit code %d)"), ExitCode);
				UE_LOG(LogAgentBridge, Warning, TEXT("catalog index build exited with code %d"), ExitCode);
			}
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("catalog: index build exited (code %d)"), ExitCode));
			RefreshCatalogState();
		}
	}

	void PollAgent()
	{
		if (!Agent.IsRunning()) return;
		const bool bStopWasRequested = Agent.IsStopping();   // read before Poll: an exit resets it
		TArray<FString> Lines;
		int32 ExitCode = 0;
		const bool bExited = Agent.Poll(Lines, ExitCode);
		for (const FString& Line : Lines)
		{
			HandleAgentLine(Line);
		}
		if (bExited)
		{
			FAgentBridgeMonitor::SetReplyPending(false);
			FAgentBridgeMonitor::AppendChat(EAgentChatRole::System, bStopWasRequested
				? FString(TEXT("Session ended"))
				: FString::Printf(TEXT("The agent process exited unexpectedly (code %d)"), ExitCode));
			FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("built-in agent exited (code %d)"), ExitCode));
			FAgentBridgeMonitor::SetSessionLive(false);
			MirrorChat(TEXT("system"), bStopWasRequested
				? FString(TEXT("Session ended"))
				: FString::Printf(TEXT("The agent process exited unexpectedly (code %d)"), ExitCode));
			SetChatState(false, false);
		}
	}

	// One stdout line: a protocol event when it is a JSON object with "kind",
	// otherwise a step-log line for the activity log.
	void HandleAgentLine(const FString& Line)
	{
		if (Line.TrimStartAndEnd().IsEmpty()) return;   // blank lines carry nothing
		if (Line.StartsWith(TEXT("{")))
		{
			TSharedPtr<FJsonObject> Json;
			const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Line);
			FString Kind;
			if (FJsonSerializer::Deserialize(Reader, Json) && Json.IsValid() && Json->TryGetStringField(TEXT("kind"), Kind))
			{
				FString Text;
				Json->TryGetStringField(TEXT("text"), Text);
				if (Kind == TEXT("ready"))
				{
					FString Session, Model;
					Json->TryGetStringField(TEXT("session"), Session);
					Json->TryGetStringField(TEXT("model"), Model);
					FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("agent session %s started (model %s)"), *Session, *Model));
					return;
				}
				if (Kind == TEXT("reply"))
				{
					FAgentBridgeMonitor::SetReplyPending(false);
					FAgentBridgeMonitor::AppendChat(EAgentChatRole::Agent, Text);
					MirrorChat(TEXT("agent"), Text);
					SetChatState(Agent.IsRunning(), false);
					return;
				}
				if (Kind == TEXT("error"))
				{
					FAgentBridgeMonitor::SetReplyPending(false);
					FAgentBridgeMonitor::AppendChat(EAgentChatRole::Error, Text);
					MirrorChat(TEXT("error"), Text);
					SetChatState(Agent.IsRunning(), false);
					return;
				}
				if (Kind == TEXT("bye"))
				{
					return;   // the exit itself is reported by PollAgent
				}
				// unknown kind: shown as a log line below, never lost
			}
		}
		FAgentBridgeMonitor::AppendActivity(TEXT("agent: ") + Line);
	}

	void PruneFinishedJobs()
	{
		const double Now = FPlatformTime::Seconds();
		FScopeLock Lock(&JobLock);
		for (auto It = Jobs.CreateIterator(); It; ++It)
		{
			if (It->Value.State == EBridgeJobState::Done && Now - It->Value.FinishedAt > JOB_RETENTION_SECONDS)
			{
				It.RemoveCurrent();
			}
		}
		for (auto It = Questions.CreateIterator(); It; ++It)
		{
			if (!It->Value.Answer.IsEmpty() && Now - It->Value.AnsweredAt > JOB_RETENTION_SECONDS)
			{
				It.RemoveCurrent();
			}
		}
	}

	// Slate ticks inside a modal window's loop, so this runs even while the game
	// thread is stuck in a script that opened a dialog.
	void OnSlateTick(float DeltaTime)
	{
		const TSharedPtr<SWindow> Modal = FSlateApplication::Get().GetActiveModalWindow();
		const bool bModal = Modal.IsValid();
		ModalOpen.store(bModal);
		SlowTaskOpen.store(bModal && GIsSlowTask);   // a progress window, not a dialog waiting for a click
		if (bModal)
		{
			const FString Title = Modal->GetTitle().ToString();
			FString Requested;
			{
				FScopeLock Lock(&ModalLock);
				ModalTitle = Title;
				Requested = DismissModalTitle;
			}
			// Unattended runs (the eval) cannot click: the "dismiss_modal" op asks for
			// the active modal window to be closed. Slate ticks inside the modal loop,
			// so this runs on the game thread while the script that opened the dialog
			// is still waiting for it; destroying the window returns the dialog's
			// default answer (a message box closes, a save prompt cancels). The request
			// names the window it saw: a different window (the first one closed by
			// itself or by a click in between) is left alone and the request is dropped,
			// so a stale request can never close an unrelated dialog later.
			if (DismissModalRequested.exchange(false))
			{
				if (Title == Requested)
				{
					FAgentBridgeMonitor::AppendActivity(FString::Printf(TEXT("modal window '%s' dismissed by request"), *Title));
					UE_LOG(LogAgentBridge, Warning, TEXT("modal window '%s' dismissed by the dismiss_modal op"), *Title);
					Modal->RequestDestroyWindow();
				}
				else
				{
					UE_LOG(LogAgentBridge, Warning, TEXT("dismiss_modal request for '%s' dropped: the active modal window is '%s'"), *Requested, *Title);
				}
			}
		}
		else
		{
			DismissModalRequested.store(false);   // the window the request was for is gone: nothing to close
		}
	}

	// ================= v1 path (game thread) =================
	FString HandleLegacyRequest(const FString& RequestLine)
	{
		FString Script;
		TSharedPtr<FJsonObject> Json;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(RequestLine);
		if (!FJsonSerializer::Deserialize(Reader, Json) || !Json.IsValid() ||
		    !Json->TryGetStringField(TEXT("script"), Script))
		{
			return ErrorLine(TEXT("bad request: expected one-line JSON {\"script\": \"...\"} or {\"op\": ...}"));
		}
		if (bExecuting || !ArmedId.IsEmpty())
		{
			return ErrorLine(TEXT("busy: a job is executing or about to execute on the game thread; use the job protocol (op submit/status/result)"));
		}
		bExecuting = true;
		const FString Out = ExecuteScript(Script, /*bLog*/ true);
		bExecuting = false;
		return Out;
	}

	// ================= execution (game thread), shared by both paths =================
	static FString ExecuteScript(const FString& Script, bool bLog)
	{
		FString Error;
		bool bOk = false;
		TArray<TSharedPtr<FJsonValue>> OutputLines;

		if (IPythonScriptPlugin* Py = IPythonScriptPlugin::Get())
		{
			if (bLog) FAgentBridgeMonitor::AppendActivity(TEXT("exec: ") + Summarize(Script));

			FPythonCommandEx Cmd;
			Cmd.Command = Script;
			// ExecuteFile mode = treat the whole string as a script file
			// (multi-line / import / def all work)
			Cmd.ExecutionMode = EPythonCommandExecutionMode::ExecuteFile;
			bOk = Py->ExecPythonCommandEx(Cmd);

			// Collect all output produced during execution (prints and errors)
			for (const FPythonLogOutputEntry& Entry : Cmd.LogOutput)
			{
				OutputLines.Add(MakeShared<FJsonValueString>(Entry.Output));
				if (Entry.Type == EPythonLogOutputType::Error)
				{
					Error += Entry.Output + TEXT("\n");
				}
			}
			// Some hard failures (e.g. get_editor_property on an unexposed
			// property) abort the script WITHOUT emitting an Error log entry.
			// CommandResult carries the interpreter's own failure text -- use
			// it as a fallback so the agent never gets a blank error.
			if (!bOk && Error.IsEmpty())
			{
				Error = Cmd.CommandResult.IsEmpty()
					? TEXT("script failed with no captured traceback (hard abort; "
					       "common cause: accessing an unexposed property)")
					: Cmd.CommandResult;
			}
			if (bLog) FAgentBridgeMonitor::AppendActivity(
				Error.IsEmpty() ? TEXT("  -> ok") : TEXT("  -> ERROR (see Output Log)"));
		}
		else
		{
			Error = TEXT("PythonScriptPlugin not available");
		}

		const TSharedRef<FJsonObject> Resp = MakeShared<FJsonObject>();
		Resp->SetBoolField(TEXT("success"), bOk);
		Resp->SetArrayField(TEXT("output"), OutputLines);
		Resp->SetStringField(TEXT("error"), Error);
		return ToJsonLine(Resp);
	}

	// ================= helpers =================
	// First meaningful line of a script, for the Monitor's ACTIVITY pane.
	static FString Summarize(const FString& Script)
	{
		FString Summary = Script;
		int32 NL;
		// An agent script arrives wrapped by the executor (D1, 2026-09-10): the
		// original source sits in the wrapper as a Python repr on the
		// "_agentbridge_src = " line. Summarize that source, not the wrapper.
		if (Summary.StartsWith(TEXT("# agentbridge:isolated")))
		{
			static const FString SrcLine(TEXT("_agentbridge_src = "));
			const int32 At = Summary.Find(SrcLine);
			if (At != INDEX_NONE)
			{
				FString Src = Summary.Mid(At + SrcLine.Len());
				int32 EndNL;
				if (Src.FindChar(TEXT('\n'), EndNL)) Src = Src.Left(EndNL);
				if (Src.Len() >= 2) Src = Src.Mid(1, Src.Len() - 2);   // drop the repr's quotes
				Src.ReplaceInline(TEXT("\\n"), TEXT("\n"));
				Src.ReplaceInline(TEXT("\\'"), TEXT("'"));
				Src.ReplaceInline(TEXT("\\\""), TEXT("\""));
				Summary = Src;
			}
		}
		while (Summary.StartsWith(TEXT("\"\"\"")) || Summary.StartsWith(TEXT("#")) ||
		       Summary.StartsWith(TEXT("import")) || Summary.StartsWith(TEXT("from")))
		{
			if (!Summary.FindChar(TEXT('\n'), NL)) break;
			Summary = Summary.Mid(NL + 1).TrimStart();
		}
		if (Summary.FindChar(TEXT('\n'), NL)) Summary = Summary.Left(NL);
		return Summary.Left(140);
	}

	static FString ToJsonLine(const TSharedRef<FJsonObject>& Obj)
	{
		FString Out;
		const TSharedRef<TJsonWriter<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>> Writer =
			TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Out);
		FJsonSerializer::Serialize(Obj, Writer);
		return Out;
	}

	static FString ErrorLine(const FString& Message)
	{
		const TSharedRef<FJsonObject> Resp = MakeShared<FJsonObject>();
		Resp->SetBoolField(TEXT("success"), false);
		Resp->SetArrayField(TEXT("output"), {});
		Resp->SetStringField(TEXT("error"), Message);
		return ToJsonLine(Resp);
	}

	// ---- Read from the socket until the first '\n' (background thread) ----
	// Returns early at module shutdown (the request is then empty and refused).
	FString ReadLine(FSocket* Socket) const
	{
		TArray<uint8> Bytes;
		uint8 Buf[4096];
		// Wait at most 30 s; returns as soon as the line arrives
		const double Deadline = FPlatformTime::Seconds() + 30.0;
		while (FPlatformTime::Seconds() < Deadline && !bShuttingDown.load())
		{
			if (!Socket->Wait(ESocketWaitConditions::WaitForRead, FTimespan::FromMilliseconds(100)))
			{
				continue; // No data yet, keep waiting
			}
			int32 Read = 0;
			if (!Socket->Recv(Buf, sizeof(Buf), Read) || Read <= 0)
			{
				break; // Peer disconnected
			}
			Bytes.Append(Buf, Read);
			if (Bytes.Contains((uint8)'\n'))
			{
				break; // Full line received
			}
		}
		Bytes.Add(0); // C-string terminator
		return FString(UTF8_TO_TCHAR(reinterpret_cast<const char*>(Bytes.GetData())));
	}

	// ---- Send the full string (may take multiple Send calls; any thread) ----
	static void SendAll(FSocket* Socket, const FString& Text)
	{
		FTCHARToUTF8 Utf8(*Text);
		const uint8* Data = reinterpret_cast<const uint8*>(Utf8.Get());
		int32 Total = Utf8.Length();
		int32 Offset = 0;
		while (Offset < Total)
		{
			int32 Sent = 0;
			if (!Socket->Send(Data + Offset, Total - Offset, Sent) || Sent <= 0)
			{
				break;
			}
			Offset += Sent;
		}
	}
};

IMPLEMENT_MODULE(FAgentBridgeModule, AgentBridge)
