// Agent Bridge settings (Project Settings > Plugins > Agent Bridge).
//
// Per user, not per project: the class is config=EditorPerProjectUserSettings
// and NOT defaultconfig, so the values live in the user's own
// EditorPerProjectUserSettings.ini and never end up in DefaultEngine.ini.
// They describe the BUILT-IN AGENT that the Monitor's chat pane drives: which
// Python runs it, which script, in which folder, which models the picker
// offers, and whether the chat pane is active at all ("Built-in agent") or
// passive because the user runs an agent of their own ("External agent").
//
// Empty path settings resolve at use time (ResolvedPython & co.) to defaults
// relative to the project: the UE project lives inside the repository as
// UE_Project/, next to agent_loop/, so
//   python  = <ProjectDir>/../agent_loop/.venv/Scripts/python.exe
//   script  = <ProjectDir>/../agent_loop/monitor_run.py
//   workdir = <ProjectDir>/../agent_loop
// A relative path typed into a setting is taken from the project folder too.

#pragma once

#include "CoreMinimal.h"
#include "Engine/DeveloperSettings.h"
#include "AgentBridgeSettings.generated.h"

UCLASS(config = EditorPerProjectUserSettings, meta = (DisplayName = "Agent Bridge"))
class UAgentBridgeSettings : public UDeveloperSettings
{
	GENERATED_BODY()

public:
	UAgentBridgeSettings();

	// Project Settings > Plugins > Agent Bridge
	virtual FName GetContainerName() const override { return FName(TEXT("Project")); }
	virtual FName GetCategoryName() const override { return FName(TEXT("Plugins")); }
	virtual FName GetSectionName() const override { return FName(TEXT("Agent Bridge")); }
#if WITH_EDITOR
	virtual FText GetSectionText() const override;
	virtual FText GetSectionDescription() const override;
	// A change made in Project Settings is pushed to the open Monitor at once
	// (model list, default model, agent mode) so the two never disagree.
	virtual void PostEditChangeProperty(FPropertyChangedEvent& PropertyChangedEvent) override;
#endif

	/**
	 * Python executable that runs the built-in agent. Empty = the agent loop's
	 * own virtual environment: <ProjectDir>/../agent_loop/.venv/Scripts/python.exe.
	 * A relative path is taken from the project folder.
	 */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Python executable"))
	FString PythonExecutable;

	/**
	 * The script the plugin spawns for a chat session; it speaks the pipe
	 * protocol described in AgentBridgeModule.cpp. Empty =
	 * <ProjectDir>/../agent_loop/monitor_run.py. A relative path is taken from
	 * the project folder.
	 */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Agent script"))
	FString AgentScript;

	/**
	 * Working directory of the agent process (where it finds its .env and its
	 * modules). Empty = <ProjectDir>/../agent_loop. A relative path is taken
	 * from the project folder.
	 */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Working directory"))
	FString WorkingDirectory;

	/** Model ids offered by the Monitor's model picker (OpenRouter ids). */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Models"))
	TArray<FString> Models;

	/** Model selected in the picker for the next session; the picker saves the last choice here. */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Default model"))
	FString DefaultModel;

	/**
	 * Built-in agent (true): the Monitor's chat pane runs the agent as a child
	 * process of the editor. External agent (false): the chat pane is passive
	 * (input, Send, New chat and the model picker disabled) because an agent
	 * of your own connects to the bridge. Switching to External ends a live
	 * built-in session.
	 */
	UPROPERTY(config, EditAnywhere, Category = "Built-in agent", meta = (DisplayName = "Built-in agent"))
	bool bBuiltInAgent = true;

	/**
	 * The script that builds the catalog's retrieval index (records and, when the
	 * embedding model is bundled, embeddings); the Monitor's "Prepare catalog"
	 * button runs it with the Python executable above after the in-editor scan.
	 * Empty = <ProjectDir>/../bridge/retrieval.py. A relative path is taken from
	 * the project folder.
	 */
	UPROPERTY(config, EditAnywhere, Category = "Catalog", meta = (DisplayName = "Retrieval index script"))
	FString IndexScript;

	/** The settings as loaded for this user (config values are read when the CDO is made). */
	static const UAgentBridgeSettings* Get() { return GetDefault<UAgentBridgeSettings>(); }
	static UAgentBridgeSettings* GetMutable() { return GetMutableDefault<UAgentBridgeSettings>(); }

	/** Absolute paths: the setting when given, else the default relative to the project (see the file comment). */
	static FString ResolvedPython();
	static FString ResolvedScript();
	static FString ResolvedWorkingDir();
	static FString ResolvedIndexScript();

private:
	static FString Resolve(const FString& Setting, const TCHAR* DefaultRelativeToProject);
};
