#include "AgentBridgeMonitor.h"

#include "Framework/Docking/TabManager.h"
#include "Widgets/Docking/SDockTab.h"
#include "Widgets/Layout/SScrollBox.h"
#include "Widgets/Layout/SBox.h"
#include "Widgets/Layout/SExpandableArea.h"
#include "Widgets/SBoxPanel.h"
#include "Widgets/Text/STextBlock.h"
#include "Widgets/Images/SImage.h"
#include "Widgets/Images/SThrobber.h"
#include "Widgets/Input/SButton.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Layout/SSplitter.h"                 // run cards above, chat pane below
#include "Widgets/Input/SSegmentedControl.h"          // agent mode: Built-in / External
#include "Widgets/Input/SComboBox.h"                  // model picker
#include "Widgets/Input/SMultiLineEditableTextBox.h"  // chat input
#include "Widgets/Text/SMultiLineEditableText.h"      // agent replies (read-only, selectable)
#include "Widgets/SNullWidget.h"
#include "Widgets/SOverlay.h"                          // catalog row: dot under a spinner
#include "Framework/Commands/InputChord.h"            // EModifierKey::Shift (new line in the input)
#include "Styling/AppStyle.h"
#include "Styling/CoreStyle.h"                  // FCoreStyle::GetDefaultFontStyle (bold card titles)
#include "Dom/JsonObject.h"
#include "Serialization/JsonSerializer.h"

static const FName AgentBridgeMonitorTabId("AgentBridgeMonitor");
static constexpr int32 MaxRunCards = 30;        // history depth: the oldest card drops off the bottom
static const FLinearColor GreyText(0.55f, 0.55f, 0.55f);   // secondary text: timing, status words, summaries

FString FAgentBridgeMonitor::ActivityText;
TWeakPtr<STextBlock> FAgentBridgeMonitor::ActivityWidget;
TArray<FAgentBridgeRun> FAgentBridgeMonitor::Runs;
TWeakPtr<SVerticalBox> FAgentBridgeMonitor::RunsBox;
uint32 FAgentBridgeMonitor::NextLocalRunNumber = 1;
FString FAgentBridgeMonitor::QuestionId;
FString FAgentBridgeMonitor::QuestionText;
FString FAgentBridgeMonitor::QuestionTitle;
TArray<FString> FAgentBridgeMonitor::QuestionOptions;
TWeakPtr<SVerticalBox> FAgentBridgeMonitor::QuestionBox;
FAgentBridgeDecision FAgentBridgeMonitor::OnDecision;
FString FAgentBridgeMonitor::StatusText(TEXT("idle"));
TWeakPtr<STextBlock> FAgentBridgeMonitor::StatusWidget;
int32 FAgentBridgeMonitor::PresenceCount = 0;
FString FAgentBridgeMonitor::PresenceSession;
FString FAgentBridgeMonitor::CatalogText(TEXT("Catalog: checking ..."));
bool FAgentBridgeMonitor::bCatalogReady = false;
bool FAgentBridgeMonitor::bCatalogBusy = false;
FAgentBridgePrepareCatalog FAgentBridgeMonitor::OnPrepareCatalog;
TArray<FAgentBridgeChatMessage> FAgentBridgeMonitor::Chat;
bool FAgentBridgeMonitor::bChatPending = false;
bool FAgentBridgeMonitor::bSessionLive = false;
bool FAgentBridgeMonitor::bBuiltInMode = true;
TArray<TSharedPtr<FString>> FAgentBridgeMonitor::ModelOptions;
FString FAgentBridgeMonitor::ModelId;
TWeakPtr<SVerticalBox> FAgentBridgeMonitor::ChatBox;
TWeakPtr<SScrollBox> FAgentBridgeMonitor::ChatScroll;
TWeakPtr<SMultiLineEditableTextBox> FAgentBridgeMonitor::ChatInput;
TWeakPtr<SBox> FAgentBridgeMonitor::InputHost;
TWeakPtr<SComboBox<TSharedPtr<FString>>> FAgentBridgeMonitor::ModelCombo;
FAgentBridgeChatSend FAgentBridgeMonitor::OnChatSend;
FAgentBridgeNewChat FAgentBridgeMonitor::OnNewChat;
FAgentBridgeModeChanged FAgentBridgeMonitor::OnModeChanged;
FAgentBridgeModelChanged FAgentBridgeMonitor::OnModelChanged;

static constexpr int32 MaxChatMessages = 200;   // transcript depth: the oldest line drops off the top
static const FLinearColor DotGreen(0.25f, 0.85f, 0.25f);   // session dot: a presence connection is open
static const FLinearColor DotGrey(0.45f, 0.45f, 0.45f);    // session dot: none

void FAgentBridgeMonitor::Register()
{
	FGlobalTabmanager::Get()->RegisterNomadTabSpawner(AgentBridgeMonitorTabId,
		FOnSpawnTab::CreateStatic(&FAgentBridgeMonitor::SpawnTab))
		.SetDisplayName(NSLOCTEXT("AgentBridge", "MonitorTabTitle", "Agent Bridge Monitor"))
		.SetTooltipText(NSLOCTEXT("AgentBridge", "MonitorTabTip",
			"Live view of what the AI agent is doing (runs + activity)"));
}

void FAgentBridgeMonitor::Unregister()
{
	FGlobalTabmanager::Get()->UnregisterNomadTabSpawner(AgentBridgeMonitorTabId);
}

void FAgentBridgeMonitor::Show()
{
	// Open the tab if it is closed, but do not activate it: a run starting or a
	// question arriving must not steal the focus from whatever the user is doing
	// (2026-09-09: the editor jumped to the front in the middle of a PowerShell session).
	FGlobalTabmanager::Get()->TryInvokeTab(AgentBridgeMonitorTabId, /*bInvokeAsInactive*/ true);
}

// One icon per status. Brush names are Starship (UE5) editor style icons.
TSharedRef<SWidget> FAgentBridgeMonitor::MakeStatusIcon(const FString& Status)
{
	if (Status == TEXT("active"))
	{
		// Animated spinner = work in progress
		return SNew(SBox).WidthOverride(16).HeightOverride(16)
		[
			SNew(SCircularThrobber).Radius(7.0f)
		];
	}
	if (Status == TEXT("done"))
	{
		return SNew(SBox).WidthOverride(16).HeightOverride(16)
		[
			SNew(SImage)
			.Image(FAppStyle::Get().GetBrush("Icons.Check"))
			.ColorAndOpacity(FSlateColor(FLinearColor(0.25f, 0.85f, 0.25f)))
		];
	}
	if (Status == TEXT("waiting"))
	{
		// Needs the user's decision
		return SNew(SBox).WidthOverride(16).HeightOverride(16)
		[
			SNew(SImage)
			.Image(FAppStyle::Get().GetBrush("Icons.Warning"))
			.ColorAndOpacity(FSlateColor(FLinearColor(1.0f, 0.75f, 0.1f)))
		];
	}
	if (Status == TEXT("failed"))
	{
		return SNew(SBox).WidthOverride(16).HeightOverride(16)
		[
			SNew(SImage)
			.Image(FAppStyle::Get().GetBrush("Icons.X"))
			.ColorAndOpacity(FSlateColor(FLinearColor(0.95f, 0.3f, 0.3f)))
		];
	}
	if (Status == TEXT("interrupted"))
	{
		// The agent's connection dropped while this step was in progress: a red
		// "no entry" circle (Icons.Unlink read as a joined link, 2026-09-09).
		return SNew(SBox).WidthOverride(16).HeightOverride(16)
		[
			SNew(SImage)
			.Image(FAppStyle::Get().GetBrush("Icons.Denied"))
			.ColorAndOpacity(FSlateColor(FLinearColor(0.95f, 0.25f, 0.25f)))
		];
	}
	// pending and skipped (default): dim dot -- the status word tells them apart
	return SNew(SBox).WidthOverride(16).HeightOverride(16)
	[
		SNew(SImage)
		.Image(FAppStyle::Get().GetBrush("Icons.BulletPoint"))
		.ColorAndOpacity(FSlateColor(FLinearColor(0.45f, 0.45f, 0.45f)))
	];
}

// The status word at the right of a step row, in the user's language.
FString FAgentBridgeMonitor::StepStatusText(const FAgentBridgeStep& Step)
{
	if (Step.Status == TEXT("active"))
	{
		return Step.Attempt > 1
			? FString::Printf(TEXT("in progress (attempt %d)"), Step.Attempt)
			: FString(TEXT("in progress"));
	}
	if (Step.Status == TEXT("done"))    return TEXT("finished");
	if (Step.Status == TEXT("failed"))  return TEXT("failed");
	if (Step.Status == TEXT("skipped")) return TEXT("skipped");
	if (Step.Status == TEXT("interrupted")) return TEXT("interrupted");
	if (Step.Status == TEXT("waiting")) return TEXT("waiting for you");   // old task door only
	return TEXT("not started");
}

bool FAgentBridgeMonitor::AnyRunRunning()
{
	for (const FAgentBridgeRun& Run : Runs)
	{
		// A live job (running, or waiting for the user's answer) locks the Clear
		// button. It can never lock it forever: every job completes, either by
		// the model, by the session ending, or by FinishRunsOfSession the moment
		// the agent's presence connection drops (decision, 2026-09-09).
		if (Run.State == TEXT("running") || Run.State == TEXT("waiting")) return true;
	}
	return false;
}

void FAgentBridgeMonitor::FinishRunsOfSession(const FString& SessionId, const FString& Why)
{
	if (SessionId.IsEmpty()) return;
	const FDateTime Now = FDateTime::Now();
	bool bChanged = false;
	for (FAgentBridgeRun& Run : Runs)
	{
		if (Run.Session != SessionId) continue;
		if (Run.State != TEXT("running") && Run.State != TEXT("waiting")) continue;
		Run.State = TEXT("finished");
		Run.DurationS = (Now - Run.CreatedAt).GetTotalSeconds();
		Run.Summary = (Run.Summary.IsEmpty() ? FString() : Run.Summary + TEXT("\n")) + Why;
		for (FAgentBridgeStep& Step : Run.Steps)
		{
			// A finished card must not keep a spinner: the step that was in
			// progress when the agent vanished is "interrupted" (own icon).
			if (Step.Status == TEXT("active")) Step.Status = TEXT("interrupted");
		}
		AppendActivity(FString::Printf(TEXT("run %s finished by the editor: %s"), *Run.Id, *Why));
		bChanged = true;
	}
	if (bChanged) RebuildRuns();
}

// A card from the old task door has no executor to close it. Once every step
// is terminal the card counts as finished: otherwise "Clear" (disabled while
// a run is live) would stay grey until the editor restarts.
void FAgentBridgeMonitor::FinishLegacyRunIfDone(FAgentBridgeRun& Run)
{
	if (!Run.bLegacy || Run.State != TEXT("running") || Run.Steps.Num() == 0) return;
	for (const FAgentBridgeStep& S : Run.Steps)
	{
		if (S.Status != TEXT("done") && S.Status != TEXT("failed") && S.Status != TEXT("skipped")) return;
	}
	Run.State = TEXT("finished");
	Run.DurationS = (FDateTime::Now() - Run.CreatedAt).GetTotalSeconds();
}

TSharedRef<SWidget> FAgentBridgeMonitor::MakeRunCard(const FAgentBridgeRun& Run, bool bNewest)
{
	const bool bWaiting = Run.State == TEXT("waiting");
	const bool bRunning = Run.State == TEXT("running") || bWaiting;   // live either way
	const FSlateColor Grey(GreyText);
	TSharedRef<SVerticalBox> Body = SNew(SVerticalBox);

	// Header: bold title (the full instruction is its tooltip), timing on the right.
	// The executor rounds the duration; "%.0f" matches its own "Run finished in N s".
	const FString Timing = bWaiting
		? FString::Printf(TEXT("waiting for your answer since %s"), *Run.Started)
		: bRunning
			? FString::Printf(TEXT("running since %s"), *Run.Started)
			: FString::Printf(TEXT("Run finished in %.0f s"), Run.DurationS);
	Body->AddSlot().AutoHeight().Padding(0, 0, 0, 4)
	[
		SNew(SHorizontalBox)
		+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
		[
			SNew(STextBlock)
			.Text(FText::FromString(Run.Title))
			.Font(FCoreStyle::GetDefaultFontStyle("Bold", 11))
			.ToolTipText(FText::FromString(Run.Label))
			.AutoWrapText(true)
		]
		+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(10, 0, 0, 0)
		[
			SNew(STextBlock)
			.Text(FText::FromString(Timing))
			.ColorAndOpacity(Grey)
		]
	];

	// One row per step: index, icon, label, status word. A run may have none.
	for (int32 Index = 0; Index < Run.Steps.Num(); ++Index)
	{
		const FAgentBridgeStep& Step = Run.Steps[Index];
		const bool bDone = Step.Status == TEXT("done");
		Body->AddSlot().AutoHeight().Padding(0, 2)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 6, 0)
			[
				SNew(SBox).MinDesiredWidth(22)   // "10." must not push the icons out of line
				[
					SNew(STextBlock)
					.Text(FText::FromString(FString::Printf(TEXT("%d."), Index + 1)))
					.ColorAndOpacity(Grey)
				]
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 8, 0)
			[
				MakeStatusIcon(Step.Status)
			]
			+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
			[
				SNew(STextBlock)
				.Text(FText::FromString(Step.Label))
				.AutoWrapText(true)
				// Finished work fades out visually
				.ColorAndOpacity(bDone ? Grey : FSlateColor::UseForeground())
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(10, 0, 0, 0)
			[
				SNew(STextBlock)
				.Text(FText::FromString(StepStatusText(Step)))
				.ColorAndOpacity(Grey)
			]
		];
	}

	if (!Run.Summary.IsEmpty())
	{
		TSharedRef<SWidget> SummaryText = SNew(STextBlock)
			.Text(FText::FromString(Run.Summary))
			.AutoWrapText(true)
			.ColorAndOpacity(Grey);
		if (bRunning)
		{
			// Live card: the summary is the question the agent is waiting on (or a short
			// state line); it must be visible without a click.
			Body->AddSlot().AutoHeight().Padding(0, 6, 0, 0)[SummaryText];
		}
		else
		{
			// Finished card: the facts (scripts, created, removed, new assets, the Ctrl+Z
			// sentence) can run to many lines on a big job, so they sit under a "Details"
			// toggle, collapsed by default. The rows above already say how the job went.
			const FString RunId = Run.Id;
			Body->AddSlot().AutoHeight().Padding(0, 6, 0, 0)
			[
				SNew(SExpandableArea)
				.InitiallyCollapsed(!Run.bDetailsOpen)
				.AreaTitle(NSLOCTEXT("AgentBridge", "RunDetails", "Details"))
				.OnAreaExpansionChanged_Lambda([RunId](bool bExpanded)
				{
					for (FAgentBridgeRun& R : Runs)
					{
						if (R.Id == RunId) { R.bDetailsOpen = bExpanded; break; }
					}
				})
				.BodyContent()
				[
					SNew(SBox).Padding(FMargin(0, 4, 0, 0))[SummaryText]
				]
			];
		}
	}

	// The question attached to this run: buttons until the click, then the outcome
	// in words so the history stays readable ("Kept", "Undone: undid 3 of 3 ...").
	if (!Run.QuestionId.IsEmpty())
	{
		TSharedRef<SHorizontalBox> Row = SNew(SHorizontalBox);
		if (Run.Answer.IsEmpty())
		{
			for (const FString& Option : Run.QuestionOptions)
			{
				const FString QId = Run.QuestionId;
				Row->AddSlot().AutoWidth().Padding(8, 0, 0, 0)
				[
					SNew(SButton)
					.Text(FText::FromString(Option))
					.OnClicked_Lambda([QId, Option]()
					{
						// Stack copies first: the rebuild below drops this button and its captures.
						const FString Id = QId, Answer = Option;
						// Same order as the banner: buttons go, then the log line, then the module
						// (which records, undoes on "Undo ...", and reports back via ResolveQuestion).
						for (FAgentBridgeRun& R : Runs)
						{
							if (R.QuestionId == Id) { R.Answer = Answer; break; }
						}
						RebuildRuns();
						AppendActivity(FString::Printf(TEXT("decision (%s): %s"), *Id, *Answer));
						OnDecision.ExecuteIfBound(Id, Answer);
						return FReply::Handled();
					})
				];
			}
		}
		if (Run.Answer.IsEmpty())
		{
			Body->AddSlot().AutoHeight().Padding(0, 8, 0, 0)
			[
				SNew(SHorizontalBox)
				+ SHorizontalBox::Slot().FillWidth(1.0f).HAlign(HAlign_Right)
				[
					Row
				]
			];
		}
		else
		{
			// The verdict gets the full card width so a long refused-undo reason wraps
			// instead of being clipped by the border (review 2026-09-09).
			// The module's outcome is a full sentence ("Kept automatically: ...") or empty.
			FString Verdict = Run.Outcome.IsEmpty() ? FString(TEXT("Kept")) : Run.Outcome;
			if (Run.Answer.StartsWith(TEXT("Undo")))
			{
				Verdict = Run.Outcome.IsEmpty() ? FString(TEXT("Undone")) : FString(TEXT("Undone: ")) + Run.Outcome;
			}
			Body->AddSlot().AutoHeight().Padding(0, 8, 0, 0)
			[
				SNew(STextBlock)
				.Text(FText::FromString(Verdict))
				.AutoWrapText(true)
				.Justification(ETextJustify::Right)
				.ColorAndOpacity(Grey)
			];
		}
	}

	// Neutral card; the live run on top is a shade brighter so the eye finds it,
	// and a run waiting for the user's answer is amber like a decision banner.
	const FLinearColor Tint = bWaiting
		? FLinearColor(1.0f, 0.75f, 0.1f, 0.35f)
		: (bNewest && bRunning)
			? FLinearColor(0.85f, 0.85f, 0.85f, 0.6f)
			: FLinearColor(0.6f, 0.6f, 0.6f, 0.45f);
	return SNew(SBorder)
		.BorderImage(FAppStyle::Get().GetBrush("ToolPanel.GroupBorder"))
		.BorderBackgroundColor(FSlateColor(Tint))
		.Padding(10)
		[
			Body
		];
}

void FAgentBridgeMonitor::RebuildRuns()
{
	TSharedPtr<SVerticalBox> Box = RunsBox.Pin();
	if (!Box.IsValid()) return;

	// Rebuilt from scratch on every update: at most 30 cards, cheap enough.
	Box->ClearChildren();
	if (Runs.Num() == 0)
	{
		Box->AddSlot().AutoHeight().Padding(2)
		[
			SNew(STextBlock)
			.Text(NSLOCTEXT("AgentBridge", "NoRuns", "No agent runs yet."))
			.ColorAndOpacity(FSlateColor(GreyText))
		];
		return;
	}
	for (int32 Index = 0; Index < Runs.Num(); ++Index)
	{
		Box->AddSlot().AutoHeight().Padding(0, 0, 0, 8)
		[
			MakeRunCard(Runs[Index], Index == 0)
		];
	}
}

void FAgentBridgeMonitor::ClearRuns()
{
	if (AnyRunRunning()) return;   // the button is disabled then; belt and braces for a stale click
	Runs.Reset();
	ActivityText.Empty();
	if (TSharedPtr<STextBlock> W = ActivityWidget.Pin())
	{
		W->SetText(FText::GetEmpty());
	}
	RebuildRuns();
}

TSharedRef<SDockTab> FAgentBridgeMonitor::SpawnTab(const FSpawnTabArgs& Args)
{
	TSharedRef<SVerticalBox> RunList = SNew(SVerticalBox);
	TSharedRef<STextBlock> Activity = SNew(STextBlock)
		.Text(FText::FromString(ActivityText))
		.AutoWrapText(true);
	TSharedRef<SVerticalBox> Question = SNew(SVerticalBox);
	TSharedRef<STextBlock> Status = SNew(STextBlock)
		.Text(FText::FromString(StatusText))
		.AutoWrapText(true)
		.ColorAndOpacity(FSlateColor(FLinearColor(0.6f, 0.6f, 0.6f)));
	RunsBox = RunList;
	ActivityWidget = Activity;
	QuestionBox = Question;
	StatusWidget = Status;
	RebuildRuns(); // populate from whatever state exists
	RebuildQuestion();
	// The chat pane is built after the weak pointers above so RebuildChat (called
	// inside MakeChatPane) finds its box; the transcript survives tab close/open.
	TSharedRef<SWidget> ChatPane = MakeChatPane();

	return SNew(SDockTab)
		.TabRole(ETabRole::NomadTab)
		[
			SNew(SVerticalBox)
			// Session dot + what the bridge is doing right now, and the way to empty the history
			+ SVerticalBox::Slot().AutoHeight().Padding(10, 8, 10, 0)
			[
				SNew(SHorizontalBox)
				// The dot follows presence connections (attach), pushed by the module
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 4, 0)
				[
					SNew(SBox).WidthOverride(12).HeightOverride(12)
					[
						SNew(SImage)
						.Image(FAppStyle::Get().GetBrush("Icons.FilledCircle"))
						.ColorAndOpacity_Lambda([]() { return FSlateColor(PresenceCount > 0 ? DotGreen : DotGrey); })
					]
				]
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 12, 0)
				[
					SNew(STextBlock)
					.Text_Lambda([]()
					{
						if (PresenceCount <= 0) return NSLOCTEXT("AgentBridge", "SessionNone", "Agent session: none");
						return FText::FromString(PresenceCount == 1
							? FString::Printf(TEXT("Agent session: active (%s)"), *PresenceSession)
							: FString::Printf(TEXT("Agent session: active (%s, %d sessions)"), *PresenceSession, PresenceCount));
					})
					.ToolTipText(NSLOCTEXT("AgentBridge", "SessionDotTip",
						"Green while an agent keeps its presence connection to the bridge open (built-in or external)."))
				]
				+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
				[
					Status
				]
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(8, 0, 0, 0)
				[
					SNew(SButton)
					.Text(NSLOCTEXT("AgentBridge", "ClearRuns", "Clear"))
					.ToolTipText(NSLOCTEXT("AgentBridge", "ClearRunsTip",
						"Remove all run cards and the activity log. Disabled while a run is in progress."))
					// Live work must stay visible: no clearing while a run is running
					.IsEnabled_Lambda([]() { return !AnyRunRunning(); })
					.OnClicked_Lambda([]() { ClearRuns(); return FReply::Handled(); })
				]
			]
			// The catalog row: is this project's capability catalog scanned and indexed,
			// and the one button that makes it so (the module does the work).
			+ SVerticalBox::Slot().AutoHeight().Padding(10, 6, 10, 0)
			[
				SNew(SHorizontalBox)
				// Same language as the session dot: green = the catalog is ready, grey = it is not;
				// a spinner while a scan or an index build runs. Details go to the activity log.
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 4, 0)
				[
					SNew(SBox).WidthOverride(12).HeightOverride(12)
					[
						SNew(SOverlay)
						+ SOverlay::Slot()
						[
							SNew(SImage)
							.Image(FAppStyle::Get().GetBrush("Icons.FilledCircle"))
							.ColorAndOpacity_Lambda([]() { return FSlateColor(bCatalogReady ? DotGreen : DotGrey); })
							.Visibility_Lambda([]() { return bCatalogBusy ? EVisibility::Collapsed : EVisibility::Visible; })
						]
						+ SOverlay::Slot()
						[
							SNew(SCircularThrobber).Radius(6.0f)
							.Visibility_Lambda([]() { return bCatalogBusy ? EVisibility::Visible : EVisibility::Collapsed; })
						]
					]
				]
				+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
				[
					SNew(STextBlock)
					.Text_Lambda([]() { return FText::FromString(CatalogText); })
					.ToolTipText(NSLOCTEXT("AgentBridge", "CatalogTip",
						"The capability catalog of THIS project (Saved/AgentBridge/catalog): every native class, method, property and enum, "
						"scanned from the engine's reflection system, plus the retrieval index the agent's intent search uses. "
						"Rescan after an engine upgrade, after enabling, updating or removing any plugin (this one included), "
						"or after adding or changing C++ classes in the project. Blueprint, asset and level changes need no rescan."))
				]
				+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(8, 0, 0, 0)
				[
					SNew(SButton)
					.Text_Lambda([]() { return bCatalogReady
						? NSLOCTEXT("AgentBridge", "RescanCatalog", "Rescan catalog")
						: NSLOCTEXT("AgentBridge", "PrepareCatalog", "Prepare catalog"); })
					.ToolTipText(NSLOCTEXT("AgentBridge", "PrepareCatalogTip",
						"Scan the engine's reflected API into this project's Saved folder (a few seconds, the editor pauses), "
						"then build the retrieval index with the agent-side Python (a minute or a few; progress in Details). "
						"Python Developer Mode must be on for typed signatures."))
					.IsEnabled_Lambda([]() { return !bCatalogBusy && !AnyRunRunning(); })
					.OnClicked_Lambda([]() { OnPrepareCatalog.ExecuteIfBound(); return FReply::Handled(); })
				]
			]
			// A question outside any run (tests, ad-hoc) -- always on top
			+ SVerticalBox::Slot().AutoHeight().Padding(10, 10, 10, 4)
			[
				Question
			]
			// The run history (newest card first) above, the chat pane below; the
			// divider is draggable so either can take the room the user wants.
			+ SVerticalBox::Slot().FillHeight(1.0f)
			[
				SNew(SSplitter)
				.Orientation(Orient_Vertical)
				+ SSplitter::Slot().Value(0.55f)
				[
					SNew(SBox).Padding(FMargin(10, 6, 10, 2))
					[
						SNew(SScrollBox) + SScrollBox::Slot()[RunList]
					]
				]
				+ SSplitter::Slot().Value(0.45f)
				[
					ChatPane
				]
			]
			// Audit trail, collapsed by default -- expand only when investigating
			+ SVerticalBox::Slot().AutoHeight().Padding(10, 4, 10, 10)
			[
				SNew(SExpandableArea)
				.InitiallyCollapsed(true)
				.AreaTitle(NSLOCTEXT("AgentBridge", "ActivityHeader", "Details (activity log)"))
				.BodyContent()
				[
					SNew(SBox).MaxDesiredHeight(260)
					[
						SNew(SScrollBox) + SScrollBox::Slot()[Activity]
					]
				]
			]
		];
}

void FAgentBridgeMonitor::AppendActivity(const FString& Line)
{
	const FString Stamp = FDateTime::Now().ToString(TEXT("%H:%M:%S"));
	ActivityText += Stamp + TEXT("  ") + Line + TEXT("\n");
	if (ActivityText.Len() > 24000) // keep the tail, drop ancient history
	{
		ActivityText = ActivityText.Right(18000);
	}
	if (TSharedPtr<STextBlock> W = ActivityWidget.Pin())
	{
		W->SetText(FText::FromString(ActivityText));
	}
}

void FAgentBridgeMonitor::SetStatus(const FString& Line)
{
	StatusText = Line;
	if (TSharedPtr<STextBlock> W = StatusWidget.Pin())
	{
		W->SetText(FText::FromString(StatusText));
	}
}

bool FAgentBridgeMonitor::IsOpen()
{
	return StatusWidget.IsValid();
}

void FAgentBridgeMonitor::SetQuestion(const FString& Id, const FString& Text, const TArray<FString>& Options, const FString& Title)
{
	QuestionId = Id;
	QuestionText = Text;
	QuestionOptions = Options;
	QuestionTitle = Title;
	RebuildQuestion();
	// A notice (e.g. the run summary) is logged in full: the banner is replaced by
	// the next question or notice, the activity log keeps it.
	AppendActivity(FString::Printf(TEXT("%s (%s): %s"),
		Title.IsEmpty() ? TEXT("decision needed") : *Title, *Id, Title.IsEmpty() ? *Text.Left(140) : *Text));
}

void FAgentBridgeMonitor::ClearQuestion(const FString& OnlyIfId)
{
	if (!OnlyIfId.IsEmpty() && OnlyIfId != QuestionId) return;   // an older question was answered: keep the shown one
	QuestionId.Empty();
	QuestionText.Empty();
	QuestionTitle.Empty();
	QuestionOptions.Reset();
	RebuildQuestion();
}

void FAgentBridgeMonitor::RebuildQuestion()
{
	TSharedPtr<SVerticalBox> Box = QuestionBox.Pin();
	if (!Box.IsValid()) return;

	Box->ClearChildren();
	if (QuestionId.IsEmpty()) return;

	TSharedRef<SHorizontalBox> Buttons = SNew(SHorizontalBox);
	for (const FString& Option : QuestionOptions)
	{
		const FString Id = QuestionId;
		Buttons->AddSlot().AutoWidth().Padding(0, 0, 8, 0)
		[
			SNew(SButton)
			.Text(FText::FromString(Option))
			.OnClicked_Lambda([Id, Option]()
			{
				// Clear first: the delegate may trigger work that logs activity
				ClearQuestion();
				AppendActivity(FString::Printf(TEXT("decision (%s): %s"), *Id, *Option));
				OnDecision.ExecuteIfBound(Id, Option);
				return FReply::Handled();
			})
		];
	}

	// A decision (more than one button) is amber; a notice (one button, e.g. a
	// run summary with nothing to undo) is neutral and only informs.
	const bool bNotice = QuestionOptions.Num() <= 1;
	const FLinearColor Accent = bNotice ? FLinearColor(0.35f, 0.6f, 0.9f) : FLinearColor(1.0f, 0.75f, 0.1f);
	const FText Header = !QuestionTitle.IsEmpty()
		? FText::FromString(QuestionTitle)
		: NSLOCTEXT("AgentBridge", "DecisionHeader", "The agent needs your decision");

	Box->AddSlot().AutoHeight()
	[
		SNew(SBorder)
		.BorderImage(FAppStyle::Get().GetBrush("ToolPanel.GroupBorder"))
		.BorderBackgroundColor(FSlateColor(FLinearColor(Accent.R, Accent.G, Accent.B, 0.35f)))
		.Padding(10)
		[
			SNew(SVerticalBox)
			+ SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 4)
			[
				SNew(STextBlock)
				.Text(Header)
				.ColorAndOpacity(FSlateColor(Accent))
			]
			+ SVerticalBox::Slot().AutoHeight().Padding(0, 0, 0, 8)
			[
				SNew(STextBlock)
				.Text(FText::FromString(QuestionText))
				.AutoWrapText(true)
			]
			+ SVerticalBox::Slot().AutoHeight()
			[
				Buttons
			]
		]
	];
}

// ================= run cards =================

bool FAgentBridgeMonitor::ParseRunJson(const TSharedRef<FJsonObject>& Obj, FAgentBridgeRun& OutRun, FString& OutError)
{
	FAgentBridgeRun Run;
	if (!Obj->TryGetStringField(TEXT("id"), Run.Id) || Run.Id.TrimStartAndEnd().IsEmpty())
	{
		OutError = TEXT("bad request: run needs a non-empty \"id\"");
		return false;
	}
	Obj->TryGetStringField(TEXT("title"), Run.Title);
	Obj->TryGetStringField(TEXT("label"), Run.Label);
	Obj->TryGetStringField(TEXT("state"), Run.State);
	// Three states by contract: finished, waiting (the model asked, the job is
	// open for the answer), and anything else is running.
	const FString StateLower = Run.State.ToLower();
	Run.State = StateLower == TEXT("finished") ? TEXT("finished")
	          : StateLower == TEXT("waiting")  ? TEXT("waiting")
	          : TEXT("running");
	Obj->TryGetNumberField(TEXT("duration_s"), Run.DurationS);
	Obj->TryGetStringField(TEXT("started"), Run.Started);
	Obj->TryGetStringField(TEXT("session"), Run.Session);
	Obj->TryGetStringField(TEXT("summary"), Run.Summary);

	const TArray<TSharedPtr<FJsonValue>>* Arr = nullptr;
	if (Obj->TryGetArrayField(TEXT("steps"), Arr))
	{
		for (const TSharedPtr<FJsonValue>& V : *Arr)
		{
			const TSharedPtr<FJsonObject>* StepObj = nullptr;
			if (!V.IsValid() || !V->TryGetObject(StepObj)) continue;
			FAgentBridgeStep Step;
			(*StepObj)->TryGetStringField(TEXT("label"), Step.Label);
			(*StepObj)->TryGetStringField(TEXT("status"), Step.Status);
			Step.Status = Step.Status.ToLower();
			(*StepObj)->TryGetNumberField(TEXT("attempt"), Step.Attempt);
			if (Step.Attempt < 1) Step.Attempt = 1;
			Run.Steps.Add(Step);
		}
	}
	if (Run.Title.IsEmpty())
	{
		Run.Title = Run.Label.IsEmpty() ? FString(TEXT("Untitled")) : Run.Label.Left(60);
	}
	OutRun = Run;
	return true;
}

void FAgentBridgeMonitor::SetRun(const FAgentBridgeRun& In)
{
	FAgentBridgeRun* Existing = Runs.FindByPredicate([&In](const FAgentBridgeRun& R) { return R.Id == In.Id; });
	if (Existing)
	{
		// The executor owns the data; the question and its outcome belong to
		// the user's click and stay. Started is kept when the update omits it.
		if (Existing->State != TEXT("finished") && In.State == TEXT("finished"))
		{
			AppendActivity(FString::Printf(TEXT("run %s finished in %.0f s"), *In.Id, In.DurationS));
		}
		Existing->Title = In.Title;
		Existing->Label = In.Label;
		Existing->State = In.State;
		Existing->DurationS = In.DurationS;
		if (!In.Started.IsEmpty()) Existing->Started = In.Started;
		if (!In.Session.IsEmpty()) Existing->Session = In.Session;
		Existing->Steps = In.Steps;
		Existing->Summary = In.Summary;
		Existing->bLegacy = false;
		RebuildRuns();
		return;
	}

	FAgentBridgeRun Run = In;
	if (Run.Started.IsEmpty()) Run.Started = FDateTime::Now().ToString(TEXT("%H:%M:%S"));
	Run.CreatedAt = FDateTime::Now();
	Run.bLegacy = false;
	Runs.Insert(Run, 0);
	if (Runs.Num() > MaxRunCards) Runs.SetNum(MaxRunCards);
	AppendActivity(FString::Printf(TEXT("run %s: %s"), *Run.Id, *Run.Title));
	if (Run.State != TEXT("finished"))
	{
		Show();   // a new run begins: open the window once (without stealing focus), updates stay quiet
	}
	RebuildRuns();
}

bool FAgentBridgeMonitor::SetRunQuestion(const FString& RunId, const FString& QId, const FString& Text, const TArray<FString>& Options)
{
	FAgentBridgeRun* Run = Runs.FindByPredicate([&RunId](const FAgentBridgeRun& R) { return R.Id == RunId; });
	if (!Run) return false;
	// A newer question replaces the one on the card; the module's table keeps both.
	Run->QuestionId = QId;
	Run->QuestionText = Text;
	Run->QuestionOptions = Options;
	Run->Answer.Empty();
	Run->Outcome.Empty();
	RebuildRuns();
	AppendActivity(FString::Printf(TEXT("decision needed (%s, run %s): %s"), *QId, *RunId, *Text.Left(140)));
	return true;
}

void FAgentBridgeMonitor::ResolveQuestion(const FString& QId, const FString& Answer, const FString& Outcome)
{
	for (FAgentBridgeRun& Run : Runs)
	{
		if (Run.QuestionId == QId)
		{
			Run.Answer = Answer;
			Run.Outcome = Outcome;
			RebuildRuns();
			return;
		}
	}
	ClearQuestion(QId);   // not on a card: the top banner, if it still shows this question
}

void FAgentBridgeMonitor::SetTasksJson(const FString& TasksJson)
{
	TArray<FAgentBridgeStep> Steps;
	TArray<TSharedPtr<FJsonValue>> Arr;
	const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(TasksJson);
	if (FJsonSerializer::Deserialize(Reader, Arr))
	{
		for (const TSharedPtr<FJsonValue>& V : Arr)
		{
			const TSharedPtr<FJsonObject>* Obj;
			if (V.IsValid() && V->TryGetObject(Obj))
			{
				FAgentBridgeStep Step;
				(*Obj)->TryGetStringField(TEXT("label"), Step.Label);
				(*Obj)->TryGetStringField(TEXT("status"), Step.Status);
				Step.Status = Step.Status.ToLower();
				if (!Step.Label.IsEmpty())
				{
					Steps.Add(Step);
				}
			}
		}
	}

	// The old door knows nothing about runs: its list becomes the steps of the
	// newest running card, or of a fresh "Untitled" card when none is live.
	FAgentBridgeRun* Target = Runs.FindByPredicate([](const FAgentBridgeRun& R) { return R.State == TEXT("running"); });
	if (!Target)
	{
		FAgentBridgeRun Run;
		Run.Id = FString::Printf(TEXT("local-%u"), NextLocalRunNumber++);
		Run.Title = TEXT("Untitled");
		Run.State = TEXT("running");
		Run.Started = FDateTime::Now().ToString(TEXT("%H:%M:%S"));
		Run.CreatedAt = FDateTime::Now();
		Run.bLegacy = true;
		Runs.Insert(Run, 0);
		if (Runs.Num() > MaxRunCards) Runs.SetNum(MaxRunCards);
		Target = &Runs[0];
	}
	Target->Steps = Steps;
	FinishLegacyRunIfDone(*Target);
	RebuildRuns();
}

// ================= session dot =================

void FAgentBridgeMonitor::SetCatalogState(const FString& Text, bool bReady, bool bBusy)
{
	CatalogText = Text;
	bCatalogReady = bReady;
	bCatalogBusy = bBusy;
}

void FAgentBridgeMonitor::SetPresence(int32 Count, const FString& NewestSession)
{
	// The dot and its text are attribute-bound (lambdas): storing is enough.
	PresenceCount = Count;
	PresenceSession = NewestSession;
}

// ================= chat pane =================

TSharedPtr<FString> FAgentBridgeMonitor::FindModelOption(const FString& Model)
{
	for (const TSharedPtr<FString>& Option : ModelOptions)
	{
		if (Option.IsValid() && *Option == Model) return Option;
	}
	return nullptr;
}

void FAgentBridgeMonitor::SetModels(const TArray<FString>& Models, const FString& Default)
{
	ModelOptions.Reset();
	for (const FString& M : Models)
	{
		const FString Trimmed = M.TrimStartAndEnd();
		if (!Trimmed.IsEmpty() && !FindModelOption(Trimmed).IsValid()) ModelOptions.Add(MakeShared<FString>(Trimmed));
	}
	const FString Wanted = Default.TrimStartAndEnd();
	if (!Wanted.IsEmpty() && !FindModelOption(Wanted).IsValid())
	{
		ModelOptions.Insert(MakeShared<FString>(Wanted), 0);   // the saved choice is always offered
	}
	ModelId = !Wanted.IsEmpty() ? Wanted : (ModelOptions.Num() > 0 ? *ModelOptions[0] : FString());
	if (TSharedPtr<SComboBox<TSharedPtr<FString>>> Combo = ModelCombo.Pin())
	{
		Combo->RefreshOptions();
		Combo->SetSelectedItem(FindModelOption(ModelId));   // ESelectInfo::Direct: not reported as a user change
	}
}

void FAgentBridgeMonitor::SetBuiltInMode(bool bBuiltIn)
{
	bBuiltInMode = bBuiltIn;   // the control's value and the IsEnabled lambdas read this
}

FString FAgentBridgeMonitor::CurrentModel()
{
	return ModelId;
}

bool FAgentBridgeMonitor::IsBuiltInMode()
{
	return bBuiltInMode;
}

void FAgentBridgeMonitor::SetSessionLive(bool bLive)
{
	bSessionLive = bLive;
}

void FAgentBridgeMonitor::SetReplyPending(bool bPending)
{
	if (bChatPending == bPending) return;
	bChatPending = bPending;
	RebuildChat();
}

void FAgentBridgeMonitor::AppendChat(EAgentChatRole Role, const FString& Text)
{
	FAgentBridgeChatMessage Message;
	Message.Role = Role;
	Message.Text = Text;
	Chat.Add(Message);
	if (Chat.Num() > MaxChatMessages)
	{
		Chat.RemoveAt(0, Chat.Num() - MaxChatMessages);
	}
	RebuildChat();
}

void FAgentBridgeMonitor::ClearChat()
{
	Chat.Reset();
	bChatPending = false;
	RebuildChat();
}

void FAgentBridgeMonitor::SendFromInput()
{
	if (!bBuiltInMode) return;   // the box is disabled then; belt and braces for a stale commit
	TSharedPtr<SMultiLineEditableTextBox> Box = ChatInput.Pin();
	if (!Box.IsValid()) return;
	const FString Text = Box->GetText().ToString().TrimStartAndEnd();
	if (Text.IsEmpty()) return;
	Box->SetText(FText::GetEmpty());
	bChatPending = true;             // one rebuild: AppendChat draws the spinner row too
	AppendChat(EAgentChatRole::User, Text);
	OnChatSend.ExecuteIfBound(Text);
}

void FAgentBridgeMonitor::NewChatClicked()
{
	ResetInput();      // a stuck input method state goes with the old widget (see the header)
	ClearChat();
	OnNewChat.ExecuteIfBound();
}

TSharedRef<SWidget> FAgentBridgeMonitor::MakeInputBox()
{
	TSharedPtr<SMultiLineEditableTextBox> Input;
	TSharedRef<SWidget> Box = SAssignNew(Input, SMultiLineEditableTextBox)
		.HintText(NSLOCTEXT("AgentBridge", "ChatHint", "Message the agent (Enter to send, Shift+Enter for a new line)"))
		.AutoWrapText(true)
		.ModiferKeyForNewLine(EModifierKey::Shift)   // engine spelling
		.OnTextCommitted_Lambda([](const FText& /*Text*/, ETextCommit::Type Commit)
		{
			if (Commit == ETextCommit::OnEnter) SendFromInput();
		})
		.IsEnabled_Lambda([]() { return bBuiltInMode; });
	ChatInput = Input;
	return Box;
}

void FAgentBridgeMonitor::ResetInput()
{
	if (TSharedPtr<SBox> Host = InputHost.Pin())
	{
		Host->SetContent(MakeInputBox());
	}
}

TSharedRef<SWidget> FAgentBridgeMonitor::MakeChatRow(const FAgentBridgeChatMessage& Message)
{
	switch (Message.Role)
	{
	case EAgentChatRole::User:
		// Right-aligned, blue. The fill slots give a long message room to wrap
		// while a short one keeps its natural width at the right edge.
		return SNew(SHorizontalBox)
			+ SHorizontalBox::Slot().FillWidth(0.2f)
			[
				SNullWidget::NullWidget
			]
			+ SHorizontalBox::Slot().FillWidth(0.8f).HAlign(HAlign_Right)
			[
				SNew(SBorder)
				.BorderImage(FAppStyle::Get().GetBrush("ToolPanel.GroupBorder"))
				.BorderBackgroundColor(FSlateColor(FLinearColor(0.35f, 0.6f, 0.9f, 0.25f)))
				.Padding(8)
				[
					SNew(STextBlock)
					.Text(FText::FromString(Message.Text))
					.AutoWrapText(true)
				]
			];
	case EAgentChatRole::Agent:
		// Neutral box; read-only editable text so the reply can be selected and copied.
		return SNew(SBorder)
			.BorderImage(FAppStyle::Get().GetBrush("ToolPanel.GroupBorder"))
			.BorderBackgroundColor(FSlateColor(FLinearColor(0.6f, 0.6f, 0.6f, 0.45f)))
			.Padding(8)
			[
				SNew(SMultiLineEditableText)
				.Text(FText::FromString(Message.Text))
				.IsReadOnly(true)
				.AutoWrapText(true)
			];
	case EAgentChatRole::Error:
		return SNew(STextBlock)
			.Text(FText::FromString(Message.Text))
			.AutoWrapText(true)
			.ColorAndOpacity(FSlateColor(FLinearColor(0.95f, 0.3f, 0.3f)));
	default:   // System
		return SNew(STextBlock)
			.Text(FText::FromString(Message.Text))
			.AutoWrapText(true)
			.ColorAndOpacity(FSlateColor(GreyText));
	}
}

void FAgentBridgeMonitor::RebuildChat()
{
	TSharedPtr<SVerticalBox> Box = ChatBox.Pin();
	if (!Box.IsValid()) return;

	// Rebuilt from scratch on every change: at most 200 rows, one change per
	// message (step logs go to the activity log, not here), cheap enough.
	Box->ClearChildren();
	if (Chat.Num() == 0 && !bChatPending)
	{
		Box->AddSlot().AutoHeight().Padding(2)
		[
			SNew(STextBlock)
			.Text_Lambda([]()
			{
				return bBuiltInMode
					? NSLOCTEXT("AgentBridge", "ChatEmptyBuiltIn", "No messages yet. Your first message starts a session with the built-in agent.")
					: NSLOCTEXT("AgentBridge", "ChatEmptyExternal", "External agent mode: talk to your own agent in its window; its runs still show above.");
			})
			.AutoWrapText(true)
			.ColorAndOpacity(FSlateColor(GreyText))
		];
	}
	for (const FAgentBridgeChatMessage& Message : Chat)
	{
		Box->AddSlot().AutoHeight().Padding(0, 0, 0, 6)
		[
			MakeChatRow(Message)
		];
	}
	if (bChatPending)
	{
		Box->AddSlot().AutoHeight().Padding(2, 0, 0, 6)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(0, 0, 8, 0)
			[
				SNew(SBox).WidthOverride(16).HeightOverride(16)
				[
					SNew(SCircularThrobber).Radius(7.0f)
				]
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
			[
				SNew(STextBlock)
				.Text(NSLOCTEXT("AgentBridge", "ChatWorking", "working"))
				.ColorAndOpacity(FSlateColor(GreyText))
			]
		];
	}
	if (TSharedPtr<SScrollBox> Scroll = ChatScroll.Pin())
	{
		Scroll->ScrollToEnd();   // the newest line is always in view
	}
}

TSharedRef<SWidget> FAgentBridgeMonitor::MakeChatPane()
{
	TSharedRef<SVerticalBox> Transcript = SNew(SVerticalBox);
	TSharedPtr<SScrollBox> Scroll;
	TSharedPtr<SBox> Host;
	TSharedPtr<SComboBox<TSharedPtr<FString>>> Combo;
	ChatBox = Transcript;

	// Everything that needs a live built-in session or a passive external one
	// reads the static flags through lambdas, so no widget has to be told.
	auto BuiltIn = []() { return bBuiltInMode; };

	TSharedRef<SWidget> Pane = SNew(SVerticalBox)
		// Header: agent mode, model picker, New chat
		+ SVerticalBox::Slot().AutoHeight().Padding(10, 6, 10, 4)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center)
			[
				SNew(SSegmentedControl<int32>)
				.Value_Lambda([]() { return bBuiltInMode ? 0 : 1; })
				.OnValueChanged_Lambda([](int32 Value)
				{
					const bool bBuiltIn = Value == 0;
					if (bBuiltIn == bBuiltInMode) return;
					SetBuiltInMode(bBuiltIn);
					if (bBuiltIn) ResetInput();   // back to built-in: a fresh input widget (see ResetInput)
					RebuildChat();   // the empty-transcript hint follows the mode
					OnModeChanged.ExecuteIfBound(bBuiltIn);
				})
				+ SSegmentedControl<int32>::Slot(0)
					.Text(NSLOCTEXT("AgentBridge", "ModeBuiltIn", "Built-in agent"))
					.ToolTip(NSLOCTEXT("AgentBridge", "ModeBuiltInTip",
						"The editor runs the agent loop itself: type below, the reply comes back here."))
				+ SSegmentedControl<int32>::Slot(1)
					.Text(NSLOCTEXT("AgentBridge", "ModeExternal", "External agent"))
					.ToolTip(NSLOCTEXT("AgentBridge", "ModeExternalTip",
						"You run an agent of your own that connects to the bridge; the chat here is disabled. Switching ends a live built-in session."))
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(12, 0, 4, 0)
			[
				SNew(STextBlock)
				.Text(NSLOCTEXT("AgentBridge", "ModelLabel", "Model"))
				.ColorAndOpacity(FSlateColor(GreyText))
			]
			+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Center)
			[
				SAssignNew(Combo, SComboBox<TSharedPtr<FString>>)
				.OptionsSource(&ModelOptions)
				.InitiallySelectedItem(FindModelOption(ModelId))
				.OnGenerateWidget_Lambda([](TSharedPtr<FString> Item)
				{
					return SNew(STextBlock).Text(FText::FromString(Item.IsValid() ? *Item : FString()));
				})
				.OnSelectionChanged_Lambda([](TSharedPtr<FString> Item, ESelectInfo::Type SelectInfo)
				{
					if (!Item.IsValid() || SelectInfo == ESelectInfo::Direct) return;   // Direct = SetModels, not the user
					if (*Item == ModelId) return;
					ModelId = *Item;
					OnModelChanged.ExecuteIfBound(ModelId);
				})
				// Applies to the next session: locked while one is live, and in External mode
				.IsEnabled_Lambda([]() { return bBuiltInMode && !bSessionLive; })
				.ToolTipText_Lambda([]()
				{
					return bSessionLive
						? NSLOCTEXT("AgentBridge", "ModelLockedTip", "Start a new chat to change the model")
						: NSLOCTEXT("AgentBridge", "ModelTip", "Model of the next session (the list is in Project Settings > Plugins > Agent Bridge)");
				})
				[
					SNew(STextBlock)
					.Text_Lambda([]() { return FText::FromString(ModelId); })
				]
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Center).Padding(8, 0, 0, 0)
			[
				SNew(SButton)
				.Text(NSLOCTEXT("AgentBridge", "NewChat", "New chat"))
				.ToolTipText(NSLOCTEXT("AgentBridge", "NewChatTip",
					"End the current session, clear the transcript and reset the input box. The next message starts a new session."))
				// Always available in built-in mode: it is also the way out of an input box
				// whose input method state got stuck (see ResetInput)
				.IsEnabled_Lambda([]() { return bBuiltInMode; })
				.OnClicked_Lambda([]() { NewChatClicked(); return FReply::Handled(); })
			]
		]
		// Transcript
		+ SVerticalBox::Slot().FillHeight(1.0f).Padding(10, 0, 10, 4)
		[
			SNew(SBorder)
			.BorderImage(FAppStyle::Get().GetBrush("ToolPanel.DarkGroupBorder"))
			.Padding(6)
			[
				SAssignNew(Scroll, SScrollBox)
				+ SScrollBox::Slot()
				[
					Transcript
				]
			]
		]
		// Input row
		+ SVerticalBox::Slot().AutoHeight().Padding(10, 0, 10, 6)
		[
			SNew(SHorizontalBox)
			+ SHorizontalBox::Slot().FillWidth(1.0f).VAlign(VAlign_Bottom)
			[
				SAssignNew(Host, SBox).MaxDesiredHeight(120)
				[
					MakeInputBox()
				]
			]
			+ SHorizontalBox::Slot().AutoWidth().VAlign(VAlign_Bottom).Padding(8, 0, 0, 0)
			[
				SNew(SButton)
				.Text(NSLOCTEXT("AgentBridge", "ChatSend", "Send"))
				.IsEnabled_Lambda(BuiltIn)
				.OnClicked_Lambda([]() { SendFromInput(); return FReply::Handled(); })
			]
		];

	ChatScroll = Scroll;
	InputHost = Host;
	ModelCombo = Combo;
	RebuildChat();   // populate from whatever transcript exists
	return Pane;
}
