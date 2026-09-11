// Agent Bridge Monitor -- an in-editor window ("Window > Agent Bridge Monitor")
// that makes agent activity visible to the user, and since 0.4 is the user's
// whole workplace: they talk to the agent here and never need a terminal.
//   - SESSION DOT (0.4): a green dot and "Agent session: active (s-...)" when
//     at least one agent presence connection ("attach") is open, a grey dot
//     and "Agent session: none" otherwise. Presence is the connection, not
//     the process: the built-in agent lights the dot with its first job and
//     the dot goes off when it exits; an external agent lights it exactly
//     the same way.
//   - STATUS line: what the bridge is doing right now ("idle", "running
//     j-0007 since 22:41:03: <first line of the script>", "last job done in
//     3.2 s"). The editor does not repaint while a script runs on the game
//     thread, so the module sets the line one frame BEFORE running the job;
//     a live counter is impossible by construction. A "Clear" button next to
//     it empties the run history and the activity log; it is disabled while a
//     run is in progress so the user cannot lose sight of live work.
//   - DECISION banner: when the agent needs the user's choice OUTSIDE a run
//     (test scripts, ad-hoc questions), the question and one button per
//     option appear here; the click is delivered to the bridge module
//     (OnDecision), which records it, acts on it and lets the agent read it
//     through the job protocol. The user never has to go back to the agent's
//     chat. More than one option = a decision (amber); a single "Dismiss"
//     button = a NOTICE (neutral, a summary with nothing to undo).
//   - RUN CARDS (2026-09-09): one card per run of the agent (one user
//     instruction), newest on top, at most 30 kept, pushed by the executor
//     through the "run" op. A card shows the run's title in bold (tooltip =
//     the full instruction), "running since HH:MM:SS" or "Run finished in
//     14 s", one row per step ("1." index, status icon, label, "not started /
//     in progress (attempt N) / finished / failed / skipped"), an optional
//     summary, and -- when the executor attached its end-of-run question to
//     the card ("ask" with "run") -- the Keep / Undo all buttons inside the
//     card. After the click the same row reads "Kept" or "Undone: <what the
//     plugin did>", so the history of decisions stays readable. Status icons:
//     grey dot = pending or skipped, spinner = in progress, green check =
//     done, yellow = waiting for user, red X = failed. The agent posts
//     user-facing project operations ONLY -- content rules live in
//     skills/conventions/monitor.md. The old flat task door (SetTasksJson)
//     still works: it fills the steps of the newest running card.
//   - CHAT PANE (0.4): below the run cards, split from them by a draggable
//     divider. A header row holds the AGENT MODE control ("Built-in agent" /
//     "External agent"), the MODEL picker and a "New chat" button; under it
//     the transcript (the user's messages right-aligned in blue, the agent's
//     replies in neutral boxes whose text can be selected and copied, error
//     lines in red, system lines in grey, and a spinner with "working" while
//     a reply is pending); at the bottom a multi-line input (Enter sends,
//     Shift+Enter inserts a newline) and a Send button. In Built-in mode the
//     first message of a chat starts a session: the module spawns the agent
//     loop as a child process and pipes the message to it (see the pipe
//     protocol in AgentBridgeModule.cpp); every reply comes back into the
//     transcript. "New chat" ends the session (the process is asked to exit)
//     and clears the transcript; the next message starts a new session. The
//     model picker applies to the next session and is disabled while one is
//     live. In External mode the input, Send, New chat and the picker are
//     disabled and the transcript stays visible; the user's own agent talks
//     to the bridge directly. Mode and last model persist in the editor
//     settings (Project Settings > Plugins > Agent Bridge). The transcript
//     keeps the last 200 messages.
//   - ACTIVITY pane: every bridge request auto-logged (timestamped), plus
//     explicit progress messages from the agent, plus the built-in agent's
//     own step log ("agent: ...").
// Purpose: the user should never have to wonder "what is the agent doing
// right now" or discover edits after the fact.
//
// Threading: every function that touches Slate is game-thread only, as
// everywhere in the editor. ParseRunJson is the one exception -- pure parsing
// with no engine access -- so the module can validate a request on its
// background thread and reply at once.

#pragma once

#include "CoreMinimal.h"
#include "Delegates/Delegate.h"

class STextBlock;
class SVerticalBox;
class SScrollBox;
class SDockTab;
class FSpawnTabArgs;
class FJsonObject;
class SMultiLineEditableTextBox;
template <typename OptionType> class SComboBox;

// One step of a run (one row of a card).
struct FAgentBridgeStep
{
	FString Label;
	FString Status;     // pending | active | done | failed | skipped | waiting (a handover) |
	                    // interrupted (the agent's connection dropped while the step was active)
	int32 Attempt = 1;  // shown as "(attempt N)" while active and N > 1
};

// One run of the agent = one card. The executor owns the data fields; the
// question fields are filled by the "ask" op and the user's click.
struct FAgentBridgeRun
{
	FString Id;                 // "r-..." from the executor, or "local-N" for cards made by the old task door
	FString Title;              // bold header (empty -> first 60 chars of Label, or "Untitled")
	FString Label;              // the full instruction; tooltip of the title
	FString State;              // running | finished
	double DurationS = 0.0;     // valid once finished
	FString Started;            // "HH:MM:SS", shown while running
	TArray<FAgentBridgeStep> Steps;
	FString Summary;            // optional text under the steps; may contain newlines
	bool bDetailsOpen = false;  // a finished card shows its summary under a "Details" toggle, collapsed by
	                            // default (2026-09-11: a big job's summary ran to many lines); the user's
	                            // choice survives the card rebuilds that follow a click or an update
	// A card made by SetTasksJson has no executor to finish it: it counts as
	// finished once every step is terminal, otherwise "Clear" would stay
	// disabled forever.
	bool bLegacy = false;
	FDateTime CreatedAt;        // legacy cards: duration is measured from here
	FString Session;            // the agent session that owns the card ("attach" op); when that
	                            // connection drops, the module finishes the session's live cards

	// Question attached to this card (usually the end-of-run Keep / Undo all)
	FString QuestionId;         // empty = no question on this card
	FString QuestionText;
	TArray<FString> QuestionOptions;
	FString Answer;             // empty until the user clicked
	FString Outcome;            // what the plugin did on the answer ("undid 3 of 3 transaction(s)")
};

// Who wrote a line of the chat transcript.
enum class EAgentChatRole : uint8
{
	User,     // typed in the input box; right-aligned, blue
	Agent,    // the agent's reply; neutral box, selectable text
	Error,    // the agent raised, or the process could not start; red
	System    // the plugin's own notes ("Session ended"); grey
};

// One line of the chat transcript.
struct FAgentBridgeChatMessage
{
	EAgentChatRole Role = EAgentChatRole::System;
	FString Text;
};

// Fired on the game thread when the user clicks an option of the pending question.
DECLARE_DELEGATE_TwoParams(FAgentBridgeDecision, const FString& /*QuestionId*/, const FString& /*Answer*/);
// Chat pane events, all on the game thread, bound by the bridge module.
DECLARE_DELEGATE_OneParam(FAgentBridgeChatSend, const FString& /*Text*/);       // the user sent a message (already in the transcript)
DECLARE_DELEGATE(FAgentBridgeNewChat);                                           // "New chat" clicked (transcript already cleared)
DECLARE_DELEGATE_OneParam(FAgentBridgeModeChanged, bool /*bBuiltIn*/);           // the agent mode control changed
DECLARE_DELEGATE_OneParam(FAgentBridgeModelChanged, const FString& /*Model*/);   // the model picker changed
DECLARE_DELEGATE(FAgentBridgePrepareCatalog);                                    // "Prepare catalog" / "Rescan catalog" clicked

class FAgentBridgeMonitor
{
public:
	static void Register();
	static void Unregister();
	static void Show();                              // open/focus the tab
	static void AppendActivity(const FString& Line); // timestamped log line

	/**
	 * Old task door (MonitorSetTasks): accepts a JSON array
	 *   [{"label":"Organize /Game/Props", "status":"active"}, ...]
	 * and replaces the steps of the newest RUNNING card, creating a running
	 * "Untitled" card when there is none. Unknown/missing status renders as
	 * pending. Game thread.
	 */
	static void SetTasksJson(const FString& TasksJson);

	/**
	 * Parse the "run" object of the run op into a card (any thread: pure).
	 * Missing fields default: title from the label or "Untitled", state
	 * "running", attempt 1, status pending. False with OutError when there is
	 * no usable "id".
	 */
	static bool ParseRunJson(const TSharedRef<FJsonObject>& Obj, FAgentBridgeRun& OutRun, FString& OutError);

	/**
	 * Upsert one card by id (game thread). An unknown id inserts a new card
	 * on top and, when it is running, focuses the tab once; a known id
	 * replaces the card's data in place and keeps its question and outcome.
	 * The history is capped at 30 cards (oldest dropped).
	 */
	static void SetRun(const FAgentBridgeRun& Run);

	/**
	 * Every job must complete (decision, 2026-09-09). The agent's presence is
	 * one persistent TCP connection ("attach"); when it drops, the module
	 * calls this with the session id and every running or waiting card of that
	 * session is finished with Why in its summary. Game thread.
	 */
	static void FinishRunsOfSession(const FString& SessionId, const FString& Why);

	/**
	 * Attach a question to a card: its buttons appear inside the card instead
	 * of the top banner (game thread). Replaces a question already on the
	 * card. Returns false when the run id is unknown -- the caller then falls
	 * back to SetQuestion.
	 */
	static bool SetRunQuestion(const FString& RunId, const FString& QId, const FString& Text,
	                           const TArray<FString>& Options);

	/**
	 * The module recorded and acted on the answer to QId (game thread): a card
	 * holding the question now shows "Kept" or "Undone: <Outcome>" instead of
	 * its buttons; otherwise the top banner is cleared when it shows QId.
	 */
	static void ResolveQuestion(const FString& QId, const FString& Answer, const FString& Outcome);

	/** One line about what the bridge is doing right now (game thread). */
	static void SetStatus(const FString& Line);
	/** True while the Monitor tab exists; the module then spends one frame on painting the status line before a job runs. */
	static bool IsOpen();

	/**
	 * Show a question with one button per option in the top banner (game
	 * thread). Replaces any pending banner question. Title (optional) is the
	 * header; without it the header reads "The agent needs your decision".
	 * More than one option = a decision (amber); a single option = a notice
	 * (neutral), e.g. "Run finished" with a Dismiss button.
	 */
	static void SetQuestion(const FString& Id, const FString& Text, const TArray<FString>& Options,
	                        const FString& Title = FString());
	/** Remove the question banner (game thread). With OnlyIfId, only when that question is the one shown. */
	static void ClearQuestion(const FString& OnlyIfId = FString());
	/** Bound by the bridge module; receives the clicked option. */
	static FAgentBridgeDecision OnDecision;

	// ---- session dot (game thread) ----
	/**
	 * How many agent presence connections ("attach") are open and the id of
	 * the newest. Count > 0 = green dot, "Agent session: active (s-...)";
	 * 0 = grey dot, "Agent session: none". Posted by the module on every change.
	 */
	static void SetPresence(int32 Count, const FString& NewestSession);

	/**
	 * The catalog row above the cards: a dot (green = ready, grey = not) or a
	 * spinner while busy, one short line ("Catalog: ready", "Catalog: not
	 * prepared for this project", "Catalog: scanning", "Catalog: building the
	 * retrieval index") and the Prepare / Rescan button, disabled while a scan
	 * or index build runs. The facts (scan date, index, embeddings) go to the
	 * activity log. Posted by the module.
	 */
	static void SetCatalogState(const FString& Text, bool bReady, bool bBusy);

	// ---- chat pane (game thread) ----
	/** Add one line to the transcript (capped at 200 lines, oldest dropped) and scroll to it. */
	static void AppendChat(EAgentChatRole Role, const FString& Text);
	/** Empty the transcript and drop the "working" row. */
	static void ClearChat();
	/**
	 * Whether a reply is expected from the agent: shows/hides the spinner row.
	 * Set by the pane on send; cleared by the module on reply, error or exit.
	 */
	static void SetReplyPending(bool bPending);
	/**
	 * A built-in session is live (the module started the agent process) or
	 * not (it exited). Locks the model picker while true. Independent of the
	 * session dot, which follows presence connections.
	 */
	static void SetSessionLive(bool bLive);
	/**
	 * The model picker's options and the selected one (the module calls this
	 * at startup from the settings, and again when they change). A Default
	 * that is not in the list is added to the front; an empty Default selects
	 * the first entry.
	 */
	static void SetModels(const TArray<FString>& Models, const FString& Default);
	/** The agent mode control's value; the initial value comes from the settings. */
	static void SetBuiltInMode(bool bBuiltIn);
	/** The model currently selected in the picker (used by the module to start a session). */
	static FString CurrentModel();
	/** True when the mode control says "Built-in agent". */
	static bool IsBuiltInMode();

	/** Bound by the bridge module. */
	static FAgentBridgeChatSend OnChatSend;
	static FAgentBridgeNewChat OnNewChat;
	static FAgentBridgeModeChanged OnModeChanged;
	static FAgentBridgeModelChanged OnModelChanged;
	static FAgentBridgePrepareCatalog OnPrepareCatalog;

private:
	static TSharedRef<SDockTab> SpawnTab(const FSpawnTabArgs& Args);
	static void RebuildRuns();
	static TSharedRef<class SWidget> MakeRunCard(const FAgentBridgeRun& Run, bool bNewest);
	static void RebuildQuestion();
	static TSharedRef<class SWidget> MakeStatusIcon(const FString& Status);
	static FString StepStatusText(const FAgentBridgeStep& Step);
	static bool AnyRunRunning();
	static void ClearRuns();     // the "Clear" button: all cards and the activity log
	static void FinishLegacyRunIfDone(FAgentBridgeRun& Run);

	// chat pane
	static TSharedRef<class SWidget> MakeChatPane();
	static TSharedRef<class SWidget> MakeChatRow(const FAgentBridgeChatMessage& Message);
	static TSharedRef<class SWidget> MakeInputBox();   // a fresh input widget (see ResetInput)
	/**
	 * Replace the input widget with a new one. Slate's editable text never tells
	 * a TSF input method (Microsoft Pinyin and other modern Windows IMEs) about
	 * the edits it makes itself (typing in English mode, Backspace, Shift+Enter),
	 * so the IME's picture of the text drifts; a later composition is then
	 * abandoned by the IME after OnStartComposition and the widget stays in
	 * "composing" for good: keys and mouse selection are ignored (measured
	 * 2026-09-10 with LogTextStoreACP Verbose). Nothing outside the widget can
	 * clear that flag, so "New chat" and a switch back to Built-in agent make a
	 * new widget; the IME compatibility mode (IMM) avoids the drift entirely.
	 */
	static void ResetInput();
	static void RebuildChat();
	static void SendFromInput();   // trim, ignore empty, append, clear the box, pending, OnChatSend
	static void NewChatClicked();  // ClearChat, then OnNewChat
	static TSharedPtr<FString> FindModelOption(const FString& Model);

	static FString ActivityText;
	static TWeakPtr<STextBlock> ActivityWidget;

	static TArray<FAgentBridgeRun> Runs;   // newest first
	static TWeakPtr<SVerticalBox> RunsBox;
	static uint32 NextLocalRunNumber;      // ids for cards made by SetTasksJson

	static FString QuestionId;
	static FString QuestionText;
	static FString QuestionTitle;   // empty = decision, else notice
	static TArray<FString> QuestionOptions;
	static TWeakPtr<SVerticalBox> QuestionBox;

	static FString StatusText;
	static TWeakPtr<STextBlock> StatusWidget;

	// session dot: the widgets read these through attribute lambdas
	static int32 PresenceCount;
	static FString PresenceSession;

	// catalog row (same pattern: attribute lambdas read the statics)
	static FString CatalogText;
	static bool bCatalogReady;
	static bool bCatalogBusy;

	// chat pane state (lives across tab close/open like everything else here)
	static TArray<FAgentBridgeChatMessage> Chat;
	static bool bChatPending;
	static bool bSessionLive;
	static bool bBuiltInMode;
	static TArray<TSharedPtr<FString>> ModelOptions;   // the combo's OptionsSource
	static FString ModelId;                             // selected model
	static TWeakPtr<SVerticalBox> ChatBox;
	static TWeakPtr<SScrollBox> ChatScroll;
	static TWeakPtr<SMultiLineEditableTextBox> ChatInput;
	static TWeakPtr<class SBox> InputHost;              // holds the input widget so ResetInput can swap it
	static TWeakPtr<SComboBox<TSharedPtr<FString>>> ModelCombo;
};
