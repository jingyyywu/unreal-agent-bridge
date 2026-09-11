// AgentBridgeBPLibrary -- Blueprint authoring library.
//
// Key mechanism: static UFUNCTIONs on a UBlueprintFunctionLibrary are exposed to
// Python automatically by the reflection system (unreal.AgentBridgeBPLibrary.
// create_blueprint_asset(...)) -- no binding code required. This is the same
// reflection substrate that powers BP nodes and the Layer 1 catalog.

#pragma once

#include "Kismet/BlueprintFunctionLibrary.h"
#include "AgentBridgeBPLibrary.generated.h"

UCLASS()
class AGENTBRIDGE_API UAgentBridgeBPLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Create a new Blueprint asset under a Content path. The asset exists in memory
	 * (dirty) until it is saved with agent_bridge_assets.save_new; nothing is written
	 * to disk here. Refused when the package already exists on disk or in memory.
	 * @param FolderPath      e.g. "/Game/Generated"
	 * @param AssetName       e.g. "BP_BlinkingLight"
	 * @param ParentClassName e.g. "Actor", "PointLight"
	 * @return Object path ("/Game/Generated/BP_X.BP_X") on success, empty on failure.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString CreateBlueprintAsset(const FString& FolderPath, const FString& AssetName,
	                                    const FString& ParentClassName);

	/**
	 * Harvest components from level actors into a new Blueprint asset -- the editor's
	 * native "Convert Selection to Blueprint Class (harvest components)" path
	 * (FKismetEditorUtilities::HarvestBlueprintFromActors). Handles static meshes,
	 * skeletal meshes, material overrides and transforms exactly like the manual action.
	 *
	 * @param FolderPath      e.g. "/Game/Generated"
	 * @param AssetName       e.g. "BP_Videoboard"
	 * @param ActorRefs       Level actors: full object path (preferred, unique --
	 *                        actor.get_path_name()) or actor label (must match
	 *                        exactly one actor in the world).
	 * @param ParentClassName Parent class of the new BP (e.g. "Actor", or any
	 *                        project/plugin actor class resolvable by name).
	 * @param bReplaceActors  If true (default) the source actors are removed and
	 *                        replaced with a single instance of the new Blueprint.
	 * The new Blueprint is not written to disk (save it with save_new).
	 * @return Object path of the new Blueprint, empty on failure (reason in log).
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString HarvestActorsToBlueprint(const FString& FolderPath, const FString& AssetName,
	                                        const TArray<FString>& ActorRefs,
	                                        const FString& ParentClassName,
	                                        bool bReplaceActors = true);

	/**
	 * Add a member variable to a Blueprint.
	 *
	 * @param TypeName Full type grammar:
	 *   Basics:     bool, byte, int, int64, float (=double), name, string, text
	 *   Structs:    vector, vector2d, rotator, transform, linearcolor, color,
	 *               or generic struct:<StructName>
	 *   References: actor, object:<Class>, class:<Class>,
	 *               softobject:<Class>, softclass:<Class>
	 *   Enums:      enum:<EnumName>  (e.g. enum:ELightUnits)
	 *   Containers: array:<inner>, set:<inner>, map:<key>,<value>
	 *               (e.g. "array:vector", "map:string,float"; container
	 *               defaults are not supported -- pass "" as DefaultValue)
	 *
	 * @param bInstanceEditable Per-variable decision, no blanket default: enable it
	 *        only for knobs the user should tweak per-instance in the level
	 *        (frequency / color / speed). Internal state stays false -- flooding
	 *        the Details panel with irrelevant entries hurts usability.
	 *        This judgment rule lives in the Layer 2 conventions.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool AddVariable(const FString& BlueprintPath, const FString& VarName,
	                        const FString& TypeName, const FString& DefaultValue,
	                        bool bInstanceEditable = false);

	/**
	 * Compile a Blueprint. Returns "OK" / "OK (warnings)" / an error summary.
	 * Compilation is the validator of BP authoring -- the graph world's compiler errors.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString CompileBP(const FString& BlueprintPath);

	// ================= Nodes & wiring =================
	//
	// Every door below takes a trailing optional GraphName (2026-09-10, 3.6a):
	//   ""  = the EventGraph (the default, unchanged behaviour)
	//   otherwise a function graph (UserConstructionScript included), macro
	//   graph or delegate signature graph of this Blueprint by name, resolved
	//   exactly like DumpGraph; names come from GetBlueprintOverview.
	// Node GUIDs are looked up in the named graph only: wire, default and list
	// with the same GraphName the node was created with. Event-style nodes
	// (events, custom events, input keys, bound events) belong in an event
	// graph; placed elsewhere the compiler reports it.

	/**
	 * Add an event node (e.g. "ReceiveTick", "ReceiveBeginPlay" -- shown in BP as
	 * Event Tick etc.). Reuses an existing ghost node of the same event if present
	 * (a duplicate event would fail compilation).
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name (see the section note).
	 * @return Node GUID (used to address the node when wiring), empty on failure.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddEventNode(const FString& BlueprintPath, const FString& EventName,
	                            int32 PosX, int32 PosY, const FString& GraphName = TEXT(""));

	/**
	 * Generic function-call node -- ~90% of BP nodes are this class under the hood.
	 * Any reflected UFunction can become a node ("the universal door").
	 * @param ClassName Owning class, e.g. "KismetMathLibrary", "Actor", "LightComponent"
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name (e.g. "UserConstructionScript").
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddCallFunctionNode(const FString& BlueprintPath, const FString& ClassName,
	                                   const FString& FunctionName, int32 PosX, int32 PosY,
	                                   const FString& GraphName = TEXT(""));

	/**
	 * Variable get/set node (bIsSet=false to read, true to write). Works for variables
	 * declared on this BP and for inherited properties -- including inherited native
	 * components (e.g. "PointLightComponent"), whose getter output can then be wired
	 * into a function node's "self" pin for component-level calls.
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddVariableNode(const FString& BlueprintPath, const FString& VarName,
	                               bool bIsSet, int32 PosX, int32 PosY,
	                               const FString& GraphName = TEXT(""));

	/**
	 * Branch (if/else) node -- control flow. Pins: execute, Condition, Then, Else.
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddBranchNode(const FString& BlueprintPath, int32 PosX, int32 PosY,
	                             const FString& GraphName = TEXT(""));

	/**
	 * Keyboard/mouse input event node (e.g. KeyName "T"). Pins: Pressed, Released,
	 * Key. The owning actor must receive input -- pawns do by default; plain
	 * actors need EnableInput(GetPlayerController) on BeginPlay first.
	 * @param GraphName "" = the EventGraph; else an event graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddInputKeyNode(const FString& BlueprintPath, const FString& KeyName,
	                               int32 PosX, int32 PosY, const FString& GraphName = TEXT(""));

	/**
	 * Interface message call node: call an interface function ON another object
	 * (silently does nothing if the target doesn't implement it). This is the
	 * CALLER side; the receiver side is AddEventNode on an implementing BP.
	 * Pins: execute, then, self (the target object), plus the function's params.
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddInterfaceMessageNode(const FString& BlueprintPath,
	                                       const FString& InterfacePath,
	                                       const FString& FunctionName,
	                                       int32 PosX, int32 PosY,
	                                       const FString& GraphName = TEXT(""));

	/**
	 * Place a standard macro node by name: "ForEachLoop", "ForLoop",
	 * "WhileLoop", "FlipFlop", "Gate", "DoOnce", "DoN", "MultiGate",
	 * "IsValid", "ForEachLoopWithBreak", "ForLoopWithBreak"...
	 * The full list comes from ListStandardMacros.
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddMacroNode(const FString& BlueprintPath, const FString& MacroName,
	                            int32 PosX, int32 PosY, const FString& GraphName = TEXT(""));

	/** Enumerate every macro in the engine's StandardMacros library. */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static TArray<FString> ListStandardMacros();

	/**
	 * The completeness door: spawn ANY placeable node via the editor's action
	 * database (the same data behind the right-click palette). Find keys with
	 * DumpNodeActions. Prefer the dedicated Add*Node doors when one exists --
	 * they validate more; this is the long-tail fallback.
	 * @param GraphName "" = the EventGraph; else a graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString SpawnNodeByActionKey(const FString& BlueprintPath, const FString& ActionKey,
	                                    int32 PosX, int32 PosY, const FString& GraphName = TEXT(""));

	/**
	 * Scan the action database: returns "menu name | node class | action key"
	 * lines for every placeable node whose menu name or class contains Filter
	 * (case-insensitive). Empty filter is rejected (thousands of entries);
	 * results cap at 200.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static TArray<FString> DumpNodeActions(const FString& BlueprintPath, const FString& Filter);

	/**
	 * Bind a component's dynamic multicast delegate as an event node --
	 * e.g. AddComponentBoundEvent(bp, "Trigger", "OnComponentBeginOverlap").
	 * This is the idiomatic proximity/collision pattern (see
	 * conventions/bp_idioms.md). The component must exist on the BP (SCS).
	 * @param GraphName "" = the EventGraph; else an event graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddComponentBoundEvent(const FString& BlueprintPath,
	                                      const FString& ComponentName,
	                                      const FString& DelegateName,
	                                      int32 PosX, int32 PosY,
	                                      const FString& GraphName = TEXT(""));

	/**
	 * Custom event node (callable from this BP or via refs). Name must be unique.
	 * @param GraphName "" = the EventGraph; else an event graph of this BP by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString AddCustomEventNode(const FString& BlueprintPath, const FString& EventName,
	                                  int32 PosX, int32 PosY, const FString& GraphName = TEXT(""));

	/**
	 * Remove a node from a graph by GUID (breaks its links first).
	 * Core editing primitive for reworking existing Blueprints.
	 * @param GraphName "" = the EventGraph; else the graph that holds the node, by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool RemoveGraphNode(const FString& BlueprintPath, const FString& NodeGuid,
	                            const FString& GraphName = TEXT(""));

	/**
	 * Wire SrcNode.SrcPin -> DstNode.DstPin. Used for both exec and data links.
	 * @param GraphName "" = the EventGraph; else the graph that holds both nodes, by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool ConnectPins(const FString& BlueprintPath,
	                        const FString& SrcNodeGuid, const FString& SrcPinName,
	                        const FString& DstNodeGuid, const FString& DstPinName,
	                        const FString& GraphName = TEXT(""));

	/**
	 * Set the literal default value of an unconnected input pin (numbers, strings,
	 * enum names). Goes through the schema so validation and change notification
	 * behave like typing the value in the editor.
	 * @param GraphName "" = the EventGraph; else the graph that holds the node, by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool SetPinDefault(const FString& BlueprintPath, const FString& NodeGuid,
	                          const FString& PinName, const FString& Value,
	                          const FString& GraphName = TEXT(""));

	/**
	 * List all pins of a node as "direction  name  (type)". Pin names are the most
	 * fragile part of BP authoring -- this is the agent's eyes; check here first
	 * whenever a connection fails.
	 * @param GraphName "" = the EventGraph; else the graph that holds the node, by name.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static TArray<FString> ListNodePins(const FString& BlueprintPath, const FString& NodeGuid,
	                                    const FString& GraphName = TEXT(""));

	// ================= Reading (understand existing Blueprints) =================

	/**
	 * One-call summary of an existing Blueprint, as a JSON string:
	 * parent class, implemented interfaces, variables (name/type/instance-editable),
	 * components (SCS), function graphs, macro graphs, event graphs with node
	 * counts. The agent's first move before editing anything it didn't create.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString GetBlueprintOverview(const FString& BlueprintPath);

	/**
	 * Full dump of one graph as a JSON string: every node (guid, class, title,
	 * position, enabled; plus `function` -- the real UFunction name -- for
	 * call-function nodes, since display titles like "float * float" are
	 * ambiguous for machines) with its pins (direction, name, type, default
	 * value, connections). GraphName "" = the main EventGraph; otherwise any
	 * event / function / macro graph name from GetBlueprintOverview.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString DumpGraph(const FString& BlueprintPath, const FString& GraphName);

	// ================= Undo (human-in-the-loop safety) =================

	/**
	 * Group every following bridge write into ONE editor undo step, until
	 * EndUndoBatch. Usage: begin_undo_batch("Agent: blinking light"), do the
	 * whole recipe, end_undo_batch() -- the user reverts the entire agent
	 * operation with a single Ctrl+Z. Individual writes are transacted even
	 * without a batch; the batch folds them together.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool BeginUndoBatch(const FString& Label);

	/** Close the undo batch opened by BeginUndoBatch. Always pair the calls. */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool EndUndoBatch();

	/**
	 * Id (GUID string) of the transaction currently on top of the undo stack,
	 * empty if the stack is empty. Use as a marker: record it, do work, then
	 * UndoTransaction() until the id equals the marker again.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString GetLastTransactionId();

	/** Undo the transaction on top of the undo stack (same as Ctrl+Z). */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool UndoTransaction();

	/** Redo the last undone transaction (same as Ctrl+Y). */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool RedoTransaction();

	/**
	 * Number of applied transactions on the undo stack right now (how many
	 * Ctrl+Z presses are possible). A difference of two readings is NOT a
	 * reliable count of what happened in between: the buffer silently drops
	 * its oldest entries when it exceeds its memory budget, and a map load
	 * or PIE can reset it. Use CountTransactionsAbove for "how many Ctrl+Z
	 * back to a marker".
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static int32 GetUndoStackDepth();

	/**
	 * Applied transactions above the one whose id (from GetLastTransactionId)
	 * is MarkerId: exactly how many Ctrl+Z presses return to the marker.
	 * Empty MarkerId = the stack was empty when the marker was taken, so every
	 * applied transaction counts. -1 = the marker is no longer on the stack
	 * (dropped by the memory budget, or the buffer was reset): then nobody
	 * can say, and callers must not undo blindly.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static int32 CountTransactionsAbove(const FString& MarkerId);

	/**
	 * Make a Blueprint implement a Blueprint Interface (Class Settings ->
	 * Implemented Interfaces, done programmatically). After this, the
	 * interface's functions can be added as event nodes via AddEventNode
	 * (which searches implemented interfaces as well as the parent class).
	 * @param InterfacePath object path of the interface asset,
	 *        e.g. "/Game/Generated/BPI_Interactable.BPI_Interactable"
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool ImplementInterface(const FString& BlueprintPath, const FString& InterfacePath);

	/**
	 * Override one property of an INHERITED component on a child Blueprint
	 * (3.6b, 2026-09-10): what the Details panel does when you edit a component
	 * that a parent Blueprint added in its Components panel. The child keeps a
	 * per-component override template in its InheritableComponentHandler; the
	 * parent's template is untouched, so siblings are not affected. Native
	 * (C++) components are not SCS nodes: set those on the child's CDO instead.
	 *
	 * @param ChildBlueprintPath    object path of the child Blueprint
	 * @param ComponentVariableName the component's variable name in the parent
	 *                              Blueprint's Components panel (e.g. "Mesh")
	 * @param PropertyName          a reflected property of that component class
	 *                              (e.g. "StaticMesh", "RelativeScale3D")
	 * @param ValueAsString         the value in the engine's text form, the same
	 *                              syntax as a Blueprint variable default: numbers,
	 *                              "True", "(X=1,Y=2,Z=3)", or an object path
	 *                              such as "/Game/Meshes/SM_Rock.SM_Rock"
	 * @return "" on success, else the reason (unknown Blueprint, unknown component,
	 *         unknown property, import failure). Compile the child afterwards.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge|Blueprint")
	static FString OverrideInheritedComponentProperty(const FString& ChildBlueprintPath,
	                                                  const FString& ComponentVariableName,
	                                                  const FString& PropertyName,
	                                                  const FString& ValueAsString);

	/**
	 * Full dump of a Material's expression graph as JSON: every expression
	 * (name, class, position, parameter name if any) with its input
	 * connections, plus which expressions feed the material output properties
	 * (BaseColor, Emissive, ...). The material-side counterpart of DumpGraph --
	 * the agent's eyes before editing an existing material. (Python can only
	 * trace CONNECTED nodes backwards from outputs; this sees everything,
	 * orphans included.)
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static FString DumpMaterialGraph(const FString& MaterialPath);

	/**
	 * Replace all keys of a float curve asset (UCurveFloat). Times and Values
	 * must be the same length. Curve KEY editing is not exposed to Python by
	 * the engine -- this door fills that gap.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static bool SetFloatCurveKeys(const FString& CurvePath, const TArray<float>& Times,
	                              const TArray<float>& Values);

	/** Read back a float curve's keys as "time=value" strings. */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static TArray<FString> GetFloatCurveKeys(const FString& CurvePath);

	/**
	 * Find every ObjectRedirector under a folder and fix up its referencers
	 * (rewrites referencing packages to the new path, then deletes the
	 * redirector) -- the programmatic version of Content Browser's
	 * right-click "Fix Up Redirectors". Not exposed to Python by the engine,
	 * hence this door.
	 * @return number of redirectors fixed.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static int32 FixupRedirectors(const FString& FolderPath);

	// ================= Monitor (agent observability) =================

	/** Open/focus the "Agent Bridge Monitor" tab. Call at the start of a task. */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static void MonitorShow();

	/** Post a human-readable progress line to the monitor's ACTIVITY pane. */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static void MonitorLog(const FString& Message);

	/**
	 * Replace the monitor's task list. Takes a JSON array:
	 *   [{"label": "Organize /Game/Props into folders", "status": "active"}, ...]
	 * Statuses: pending (grey dot) / active (spinner) / done (green check) /
	 * waiting (yellow -- a confirmation question is pending) / failed (red X).
	 *
	 * CONTENT RULE (see skills/conventions/monitor.md): labels describe
	 * operations on the USER'S project, in the user's language. Never post
	 * internal/meta work (plugin development, skill-file updates, catalog
	 * scans) -- the user should see what happens to THEIR assets, nothing else.
	 */
	UFUNCTION(BlueprintCallable, Category = "AgentBridge")
	static void MonitorSetTasks(const FString& TasksJson);
};
