// Implementation. The API call sequences follow UnrealBridge (MIT) as reference.
// The knowledge density here is knowing WHICH internal editor APIs to call and in
// WHAT order -- the code itself is not hard.

#include "AgentBridgeBPLibrary.h"

#include "AgentBridgeMonitor.h"

#include "Engine/Blueprint.h"
#include "Engine/BlueprintGeneratedClass.h"
#include "GameFramework/Actor.h"
#include "EngineUtils.h"                         // TActorIterator (harvest actor lookup)
#include "EdGraphSchema_K2.h"                    // Pin category constants (PC_Boolean / PC_Real ...)
#include "Kismet2/KismetEditorUtilities.h"       // CreateBlueprint / CompileBlueprint
#include "Kismet2/BlueprintEditorUtils.h"        // AddMemberVariable
#include "Kismet2/CompilerResultsLog.h"          // Compile message capture
#include "AssetRegistry/AssetRegistryModule.h"   // Tell the Content Browser a new asset exists
#include "Misc/PackageName.h"
#include "UObject/UObjectIterator.h"
// -- Node classes --
#include "EdGraph/EdGraph.h"
#include "K2Node_Event.h"
#include "K2Node_CallFunction.h"
#include "K2Node_VariableGet.h"
#include "K2Node_VariableSet.h"
#include "K2Node_IfThenElse.h"
#include "K2Node_InputKey.h"
#include "K2Node_Message.h"
#include "K2Node_MacroInstance.h"
#include "K2Node_CustomEvent.h"
#include "K2Node_ComponentBoundEvent.h"
#include "BlueprintActionDatabase.h"
#include "BlueprintNodeSpawner.h"
#include "BlueprintNodeBinder.h"
// -- Reading --
#include "Engine/SimpleConstructionScript.h"
#include "Engine/SCS_Node.h"
#include "Engine/InheritableComponentHandler.h"  // child BP overrides of inherited SCS components (3.6b)
#include "Components/ActorComponent.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonSerializer.h"
// -- Undo --
#include "Editor.h"             // GEditor (batch transactions)
#include "ScopedTransaction.h"  // per-operation transactions
#include "Editor/Transactor.h"   // UTransactor / FTransaction (GetLastTransactionId)
// -- Redirector fixup --
#include "AssetToolsModule.h"
#include "IAssetTools.h"
#include "AssetRegistry/ARFilter.h"
#include "UObject/ObjectRedirector.h"
// -- Material reading --
#include "Materials/Material.h"
#include "Materials/MaterialExpression.h"
// -- Curves --
#include "Curves/CurveFloat.h"

DEFINE_LOG_CATEGORY_STATIC(LogAgentBridgeBP, Log, All);

namespace
{
	// Resolve a UClass from a simple name: "Actor" -> try /Script/Engine.Actor first,
	// then fall back to a full sweep over loaded classes (slow path, fine for authoring).
	UClass* FindClassByName(const FString& Name)
	{
		UClass* C = FindObject<UClass>(nullptr, *Name);
		if (!C) C = FindObject<UClass>(nullptr, *(FString(TEXT("/Script/Engine.")) + Name));
		if (!C) C = FindObject<UClass>(nullptr, *(FString(TEXT("/Script/CoreUObject.")) + Name));
		if (!C)
		{
			for (TObjectIterator<UClass> It; It; ++It)
			{
				if (It->GetName() == Name) { return *It; }
			}
		}
		return C;
	}

	UScriptStruct* FindStructByName(const FString& Name)
	{
		UScriptStruct* S = FindObject<UScriptStruct>(nullptr, *Name);
		if (!S) S = FindObject<UScriptStruct>(nullptr, *(FString(TEXT("/Script/CoreUObject.")) + Name));
		if (!S) S = FindObject<UScriptStruct>(nullptr, *(FString(TEXT("/Script/Engine.")) + Name));
		if (!S)
		{
			for (TObjectIterator<UScriptStruct> It; It; ++It)
			{
				if (It->GetName() == Name) { return *It; }
			}
		}
		return S;
	}

	UEnum* FindEnumByName(const FString& Name)
	{
		UEnum* E = FindObject<UEnum>(nullptr, *Name);
		if (!E) E = FindObject<UEnum>(nullptr, *(FString(TEXT("/Script/Engine.")) + Name));
		if (!E) E = FindObject<UEnum>(nullptr, *(FString(TEXT("/Script/CoreUObject.")) + Name));
		if (!E)
		{
			for (TObjectIterator<UEnum> It; It; ++It)
			{
				if (It->GetName() == Name) { return *It; }
			}
		}
		return E;
	}

	// One base (non-container) type token -> pin type.
	// Full grammar documented on AddVariable in the header.
	bool ParseBaseType(const FString& Token, FEdGraphPinType& Out)
	{
		const FString T = Token.ToLower();
		if (T == TEXT("bool"))   { Out.PinCategory = UEdGraphSchema_K2::PC_Boolean; return true; }
		if (T == TEXT("byte"))   { Out.PinCategory = UEdGraphSchema_K2::PC_Byte;    return true; }
		if (T == TEXT("int"))    { Out.PinCategory = UEdGraphSchema_K2::PC_Int;     return true; }
		if (T == TEXT("int64"))  { Out.PinCategory = UEdGraphSchema_K2::PC_Int64;   return true; }
		if (T == TEXT("name"))   { Out.PinCategory = UEdGraphSchema_K2::PC_Name;    return true; }
		if (T == TEXT("string")) { Out.PinCategory = UEdGraphSchema_K2::PC_String;  return true; }
		if (T == TEXT("text"))   { Out.PinCategory = UEdGraphSchema_K2::PC_Text;    return true; }
		if (T == TEXT("float") || T == TEXT("double"))
		{
			// UE5 gotcha: BP "float" is PC_Real + subcategory "double"
			Out.PinCategory = UEdGraphSchema_K2::PC_Real;
			Out.PinSubCategory = TEXT("double");
			return true;
		}

		// Common structs by shorthand
		UScriptStruct* S = nullptr;
		if (T == TEXT("vector"))           S = TBaseStructure<FVector>::Get();
		else if (T == TEXT("vector2d"))    S = TBaseStructure<FVector2D>::Get();
		else if (T == TEXT("rotator"))     S = TBaseStructure<FRotator>::Get();
		else if (T == TEXT("transform"))   S = TBaseStructure<FTransform>::Get();
		else if (T == TEXT("linearcolor")) S = TBaseStructure<FLinearColor>::Get();
		else if (T == TEXT("color"))       S = TBaseStructure<FColor>::Get();
		if (S)
		{
			Out.PinCategory = UEdGraphSchema_K2::PC_Struct;
			Out.PinSubCategoryObject = S;
			return true;
		}

		if (T == TEXT("actor"))
		{
			Out.PinCategory = UEdGraphSchema_K2::PC_Object;
			Out.PinSubCategoryObject = AActor::StaticClass();
			return true;
		}
		// Prefixed forms (case-sensitive payload after the colon)
		if (Token.StartsWith(TEXT("object:")))
		{
			if (UClass* C = FindClassByName(Token.Mid(7)))
			{
				Out.PinCategory = UEdGraphSchema_K2::PC_Object;
				Out.PinSubCategoryObject = C;
				return true;
			}
			return false;
		}
		if (Token.StartsWith(TEXT("class:")))
		{
			if (UClass* C = FindClassByName(Token.Mid(6)))
			{
				Out.PinCategory = UEdGraphSchema_K2::PC_Class;
				Out.PinSubCategoryObject = C;
				return true;
			}
			return false;
		}
		if (Token.StartsWith(TEXT("softobject:")))
		{
			if (UClass* C = FindClassByName(Token.Mid(11)))
			{
				Out.PinCategory = UEdGraphSchema_K2::PC_SoftObject;
				Out.PinSubCategoryObject = C;
				return true;
			}
			return false;
		}
		if (Token.StartsWith(TEXT("softclass:")))
		{
			if (UClass* C = FindClassByName(Token.Mid(10)))
			{
				Out.PinCategory = UEdGraphSchema_K2::PC_SoftClass;
				Out.PinSubCategoryObject = C;
				return true;
			}
			return false;
		}
		if (Token.StartsWith(TEXT("struct:")))
		{
			if (UScriptStruct* St = FindStructByName(Token.Mid(7)))
			{
				Out.PinCategory = UEdGraphSchema_K2::PC_Struct;
				Out.PinSubCategoryObject = St;
				return true;
			}
			return false;
		}
		if (Token.StartsWith(TEXT("enum:")))
		{
			if (UEnum* E = FindEnumByName(Token.Mid(5)))
			{
				// BP enum variables are byte-category pins carrying the enum
				Out.PinCategory = UEdGraphSchema_K2::PC_Byte;
				Out.PinSubCategoryObject = E;
				return true;
			}
			return false;
		}
		return false;
	}

	// Full type string incl. containers:
	//   "float" | "array:vector" | "set:name" | "map:string,float"
	bool ParseSimpleType(const FString& TypeName, FEdGraphPinType& Out)
	{
		FString Body = TypeName;
		if (TypeName.StartsWith(TEXT("array:")))
		{
			Out.ContainerType = EPinContainerType::Array;
			Body = TypeName.Mid(6);
		}
		else if (TypeName.StartsWith(TEXT("set:")))
		{
			Out.ContainerType = EPinContainerType::Set;
			Body = TypeName.Mid(4);
		}
		else if (TypeName.StartsWith(TEXT("map:")))
		{
			FString KeyPart, ValuePart;
			if (!TypeName.Mid(4).Split(TEXT(","), &KeyPart, &ValuePart)) return false;
			FEdGraphPinType ValueType;
			if (!ParseBaseType(ValuePart.TrimStartAndEnd(), ValueType)) return false;
			Out.ContainerType = EPinContainerType::Map;
			Out.PinValueType.TerminalCategory = ValueType.PinCategory;
			Out.PinValueType.TerminalSubCategory = ValueType.PinSubCategory;
			Out.PinValueType.TerminalSubCategoryObject = ValueType.PinSubCategoryObject.Get();
			Body = KeyPart.TrimStartAndEnd();
		}
		return ParseBaseType(Body, Out);
	}

	// v1 convention: all node operations target the event graph
	// (the "EventGraph" you see when opening a BP).
	UEdGraph* GetEventGraph(UBlueprint* BP)
	{
		return (BP && BP->UbergraphPages.Num() > 0) ? BP->UbergraphPages[0] : nullptr;
	}

	// Defined with the reading doors below (same unnamed namespace): every graph
	// container of a Blueprint by name, "" = the EventGraph.
	UEdGraph* FindAnyGraph(UBlueprint* BP, const FString& Name);

	// 3.6a (2026-09-10): every node and wiring door takes an optional GraphName.
	// "" keeps the v1 convention (the EventGraph); a name is resolved exactly
	// like DumpGraph, so the Construction Script ("UserConstructionScript"),
	// function graphs and macro graphs can be authored too.
	UEdGraph* ResolveGraph(UBlueprint* BP, const FString& GraphName)
	{
		if (!BP) return nullptr;
		if (GraphName.IsEmpty()) return GetEventGraph(BP);
		UEdGraph* Graph = FindAnyGraph(BP, GraphName);
		if (!Graph)
		{
			UE_LOG(LogAgentBridgeBP, Warning, TEXT("%s has no graph named '%s' (names: get_blueprint_overview)"),
			       *BP->GetName(), *GraphName);
		}
		return Graph;
	}

	UEdGraphNode* FindNodeByGuid(UEdGraph* Graph, const FString& GuidStr)
	{
		for (UEdGraphNode* N : Graph->Nodes)
		{
			if (N && N->NodeGuid.ToString(EGuidFormats::Digits) == GuidStr) return N;
		}
		return nullptr;
	}

	UBlueprint* LoadBP(const FString& Path)
	{
		return LoadObject<UBlueprint>(nullptr, *Path);
	}
}

FString UAgentBridgeBPLibrary::CreateBlueprintAsset(const FString& FolderPath,
                                                    const FString& AssetName,
                                                    const FString& ParentClassName)
{
	UClass* ParentClass = FindClassByName(ParentClassName);
	if (!ParentClass)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Parent class not found: %s"), *ParentClassName);
		return FString();
	}

	const FString PackageName = FolderPath / AssetName;
	if (FPackageName::DoesPackageExist(PackageName) || FindPackage(nullptr, *PackageName) != nullptr)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Asset already exists (on disk or in memory): %s"), *PackageName);
		return FString();
	}

	// Sequence: create package -> create BP inside it -> notify asset registry -> mark dirty.
	// The asset is NOT written to disk here (changed 2026-09-11): a new asset lives in
	// memory until the agent saves it with agent_bridge_assets.save_new, which saves only
	// files that do not exist yet. Saving here made the empty Blueprint exist on disk, so
	// every later save_new of the finished Blueprint was refused as an overwrite.
	UPackage* Package = CreatePackage(*PackageName);
	if (!Package) return FString();

	UBlueprint* BP = FKismetEditorUtilities::CreateBlueprint(
		ParentClass, Package, FName(*AssetName),
		BPTYPE_Normal,
		UBlueprint::StaticClass(),
		UBlueprintGeneratedClass::StaticClass(),
		FName(TEXT("AgentBridge")));
	if (!BP) return FString();

	FAssetRegistryModule::AssetCreated(BP);
	BP->MarkPackageDirty();

	return PackageName + TEXT(".") + AssetName;
}

FString UAgentBridgeBPLibrary::HarvestActorsToBlueprint(const FString& FolderPath, const FString& AssetName,
                                                        const TArray<FString>& ActorRefs,
                                                        const FString& ParentClassName,
                                                        bool bReplaceActors)
{
	UClass* ParentClass = FindClassByName(ParentClassName);
	if (!ParentClass)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Parent class not found: %s"), *ParentClassName);
		return FString();
	}

	UWorld* World = GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
	if (!World)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("No editor world"));
		return FString();
	}

	// Resolve refs: full object path first (unique), then a label sweep that
	// must be unambiguous -- silent wrong-actor harvests are unacceptable.
	TArray<AActor*> Actors;
	for (const FString& Ref : ActorRefs)
	{
		AActor* Found = FindObject<AActor>(nullptr, *Ref);
		if (!Found)
		{
			int32 Matches = 0;
			for (TActorIterator<AActor> It(World); It; ++It)
			{
				if (It->GetActorLabel() == Ref) { Found = *It; ++Matches; }
			}
			if (Matches > 1)
			{
				UE_LOG(LogAgentBridgeBP, Warning,
				       TEXT("Actor label '%s' is ambiguous (%d matches) -- pass object paths instead"),
				       *Ref, Matches);
				return FString();
			}
		}
		if (!Found)
		{
			UE_LOG(LogAgentBridgeBP, Warning, TEXT("Actor not found: %s"), *Ref);
			return FString();
		}
		Actors.AddUnique(Found);
	}
	if (Actors.Num() == 0)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("No actors to harvest"));
		return FString();
	}

	const FString PackageName = FolderPath / AssetName;
	if (FPackageName::DoesPackageExist(PackageName))
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Asset already exists: %s"), *PackageName);
		return FString();
	}

	FKismetEditorUtilities::FHarvestBlueprintFromActorsParams Params;
	Params.bReplaceActors = bReplaceActors;
	Params.bOpenBlueprint = false;
	Params.ParentClass = ParentClass;

	FScopedTransaction Tx(NSLOCTEXT("AgentBridge", "HarvestActors", "Harvest Actors To Blueprint"));
	UBlueprint* BP = FKismetEditorUtilities::HarvestBlueprintFromActors(PackageName, Actors, Params);
	if (!BP)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("HarvestBlueprintFromActors failed for %s"), *PackageName);
		return FString();
	}

	FAssetRegistryModule::AssetCreated(BP);
	BP->MarkPackageDirty();          // not saved here (2026-09-11): save_new is the agent's only save, see CreateBlueprintAsset

	return BP->GetPathName();
}

bool UAgentBridgeBPLibrary::AddVariable(const FString& BlueprintPath, const FString& VarName,
                                        const FString& TypeName, const FString& DefaultValue,
                                        bool bInstanceEditable)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Blueprint not found: %s"), *BlueprintPath);
		return false;
	}

	// Duplicate-name check
	const FName Name(*VarName);
	for (const FBPVariableDescription& Var : BP->NewVariables)
	{
		if (Var.VarName == Name) return false;
	}

	FEdGraphPinType PinType;
	if (!ParseSimpleType(TypeName, PinType))
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Unknown type: %s"), *TypeName);
		return false;
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Variable ") + VarName));
	const bool bOk = FBlueprintEditorUtils::AddMemberVariable(BP, Name, PinType, DefaultValue);
	if (bOk)
	{
		if (bInstanceEditable)
		{
			// BP variables default to "not editable per instance"
			// (PropertyFlags carry CPF_DisableEditOnInstance). Clearing the flag
			// is the same as opening the little "eye" in the editor.
			for (FBPVariableDescription& Var : BP->NewVariables)
			{
				if (Var.VarName == Name)
				{
					Var.PropertyFlags &= ~CPF_DisableEditOnInstance;
					break;
				}
			}
		}
		FKismetEditorUtilities::CompileBlueprint(BP); // Variables take effect after compile
	}
	return bOk;
}

FString UAgentBridgeBPLibrary::CompileBP(const FString& BlueprintPath)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP) return TEXT("ERROR: blueprint not found: ") + BlueprintPath;

	FCompilerResultsLog Log;
	FKismetEditorUtilities::CompileBlueprint(BP, EBlueprintCompileOptions::None, &Log);

	if (BP->Status == BS_Error)
	{
		FString Errors;
		for (const TSharedRef<FTokenizedMessage>& Msg : Log.Messages)
		{
			Errors += Msg->ToText().ToString() + TEXT("\n");
		}
		return TEXT("ERROR:\n") + Errors;
	}
	return (BP->Status == BS_UpToDateWithWarnings) ? TEXT("OK (warnings)") : TEXT("OK");
}

// ================= Nodes & wiring =================

FString UAgentBridgeBPLibrary::AddEventNode(const FString& BlueprintPath, const FString& EventName,
                                            int32 PosX, int32 PosY, const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	// Search the parent class first, then implemented interfaces --
	// interface events live on the interface class, not the parent.
	UClass* SourceClass = BP->ParentClass;
	UFunction* Fn = SourceClass->FindFunctionByName(FName(*EventName));
	if (!Fn)
	{
		for (const FBPInterfaceDescription& I : BP->ImplementedInterfaces)
		{
			if (I.Interface)
			{
				if (UFunction* IFn = I.Interface->FindFunctionByName(FName(*EventName)))
				{
					Fn = IFn;
					SourceClass = I.Interface;
					break;
				}
			}
		}
	}
	if (!Fn)
	{
		UE_LOG(LogAgentBridgeBP, Warning,
		       TEXT("No event '%s' on the parent class or implemented interfaces"), *EventName);
		return FString();
	}

	// New BPs come with pre-placed "ghost" event nodes (the greyed-out Tick /
	// BeginPlay). We MUST reuse those instead of spawning a duplicate --
	// two nodes for the same event fail compilation.
	for (UEdGraphNode* N : Graph->Nodes)
	{
		if (UK2Node_Event* Existing = Cast<UK2Node_Event>(N))
		{
			if (Existing->EventReference.GetMemberName() == Fn->GetFName())
			{
				const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Event ") + EventName));
				Existing->Modify();
				Existing->bOverrideFunction = true;
				Existing->NodePosX = PosX;
				Existing->NodePosY = PosY;
				FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
				return Existing->NodeGuid.ToString(EGuidFormats::Digits);
			}
		}
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Event ") + EventName));
	Graph->Modify();
	BP->Modify();

	UK2Node_Event* Node = NewObject<UK2Node_Event>(Graph);
	Node->CreateNewGuid();
	Node->EventReference.SetExternalMember(Fn->GetFName(), SourceClass);
	Node->bOverrideFunction = true; // Override the parent/interface event, not a custom event
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddCallFunctionNode(const FString& BlueprintPath, const FString& ClassName,
                                                   const FString& FunctionName, int32 PosX, int32 PosY,
                                                   const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	UClass* TargetClass = FindClassByName(ClassName);
	if (!TargetClass)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Class not found: %s"), *ClassName);
		return FString();
	}
	UFunction* Fn = TargetClass->FindFunctionByName(FName(*FunctionName));
	if (!Fn)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("%s has no function: %s"), *ClassName, *FunctionName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Node ") + FunctionName));
	Graph->Modify();
	BP->Modify();

	// The universal door: any reflected UFunction becomes a graph node.
	UK2Node_CallFunction* Node = NewObject<UK2Node_CallFunction>(Graph);
	Node->CreateNewGuid();
	Node->SetFromFunction(Fn);   // Pins are generated from the function signature
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddVariableNode(const FString& BlueprintPath, const FString& VarName,
                                               bool bIsSet, int32 PosX, int32 PosY,
                                               const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	// The variable must actually exist: declared on this BP, or inherited
	// (including native components like "PointLightComponent").
	const FName VarFName(*VarName);
	bool bSelfDeclared = false;
	for (const FBPVariableDescription& V : BP->NewVariables)
	{
		if (V.VarName == VarFName) { bSelfDeclared = true; break; }
	}
	UClass* SearchClass = BP->GeneratedClass ? BP->GeneratedClass : BP->ParentClass;
	if (!bSelfDeclared && !FindFProperty<FProperty>(SearchClass, VarFName))
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Variable does not exist: %s"), *VarName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Variable Node ") + VarName));
	Graph->Modify();
	BP->Modify();

	UK2Node_Variable* Node = bIsSet
		? static_cast<UK2Node_Variable*>(NewObject<UK2Node_VariableSet>(Graph))
		: static_cast<UK2Node_Variable*>(NewObject<UK2Node_VariableGet>(Graph));
	Node->CreateNewGuid();
	Node->VariableReference.SetSelfMember(VarFName);
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddBranchNode(const FString& BlueprintPath, int32 PosX, int32 PosY,
                                             const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Branch")));
	Graph->Modify();
	BP->Modify();

	UK2Node_IfThenElse* Node = NewObject<UK2Node_IfThenElse>(Graph);
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddInputKeyNode(const FString& BlueprintPath, const FString& KeyName,
                                               int32 PosX, int32 PosY, const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	const FKey Key(*KeyName);
	if (!Key.IsValid())
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Invalid key name: %s"), *KeyName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Input Key ") + KeyName));
	Graph->Modify();
	BP->Modify();

	UK2Node_InputKey* Node = NewObject<UK2Node_InputKey>(Graph);
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->InputKey = Key;       // set the key BEFORE pins are allocated
	Node->AllocateDefaultPins();

	// Input nodes change the class layout -> structural modification
	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddInterfaceMessageNode(const FString& BlueprintPath,
                                                       const FString& InterfacePath,
                                                       const FString& FunctionName,
                                                       int32 PosX, int32 PosY,
                                                       const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	UBlueprint* InterfaceBP = LoadBP(InterfacePath);
	if (!InterfaceBP || !InterfaceBP->GeneratedClass ||
	    !InterfaceBP->GeneratedClass->HasAnyClassFlags(CLASS_Interface))
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Not a Blueprint Interface: %s"), *InterfacePath);
		return FString();
	}
	UClass* IFace = InterfaceBP->GeneratedClass;
	UFunction* Fn = IFace->FindFunctionByName(FName(*FunctionName));
	if (!Fn)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Interface has no function: %s"), *FunctionName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Message ") + FunctionName));
	Graph->Modify();
	BP->Modify();

	UK2Node_Message* Node = NewObject<UK2Node_Message>(Graph);
	Node->FunctionReference.SetExternalMember(Fn->GetFName(), IFace);
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

namespace
{
	// The engine ships its standard macros (ForEachLoop, FlipFlop, Gate...)
	// as Blueprint Macro Library ASSETS -- scannable at runtime, no source
	// parsing needed. All three engine libraries are searched.
	const TCHAR* GMacroLibraryPaths[] = {
		TEXT("/Engine/EditorBlueprintResources/StandardMacros.StandardMacros"),
		TEXT("/Engine/EditorBlueprintResources/ActorMacros.ActorMacros"),
		TEXT("/Engine/EditorBlueprintResources/ActorComponentMacros.ActorComponentMacros"),
	};
}

FString UAgentBridgeBPLibrary::AddMacroNode(const FString& BlueprintPath, const FString& MacroName,
                                            int32 PosX, int32 PosY, const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	// Accept both "ForEachLoop" and the list_standard_macros format
	// "StandardMacros.ForEachLoop"
	FString BareName = MacroName;
	int32 DotIdx;
	if (BareName.FindChar(TEXT('.'), DotIdx))
	{
		BareName = BareName.Mid(DotIdx + 1);
	}

	UEdGraph* MacroGraph = nullptr;
	for (const TCHAR* Path : GMacroLibraryPaths)
	{
		if (UBlueprint* Macros = LoadObject<UBlueprint>(nullptr, Path))
		{
			for (UEdGraph* G : Macros->MacroGraphs)
			{
				if (G && G->GetName() == BareName) { MacroGraph = G; break; }
			}
		}
		if (MacroGraph) break;
	}
	if (!MacroGraph)
	{
		UE_LOG(LogAgentBridgeBP, Warning,
		       TEXT("No engine macro named '%s' (use list_standard_macros)"), *MacroName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Macro ") + MacroName));
	Graph->Modify();
	BP->Modify();

	UK2Node_MacroInstance* Node = NewObject<UK2Node_MacroInstance>(Graph);
	Node->SetMacroGraph(MacroGraph);
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

TArray<FString> UAgentBridgeBPLibrary::ListStandardMacros()
{
	TArray<FString> Out;
	for (const TCHAR* Path : GMacroLibraryPaths)
	{
		if (UBlueprint* Macros = LoadObject<UBlueprint>(nullptr, Path))
		{
			const FString Lib = Macros->GetName();
			for (UEdGraph* G : Macros->MacroGraphs)
			{
				if (G) Out.Add(Lib + TEXT(".") + G->GetName());
			}
		}
	}
	return Out;
}

FString UAgentBridgeBPLibrary::SpawnNodeByActionKey(const FString& BlueprintPath, const FString& ActionKey,
                                                    int32 PosX, int32 PosY, const FString& GraphName)
{
	if (ActionKey.IsEmpty()) return FString();
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	FBlueprintActionDatabase& Db = FBlueprintActionDatabase::Get();
	Db.RefreshAssetActions(BP);
	UBlueprintNodeSpawner* Found = nullptr;
	for (const auto& Pair : Db.GetAllActions())
	{
		for (UBlueprintNodeSpawner* Spawner : Pair.Value)
		{
			if (Spawner && Spawner->NodeClass &&
			    Spawner->NodeClass->IsChildOf(UK2Node::StaticClass()) &&
			    Spawner->GetSpawnerSignature().ToString() == ActionKey)
			{
				Found = Spawner;
				break;
			}
		}
		if (Found) break;
	}
	if (!Found)
	{
		UE_LOG(LogAgentBridgeBP, Warning,
		       TEXT("No action with that key (use dump_node_actions to search)"));
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Spawn Node (action)")));
	Graph->Modify();
	BP->Modify();

	IBlueprintNodeBinder::FBindingSet Bindings;
	UEdGraphNode* Node = Found->Invoke(Graph, Bindings,
		FVector2D(static_cast<float>(PosX), static_cast<float>(PosY)));
	if (!Node) return FString();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;

	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

TArray<FString> UAgentBridgeBPLibrary::DumpNodeActions(const FString& BlueprintPath, const FString& Filter)
{
	TArray<FString> Out;
	if (Filter.Len() < 2)
	{
		Out.Add(TEXT("ERROR: give a filter of at least 2 characters (the database has thousands of entries)"));
		return Out;
	}
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP)
	{
		Out.Add(TEXT("ERROR: blueprint not found"));
		return Out;
	}

	FBlueprintActionDatabase& Db = FBlueprintActionDatabase::Get();
	Db.RefreshAssetActions(BP);
	for (const auto& Pair : Db.GetAllActions())
	{
		for (UBlueprintNodeSpawner* Spawner : Pair.Value)
		{
			if (!Spawner || !Spawner->NodeClass ||
			    !Spawner->NodeClass->IsChildOf(UK2Node::StaticClass()))
			{
				continue;
			}
			const FString Menu = Spawner->DefaultMenuSignature.MenuName.ToString();
			const FString Cls = Spawner->NodeClass->GetName();
			if (Menu.Contains(Filter) || Cls.Contains(Filter))
			{
				Out.Add(Menu + TEXT(" | ") + Cls + TEXT(" | ") +
				        Spawner->GetSpawnerSignature().ToString());
				if (Out.Num() >= 200)
				{
					Out.Add(TEXT("...capped at 200; narrow the filter"));
					return Out;
				}
			}
		}
	}
	return Out;
}

FString UAgentBridgeBPLibrary::AddComponentBoundEvent(const FString& BlueprintPath,
                                                      const FString& ComponentName,
                                                      const FString& DelegateName,
                                                      int32 PosX, int32 PosY,
                                                      const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return FString();

	// The component must exist as a property on the generated class
	// (compile the BP after adding components, before calling this).
	UClass* OwnerClass = BP->GeneratedClass ? BP->GeneratedClass : BP->ParentClass;
	FObjectProperty* CompProp = FindFProperty<FObjectProperty>(OwnerClass, FName(*ComponentName));
	if (!CompProp)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("No component property '%s' (compiled?)"), *ComponentName);
		return FString();
	}

	// The delegate lives on the component's class, e.g.
	// OnComponentBeginOverlap on UPrimitiveComponent.
	FMulticastDelegateProperty* DelegateProp =
		FindFProperty<FMulticastDelegateProperty>(CompProp->PropertyClass, FName(*DelegateName));
	if (!DelegateProp)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Component class %s has no delegate '%s'"),
		       *CompProp->PropertyClass->GetName(), *DelegateName);
		return FString();
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Bind Event ") + DelegateName));
	Graph->Modify();
	BP->Modify();

	UK2Node_ComponentBoundEvent* Node = NewObject<UK2Node_ComponentBoundEvent>(Graph);
	Node->InitializeComponentBoundEventParams(CompProp, DelegateProp);
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	// Bound events change the class layout
	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

FString UAgentBridgeBPLibrary::AddCustomEventNode(const FString& BlueprintPath, const FString& EventName,
                                                  int32 PosX, int32 PosY, const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph || EventName.IsEmpty()) return FString();

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Add Custom Event ") + EventName));
	Graph->Modify();
	BP->Modify();

	UK2Node_CustomEvent* Node = NewObject<UK2Node_CustomEvent>(Graph);
	Node->CustomFunctionName = FBlueprintEditorUtils::FindUniqueKismetName(BP, EventName);
	Node->bIsEditable = true;
	Node->CreateNewGuid();
	Node->NodePosX = PosX;
	Node->NodePosY = PosY;
	Graph->AddNode(Node, false, false);
	Node->PostPlacedNewNode();
	Node->AllocateDefaultPins();

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(BP);
	return Node->NodeGuid.ToString(EGuidFormats::Digits);
}

bool UAgentBridgeBPLibrary::RemoveGraphNode(const FString& BlueprintPath, const FString& NodeGuid,
                                            const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return false;

	UEdGraphNode* Node = FindNodeByGuid(Graph, NodeGuid);
	if (!Node)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Node not found: %s"), *NodeGuid);
		return false;
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Remove Node")));
	Graph->Modify();
	BP->Modify();

	// Breaks all links, removes from the graph, notifies the blueprint
	FBlueprintEditorUtils::RemoveNode(BP, Node, /*bDontRecompile*/ true);
	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return true;
}

bool UAgentBridgeBPLibrary::ConnectPins(const FString& BlueprintPath,
                                        const FString& SrcNodeGuid, const FString& SrcPinName,
                                        const FString& DstNodeGuid, const FString& DstPinName,
                                        const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return false;

	UEdGraphNode* Src = FindNodeByGuid(Graph, SrcNodeGuid);
	UEdGraphNode* Dst = FindNodeByGuid(Graph, DstNodeGuid);
	if (!Src || !Dst) return false;

	UEdGraphPin* SrcPin = Src->FindPin(SrcPinName);
	UEdGraphPin* DstPin = Dst->FindPin(DstPinName);
	if (!SrcPin || !DstPin)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Pin not found (%s -> %s). Use list_node_pins for real names."),
		       *SrcPinName, *DstPinName);
		return false;
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Connect Pins")));
	Graph->Modify();
	BP->Modify();

	// The schema enforces the rules: incompatible types are rejected; convertible
	// ones (float<->double) get an automatic conversion node inserted.
	const bool bOk = Graph->GetSchema()->TryCreateConnection(SrcPin, DstPin);
	if (bOk) FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return bOk;
}

bool UAgentBridgeBPLibrary::SetPinDefault(const FString& BlueprintPath, const FString& NodeGuid,
                                          const FString& PinName, const FString& Value,
                                          const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return false;

	UEdGraphNode* Node = FindNodeByGuid(Graph, NodeGuid);
	if (!Node) return false;

	UEdGraphPin* Pin = Node->FindPin(PinName);
	if (!Pin || Pin->Direction != EGPD_Input)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Input pin not found: %s"), *PinName);
		return false;
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Set Pin Default")));
	Graph->Modify();
	BP->Modify();

	// Going through the schema behaves like typing the value in the editor:
	// validation + change notification included.
	Graph->GetSchema()->TrySetDefaultValue(*Pin, Value);
	FBlueprintEditorUtils::MarkBlueprintAsModified(BP);
	return true;
}

TArray<FString> UAgentBridgeBPLibrary::ListNodePins(const FString& BlueprintPath, const FString& NodeGuid,
                                                    const FString& GraphName)
{
	TArray<FString> Out;
	UBlueprint* BP = LoadBP(BlueprintPath);
	UEdGraph* Graph = ResolveGraph(BP, GraphName);
	if (!Graph) return Out;

	UEdGraphNode* Node = FindNodeByGuid(Graph, NodeGuid);
	if (!Node) return Out;

	for (UEdGraphPin* Pin : Node->Pins)
	{
		if (!Pin) continue;
		Out.Add(FString::Printf(TEXT("%s  %s  (%s%s%s)"),
			Pin->Direction == EGPD_Input ? TEXT("in ") : TEXT("out"),
			*Pin->PinName.ToString(),
			*Pin->PinType.PinCategory.ToString(),
			Pin->PinType.PinSubCategory.IsNone() ? TEXT("") : TEXT("/"),
			Pin->PinType.PinSubCategory.IsNone() ? TEXT("") : *Pin->PinType.PinSubCategory.ToString()));
	}
	return Out;
}

// ================= Reading =================

namespace
{
	FString PinTypeToString(const FEdGraphPinType& T)
	{
		FString S = T.PinCategory.ToString();
		if (!T.PinSubCategory.IsNone())
		{
			S += TEXT("/") + T.PinSubCategory.ToString();
		}
		if (T.PinSubCategoryObject.IsValid())
		{
			S += TEXT(":") + T.PinSubCategoryObject->GetName();
		}
		if (T.ContainerType == EPinContainerType::Array) S += TEXT("[]");
		return S;
	}

	FString JsonToString(const TSharedRef<FJsonObject>& Obj)
	{
		FString Out;
		const TSharedRef<TJsonWriter<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>> Writer =
			TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Out);
		FJsonSerializer::Serialize(Obj, Writer);
		return Out;
	}

	// Search every graph container a Blueprint has
	UEdGraph* FindAnyGraph(UBlueprint* BP, const FString& Name)
	{
		TArray<UEdGraph*> All;
		All.Append(BP->UbergraphPages);
		All.Append(BP->FunctionGraphs);
		All.Append(BP->MacroGraphs);
		All.Append(BP->DelegateSignatureGraphs);
		if (Name.IsEmpty())
		{
			return BP->UbergraphPages.Num() > 0 ? BP->UbergraphPages[0] : nullptr;
		}
		for (UEdGraph* G : All)
		{
			if (G && G->GetName() == Name) return G;
		}
		return nullptr;
	}
}

FString UAgentBridgeBPLibrary::GetBlueprintOverview(const FString& BlueprintPath)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP) return TEXT("{\"error\":\"blueprint not found\"}");

	const TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("blueprint"), BP->GetName());
	Root->SetStringField(TEXT("parent_class"),
		BP->ParentClass ? BP->ParentClass->GetName() : TEXT(""));

	// Implemented interfaces -- the key to cross-asset edits
	TArray<TSharedPtr<FJsonValue>> Ifaces;
	for (const FBPInterfaceDescription& I : BP->ImplementedInterfaces)
	{
		if (I.Interface)
		{
			Ifaces.Add(MakeShared<FJsonValueString>(I.Interface->GetName()));
		}
	}
	Root->SetArrayField(TEXT("interfaces"), Ifaces);

	// Variables declared on this BP
	TArray<TSharedPtr<FJsonValue>> Vars;
	for (const FBPVariableDescription& V : BP->NewVariables)
	{
		const TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
		J->SetStringField(TEXT("name"), V.VarName.ToString());
		J->SetStringField(TEXT("type"), PinTypeToString(V.VarType));
		J->SetBoolField(TEXT("instance_editable"),
			!(V.PropertyFlags & CPF_DisableEditOnInstance));
		J->SetStringField(TEXT("default"), V.DefaultValue);
		Vars.Add(MakeShared<FJsonValueObject>(J));
	}
	Root->SetArrayField(TEXT("variables"), Vars);

	// Components (SimpleConstructionScript)
	TArray<TSharedPtr<FJsonValue>> Comps;
	if (BP->SimpleConstructionScript)
	{
		for (const USCS_Node* N : BP->SimpleConstructionScript->GetAllNodes())
		{
			if (!N) continue;
			const TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			J->SetStringField(TEXT("name"), N->GetVariableName().ToString());
			J->SetStringField(TEXT("class"),
				N->ComponentClass ? N->ComponentClass->GetName() : TEXT(""));
			Comps.Add(MakeShared<FJsonValueObject>(J));
		}
	}
	Root->SetArrayField(TEXT("components"), Comps);

	// Graphs, with node counts so the agent can gauge complexity
	auto GraphArray = [](const TArray<UEdGraph*>& Graphs)
	{
		TArray<TSharedPtr<FJsonValue>> Arr;
		for (UEdGraph* G : Graphs)
		{
			if (!G) continue;
			const TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
			J->SetStringField(TEXT("name"), G->GetName());
			J->SetNumberField(TEXT("nodes"), G->Nodes.Num());
			Arr.Add(MakeShared<FJsonValueObject>(J));
		}
		return Arr;
	};
	Root->SetArrayField(TEXT("event_graphs"), GraphArray(BP->UbergraphPages));
	Root->SetArrayField(TEXT("function_graphs"), GraphArray(BP->FunctionGraphs));
	Root->SetArrayField(TEXT("macro_graphs"), GraphArray(BP->MacroGraphs));

	return JsonToString(Root);
}

FString UAgentBridgeBPLibrary::DumpGraph(const FString& BlueprintPath, const FString& GraphName)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP) return TEXT("{\"error\":\"blueprint not found\"}");

	UEdGraph* Graph = FindAnyGraph(BP, GraphName);
	if (!Graph) return TEXT("{\"error\":\"graph not found; check GetBlueprintOverview\"}");

	const TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("graph"), Graph->GetName());

	TArray<TSharedPtr<FJsonValue>> Nodes;
	for (UEdGraphNode* N : Graph->Nodes)
	{
		if (!N) continue;
		const TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
		J->SetStringField(TEXT("guid"), N->NodeGuid.ToString(EGuidFormats::Digits));
		J->SetStringField(TEXT("class"), N->GetClass()->GetName());
		J->SetStringField(TEXT("title"),
			N->GetNodeTitle(ENodeTitleType::ListView).ToString());
		J->SetNumberField(TEXT("x"), N->NodePosX);
		J->SetNumberField(TEXT("y"), N->NodePosY);
		if (!N->IsNodeEnabled()) J->SetBoolField(TEXT("disabled"), true);
		// Real UFunction name for call nodes -- display titles are ambiguous
		if (const UK2Node_CallFunction* CF = Cast<UK2Node_CallFunction>(N))
		{
			J->SetStringField(TEXT("function"),
				CF->FunctionReference.GetMemberName().ToString());
		}

		TArray<TSharedPtr<FJsonValue>> Pins;
		for (const UEdGraphPin* P : N->Pins)
		{
			if (!P) continue;
			const TSharedRef<FJsonObject> PJ = MakeShared<FJsonObject>();
			PJ->SetStringField(TEXT("name"), P->PinName.ToString());
			PJ->SetStringField(TEXT("dir"),
				P->Direction == EGPD_Input ? TEXT("in") : TEXT("out"));
			PJ->SetStringField(TEXT("type"), PinTypeToString(P->PinType));
			if (!P->DefaultValue.IsEmpty() && P->LinkedTo.Num() == 0)
			{
				PJ->SetStringField(TEXT("default"), P->DefaultValue);
			}
			if (P->LinkedTo.Num() > 0)
			{
				TArray<TSharedPtr<FJsonValue>> Links;
				for (const UEdGraphPin* L : P->LinkedTo)
				{
					if (L && L->GetOwningNode())
					{
						Links.Add(MakeShared<FJsonValueString>(
							L->GetOwningNode()->NodeGuid.ToString(EGuidFormats::Digits)
							+ TEXT(".") + L->PinName.ToString()));
					}
				}
				PJ->SetArrayField(TEXT("linked_to"), Links);
			}
			Pins.Add(MakeShared<FJsonValueObject>(PJ));
		}
		J->SetArrayField(TEXT("pins"), Pins);
		Nodes.Add(MakeShared<FJsonValueObject>(J));
	}
	Root->SetArrayField(TEXT("nodes"), Nodes);
	return JsonToString(Root);
}

// ================= Undo batch =================

bool UAgentBridgeBPLibrary::BeginUndoBatch(const FString& Label)
{
	if (!GEditor) return false;
	// UE transactions nest: individual FScopedTransactions inside this batch
	// fold into it, so the whole agent operation reverts with one Ctrl+Z.
	GEditor->BeginTransaction(TEXT("AgentBridge"),
		FText::FromString(Label.IsEmpty() ? FString(TEXT("Agent operation")) : Label), nullptr);
	return true;
}

bool UAgentBridgeBPLibrary::EndUndoBatch()
{
	if (!GEditor) return false;
	return GEditor->EndTransaction() >= 0;
}

FString UAgentBridgeBPLibrary::GetLastTransactionId()
{
	if (!GEditor || !GEditor->Trans) return FString();
	// Undo stack = queue[0 .. QueueLength - UndoCount); the top of the undo
	// stack is the last transaction that is still applied.
	const int32 Top = GEditor->Trans->GetQueueLength() - GEditor->Trans->GetUndoCount() - 1;
	if (Top < 0) return FString();
	const FTransaction* Tx = GEditor->Trans->GetTransaction(Top);
	return Tx ? Tx->GetId().ToString(EGuidFormats::Digits) : FString();
}

bool UAgentBridgeBPLibrary::UndoTransaction()
{
	if (!GEditor) return false;
	return GEditor->UndoTransaction();
}

bool UAgentBridgeBPLibrary::RedoTransaction()
{
	if (!GEditor) return false;
	return GEditor->RedoTransaction();
}

int32 UAgentBridgeBPLibrary::GetUndoStackDepth()
{
	if (!GEditor || !GEditor->Trans) return 0;
	// Applied transactions = queue length minus the ones already undone (redo side).
	return GEditor->Trans->GetQueueLength() - GEditor->Trans->GetUndoCount();
}

int32 UAgentBridgeBPLibrary::CountTransactionsAbove(const FString& MarkerId)
{
	if (!GEditor || !GEditor->Trans) return -1;
	const int32 Applied = GEditor->Trans->GetQueueLength() - GEditor->Trans->GetUndoCount();
	if (MarkerId.IsEmpty()) return Applied;
	// Walk down from the top of the applied range until the marker is found.
	for (int32 i = Applied - 1; i >= 0; --i)
	{
		const FTransaction* Tx = GEditor->Trans->GetTransaction(i);
		if (Tx && Tx->GetId().ToString(EGuidFormats::Digits) == MarkerId)
		{
			return Applied - 1 - i;
		}
	}
	return -1;   // marker gone: purged by the memory budget or the buffer was reset
}

bool UAgentBridgeBPLibrary::ImplementInterface(const FString& BlueprintPath, const FString& InterfacePath)
{
	UBlueprint* BP = LoadBP(BlueprintPath);
	if (!BP)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Blueprint not found: %s"), *BlueprintPath);
		return false;
	}

	UBlueprint* InterfaceBP = LoadBP(InterfacePath);
	if (!InterfaceBP || !InterfaceBP->GeneratedClass ||
	    !InterfaceBP->GeneratedClass->HasAnyClassFlags(CLASS_Interface))
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Not a Blueprint Interface: %s"), *InterfacePath);
		return false;
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Implement Interface")));
	BP->Modify();

	const bool bOk = FBlueprintEditorUtils::ImplementNewInterface(
		BP, InterfaceBP->GeneratedClass->GetClassPathName());
	if (bOk)
	{
		FKismetEditorUtilities::CompileBlueprint(BP);
	}
	return bOk;
}

// 3.6b (2026-09-10): the child Blueprint's InheritableComponentHandler holds one
// override template per inherited SCS component; the editor's Details panel
// creates it the same way (SubobjectData.cpp: GetObjectForBlueprint). The
// property is written with the reflection importer, the text form Blueprint
// variable defaults use, wrapped in PreEditChange/PostEditChange like a panel edit.
FString UAgentBridgeBPLibrary::OverrideInheritedComponentProperty(const FString& ChildBlueprintPath,
                                                                  const FString& ComponentVariableName,
                                                                  const FString& PropertyName,
                                                                  const FString& ValueAsString)
{
	UBlueprint* ChildBP = LoadBP(ChildBlueprintPath);
	if (!ChildBP)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Blueprint not found: %s"), *ChildBlueprintPath);
		return TEXT("unknown Blueprint: ") + ChildBlueprintPath;
	}

	// The inherited node: walk the parent Blueprint classes (nearest first) and
	// look the variable name up in each one's SimpleConstructionScript.
	const FName VarName(*ComponentVariableName);
	USCS_Node* SCSNode = nullptr;
	for (UClass* C = ChildBP->ParentClass; C && !SCSNode; C = C->GetSuperClass())
	{
		UBlueprintGeneratedClass* BPGC = Cast<UBlueprintGeneratedClass>(C);
		if (BPGC && BPGC->SimpleConstructionScript)
		{
			SCSNode = BPGC->SimpleConstructionScript->FindSCSNode(VarName);
		}
	}
	if (!SCSNode)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("No inherited SCS component '%s' above %s"),
		       *ComponentVariableName, *ChildBP->GetName());
		return FString::Printf(TEXT("unknown component: no parent Blueprint of %s adds a component named '%s' "
		                            "(native components are not overridable this way; check get_blueprint_overview of the parent)"),
		                       *ChildBP->GetName(), *ComponentVariableName);
	}

	const FComponentKey Key(SCSNode);
	if (!Key.IsValid() || !ChildBP->ParentClass || !ChildBP->ParentClass->IsChildOf(Key.GetComponentOwner()))
	{
		return TEXT("unknown component: the SCS node of '") + ComponentVariableName + TEXT("' has no owner class");
	}

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Override Component ") + ComponentVariableName));
	ChildBP->Modify();

	UInheritableComponentHandler* Handler = ChildBP->GetInheritableComponentHandler(/*bCreateIfNecessary*/ true);
	if (!Handler)
	{
		return TEXT("the child Blueprint has no InheritableComponentHandler");
	}
	UActorComponent* Template = Handler->GetOverridenComponentTemplate(Key);
	if (!Template)
	{
		Template = Handler->CreateOverridenComponentTemplate(Key);
	}
	if (!Template)
	{
		return TEXT("could not create the override template for '") + ComponentVariableName + TEXT("' (see Output Log)");
	}

	FProperty* Prop = FindFProperty<FProperty>(Template->GetClass(), FName(*PropertyName));
	if (!Prop)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("%s has no property '%s'"), *Template->GetClass()->GetName(), *PropertyName);
		return FString::Printf(TEXT("unknown property: %s has no property '%s'"),
		                       *Template->GetClass()->GetName(), *PropertyName);
	}

	Template->Modify();
	Template->PreEditChange(Prop);
	void* ValuePtr = Prop->ContainerPtrToValuePtr<void>(Template);
	const TCHAR* End = Prop->ImportText_Direct(*ValueAsString, ValuePtr, Template, PPF_None);
	FPropertyChangedEvent Changed(Prop, EPropertyChangeType::ValueSet);
	Template->PostEditChangeProperty(Changed);
	if (!End)
	{
		UE_LOG(LogAgentBridgeBP, Warning, TEXT("Import failed: %s.%s = '%s'"),
		       *Template->GetClass()->GetName(), *PropertyName, *ValueAsString);
		return FString::Printf(TEXT("import failure: '%s' is not a valid %s for %s.%s"),
		                       *ValueAsString, *Prop->GetCPPType(), *Template->GetClass()->GetName(), *PropertyName);
	}

	// A new override template changes what instances are built from
	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(ChildBP);
	return FString();
}

FString UAgentBridgeBPLibrary::DumpMaterialGraph(const FString& MaterialPath)
{
	UMaterial* Mat = LoadObject<UMaterial>(nullptr, *MaterialPath);
	if (!Mat) return TEXT("{\"error\":\"material not found (note: instances need their parent's path)\"}");

	const TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("material"), Mat->GetName());

	// Every expression node, orphans included
	TArray<TSharedPtr<FJsonValue>> Exprs;
	for (UMaterialExpression* E : Mat->GetExpressions())
	{
		if (!E) continue;
		const TSharedRef<FJsonObject> J = MakeShared<FJsonObject>();
		J->SetStringField(TEXT("name"), E->GetName());
		J->SetStringField(TEXT("class"), E->GetClass()->GetName());
		J->SetNumberField(TEXT("x"), E->MaterialExpressionEditorX);
		J->SetNumberField(TEXT("y"), E->MaterialExpressionEditorY);
		const FName ParamName = E->GetParameterName();
		if (!ParamName.IsNone())
		{
			J->SetStringField(TEXT("parameter"), ParamName.ToString());
		}

		// Input connections: which expression feeds each input pin
		TArray<TSharedPtr<FJsonValue>> Inputs;
		for (int32 i = 0; ; ++i)
		{
			FExpressionInput* In = E->GetInput(i);
			if (!In) break;
			if (In->Expression)
			{
				const TSharedRef<FJsonObject> IJ = MakeShared<FJsonObject>();
				IJ->SetStringField(TEXT("input"), E->GetInputName(i).ToString());
				IJ->SetStringField(TEXT("from"), In->Expression->GetName());
				IJ->SetNumberField(TEXT("from_output"), In->OutputIndex);
				Inputs.Add(MakeShared<FJsonValueObject>(IJ));
			}
		}
		if (Inputs.Num() > 0) J->SetArrayField(TEXT("inputs"), Inputs);
		Exprs.Add(MakeShared<FJsonValueObject>(J));
	}
	Root->SetArrayField(TEXT("expressions"), Exprs);

	// Which expressions feed the material's output properties
	TArray<TSharedPtr<FJsonValue>> Outputs;
	if (UMaterialEditorOnlyData* Ed = Mat->GetEditorOnlyData())
	{
		auto AddOut = [&Outputs](const TCHAR* Prop, const FExpressionInput& In)
		{
			if (In.Expression)
			{
				const TSharedRef<FJsonObject> OJ = MakeShared<FJsonObject>();
				OJ->SetStringField(TEXT("property"), Prop);
				OJ->SetStringField(TEXT("from"), In.Expression->GetName());
				OJ->SetNumberField(TEXT("from_output"), In.OutputIndex);
				Outputs.Add(MakeShared<FJsonValueObject>(OJ));
			}
		};
		AddOut(TEXT("BaseColor"), Ed->BaseColor);
		AddOut(TEXT("EmissiveColor"), Ed->EmissiveColor);
		AddOut(TEXT("Metallic"), Ed->Metallic);
		AddOut(TEXT("Roughness"), Ed->Roughness);
		AddOut(TEXT("Specular"), Ed->Specular);
		AddOut(TEXT("Opacity"), Ed->Opacity);
		AddOut(TEXT("OpacityMask"), Ed->OpacityMask);
		AddOut(TEXT("Normal"), Ed->Normal);
	}
	Root->SetArrayField(TEXT("outputs"), Outputs);

	return JsonToString(Root);
}

bool UAgentBridgeBPLibrary::SetFloatCurveKeys(const FString& CurvePath, const TArray<float>& Times,
                                              const TArray<float>& Values)
{
	if (Times.Num() != Values.Num() || Times.Num() == 0) return false;
	UCurveFloat* Curve = LoadObject<UCurveFloat>(nullptr, *CurvePath);
	if (!Curve) return false;

	const FScopedTransaction Tx(FText::FromString(TEXT("AgentBridge: Set Curve Keys")));
	Curve->Modify();
	Curve->FloatCurve.Reset();
	for (int32 i = 0; i < Times.Num(); ++i)
	{
		Curve->FloatCurve.AddKey(Times[i], Values[i]);
	}
	Curve->MarkPackageDirty();
	return true;
}

TArray<FString> UAgentBridgeBPLibrary::GetFloatCurveKeys(const FString& CurvePath)
{
	TArray<FString> Out;
	UCurveFloat* Curve = LoadObject<UCurveFloat>(nullptr, *CurvePath);
	if (!Curve) return Out;
	for (const FRichCurveKey& Key : Curve->FloatCurve.GetConstRefOfKeys())
	{
		Out.Add(FString::Printf(TEXT("%g=%g"), Key.Time, Key.Value));
	}
	return Out;
}

int32 UAgentBridgeBPLibrary::FixupRedirectors(const FString& FolderPath)
{
	// 1. Find all redirectors under the folder via the asset registry
	FAssetRegistryModule& ARM =
		FModuleManager::LoadModuleChecked<FAssetRegistryModule>("AssetRegistry");
	FARFilter Filter;
	Filter.bRecursivePaths = true;
	Filter.PackagePaths.Add(FName(*FolderPath));
	Filter.ClassPaths.Add(UObjectRedirector::StaticClass()->GetClassPathName());
	TArray<FAssetData> Found;
	ARM.Get().GetAssets(Filter, Found);

	TArray<UObjectRedirector*> Redirectors;
	for (const FAssetData& AD : Found)
	{
		if (UObjectRedirector* R = Cast<UObjectRedirector>(AD.GetAsset()))
		{
			Redirectors.Add(R);
		}
	}
	if (Redirectors.Num() == 0) return 0;

	// 2. Same call the Content Browser's "Fix Up Redirectors" uses:
	// rewrites referencing packages to the new paths, deletes the redirectors.
	FAssetToolsModule& ATM = FModuleManager::LoadModuleChecked<FAssetToolsModule>("AssetTools");
	ATM.Get().FixupReferencers(Redirectors, /*bCheckoutDialogPrompt*/ false);
	return Redirectors.Num();
}

// ================= Monitor =================

void UAgentBridgeBPLibrary::MonitorShow()
{
	FAgentBridgeMonitor::Show();
}

void UAgentBridgeBPLibrary::MonitorLog(const FString& Message)
{
	FAgentBridgeMonitor::AppendActivity(TEXT("agent: ") + Message);
}

void UAgentBridgeBPLibrary::MonitorSetTasks(const FString& TasksJson)
{
	FAgentBridgeMonitor::SetTasksJson(TasksJson);
}
