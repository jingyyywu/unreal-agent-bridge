// Build.cs = this module's "shopping list": tells the Unreal build system which
// engine modules we use. Every header you include must have its module listed
// here, or linking fails.
using UnrealBuildTool;

public class AgentBridge : ModuleRules
{
	public AgentBridge(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"Core",              // FString, logging, containers
			"CoreUObject",       // UObject system
			"Engine",            // Engine core
			"Sockets",           // FSocket (TCP)
			"Networking",        // FTcpListener, FIPv4Endpoint (convenience layer on Sockets)
			"Json",              // FJsonObject / FJsonSerializer (request/response)
			"PythonScriptPlugin",// IPythonScriptPlugin (hand Python code to the in-editor interpreter)
			// -- Blueprint authoring library --
			"UnrealEd",          // FKismetEditorUtilities / FBlueprintEditorUtils / save utils
			"BlueprintGraph",    // FEdGraphPinType, EdGraphSchema_K2 (pin type constants)
			"KismetCompiler",    // BP compiler
			"AssetRegistry",     // Notify the Content Browser about new assets; find redirectors
			"AssetTools",        // FixupReferencers (redirector cleanup)
			"Slate",             // Monitor tab widgets
			"SlateCore",
			"InputCore",         // FKey (input event nodes)
			"DeveloperSettings"  // UDeveloperSettings (Project Settings > Plugins > Agent Bridge)
		});
	}
}
