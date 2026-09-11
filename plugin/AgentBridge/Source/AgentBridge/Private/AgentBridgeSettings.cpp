#include "AgentBridgeSettings.h"
#include "AgentBridgeMonitor.h"
#include "Misc/Paths.h"

UAgentBridgeSettings::UAgentBridgeSettings()
{
	CategoryName = TEXT("Plugins");
	SectionName = TEXT("Agent Bridge");
	Models = { TEXT("anthropic/claude-sonnet-5"), TEXT("openai/gpt-4.1-mini") };
	DefaultModel = Models[0];
	bBuiltInAgent = true;
}

#if WITH_EDITOR
FText UAgentBridgeSettings::GetSectionText() const
{
	return NSLOCTEXT("AgentBridge", "SettingsSection", "Agent Bridge");
}

FText UAgentBridgeSettings::GetSectionDescription() const
{
	return NSLOCTEXT("AgentBridge", "SettingsDescription",
		"The built-in agent driven by the Agent Bridge Monitor's chat pane (Python, script, working directory, models, agent mode) and the script that builds the catalog's retrieval index. Empty paths use the agent_loop and bridge folders next to the project.");
}

void UAgentBridgeSettings::PostEditChangeProperty(FPropertyChangedEvent& PropertyChangedEvent)
{
	Super::PostEditChangeProperty(PropertyChangedEvent);
	const FName Name = PropertyChangedEvent.GetPropertyName();
	if (Name == GET_MEMBER_NAME_CHECKED(UAgentBridgeSettings, Models) ||
	    Name == GET_MEMBER_NAME_CHECKED(UAgentBridgeSettings, DefaultModel))
	{
		FAgentBridgeMonitor::SetModels(Models, DefaultModel);
	}
	else if (Name == GET_MEMBER_NAME_CHECKED(UAgentBridgeSettings, bBuiltInAgent))
	{
		// Same path as the Monitor's own mode control: the module ends a live
		// built-in session when the mode turns External.
		FAgentBridgeMonitor::SetBuiltInMode(bBuiltInAgent);
		FAgentBridgeMonitor::OnModeChanged.ExecuteIfBound(bBuiltInAgent);
	}
}
#endif

FString UAgentBridgeSettings::Resolve(const FString& Setting, const TCHAR* DefaultRelativeToProject)
{
	FString Path = Setting.TrimStartAndEnd();
	if (Path.IsEmpty())
	{
		Path = DefaultRelativeToProject;
	}
	// ProjectDir may itself be relative to the engine binaries: make it absolute
	// first, then take the setting from there (an absolute setting is kept as is).
	const FString ProjectDir = FPaths::ConvertRelativePathToFull(FPaths::ProjectDir());
	return FPaths::ConvertRelativePathToFull(ProjectDir, Path);
}

FString UAgentBridgeSettings::ResolvedPython()
{
	return Resolve(Get()->PythonExecutable, TEXT("../agent_loop/.venv/Scripts/python.exe"));
}

FString UAgentBridgeSettings::ResolvedScript()
{
	return Resolve(Get()->AgentScript, TEXT("../agent_loop/monitor_run.py"));
}

FString UAgentBridgeSettings::ResolvedWorkingDir()
{
	return Resolve(Get()->WorkingDirectory, TEXT("../agent_loop"));
}

FString UAgentBridgeSettings::ResolvedIndexScript()
{
	return Resolve(Get()->IndexScript, TEXT("../bridge/retrieval.py"));
}
