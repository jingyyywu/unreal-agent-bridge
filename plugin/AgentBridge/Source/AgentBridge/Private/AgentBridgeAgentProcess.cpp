#include "AgentBridgeAgentProcess.h"

#include "Misc/Paths.h"
#include "HAL/PlatformTime.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonSerializer.h"

static constexpr double AGENT_STOP_GRACE_SECONDS = 5.0;   // after RequestStop: terminate when still alive

FAgentBridgeAgentProcess::~FAgentBridgeAgentProcess()
{
	Kill();
}

bool FAgentBridgeAgentProcess::Start(const FString& Python, const FString& Script, const FString& WorkingDir, const FString& Model, FString& OutError)
{
	if (Proc.IsValid())
	{
		OutError = TEXT("an agent process is already running");
		return false;
	}
	if (!FPaths::FileExists(Python))
	{
		OutError = FString::Printf(TEXT("Python executable not found: %s"), *Python);
		return false;
	}
	if (!FPaths::FileExists(Script))
	{
		OutError = FString::Printf(TEXT("agent script not found: %s"), *Script);
		return false;
	}
	FString ScriptPath = Script;
	FPaths::MakePlatformFilename(ScriptPath);
	// -X utf8: UTF-8 on both pipes whatever the console code page; -u: unbuffered
	// stdout, so each JSON line reaches us as soon as the child prints it.
	return StartCommand(Python, FString::Printf(TEXT("-X utf8 -u \"%s\" --model \"%s\""), *ScriptPath, *Model), WorkingDir, OutError);
}

bool FAgentBridgeAgentProcess::StartCommand(const FString& Exe, const FString& Parms, const FString& WorkingDir, FString& OutError)
{
	if (Proc.IsValid())
	{
		OutError = TEXT("a process is already running");
		return false;
	}
	if (!FPaths::FileExists(Exe))
	{
		OutError = FString::Printf(TEXT("executable not found: %s"), *Exe);
		return false;
	}
	if (!FPaths::DirectoryExists(WorkingDir))
	{
		OutError = FString::Printf(TEXT("working directory not found: %s"), *WorkingDir);
		return false;
	}

	// stdout: the child writes, we read (our read end must not be inherited).
	// stdin: we write, the child reads (bWritePipeLocal: our write end must not
	// be inherited, otherwise the child would never see EOF when we close it).
	if (!FPlatformProcess::CreatePipe(StdoutRead, StdoutWrite, /*bWritePipeLocal*/ false))
	{
		StdoutRead = StdoutWrite = nullptr;
		OutError = TEXT("could not create the stdout pipe");
		return false;
	}
	if (!FPlatformProcess::CreatePipe(StdinRead, StdinWrite, /*bWritePipeLocal*/ true))
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		StdoutRead = StdoutWrite = StdinRead = StdinWrite = nullptr;
		OutError = TEXT("could not create the stdin pipe");
		return false;
	}

	// Backslashes for CreateProcess; the working directory too.
	FString ExePath = Exe, WorkDir = WorkingDir;
	FPaths::MakePlatformFilename(ExePath);
	FPaths::MakePlatformFilename(WorkDir);

	Pid = 0;
	Proc = FPlatformProcess::CreateProc(*ExePath, *Parms,
		/*bLaunchDetached*/ false, /*bLaunchHidden*/ true, /*bLaunchReallyHidden*/ true,
		&Pid, /*PriorityModifier*/ 0, *WorkDir,
		/*PipeWriteChild (the child's stdout)*/ StdoutWrite,
		/*PipeReadChild (the child's stdin)*/ StdinRead);
	if (!Proc.IsValid())
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
		StdoutRead = StdoutWrite = StdinRead = StdinWrite = nullptr;
		OutError = FString::Printf(TEXT("the process could not be created (\"%s\" %s)"), *ExePath, *Parms);
		return false;
	}
	Tail.Reset();
	bStopRequested = false;
	bTerminated = false;
	StopRequestedAt = 0.0;
	return true;
}

bool FAgentBridgeAgentProcess::Send(const FString& Text)
{
	if (!Proc.IsValid() || StdinWrite == nullptr)
	{
		return false;
	}
	const TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
	Obj->SetStringField(TEXT("text"), Text);
	FString Line;
	const TSharedRef<TJsonWriter<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>> Writer =
		TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Line);
	FJsonSerializer::Serialize(Obj, Writer);
	Line += TEXT("\n");   // exactly one newline: the byte overload appends nothing
	const FTCHARToUTF8 Utf8(*Line);
	int32 Written = 0;
	return FPlatformProcess::WritePipe(StdinWrite, reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length(), &Written)
		&& Written == Utf8.Length();
}

void FAgentBridgeAgentProcess::RequestStop()
{
	if (!Proc.IsValid() || bStopRequested)
	{
		return;
	}
	bStopRequested = true;
	StopRequestedAt = FPlatformTime::Seconds();
	CloseStdin();   // EOF for the child; its stdout stays open so its last lines still arrive
}

void FAgentBridgeAgentProcess::CloseStdin()
{
	if (StdinRead != nullptr || StdinWrite != nullptr)
	{
		FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
		StdinRead = StdinWrite = nullptr;
	}
}

void FAgentBridgeAgentProcess::ReadAvailable()
{
	if (StdoutRead == nullptr) return;
	// ReadPipeToArray returns at once with whatever is queued (nothing = false).
	// A few rounds per tick keep up with a chatty child without ever spinning.
	TArray<uint8> Bytes;
	for (int32 Round = 0; Round < 8; ++Round)
	{
		Bytes.Reset();
		if (!FPlatformProcess::ReadPipeToArray(StdoutRead, Bytes) || Bytes.Num() == 0)
		{
			break;
		}
		Tail.Append(Bytes);
	}
}

void FAgentBridgeAgentProcess::TakeLines(TArray<FString>& OutLines)
{
	int32 Start = 0;
	for (int32 I = 0; I < Tail.Num(); ++I)
	{
		if (Tail[I] != static_cast<uint8>('\n')) continue;
		int32 End = I;
		if (End > Start && Tail[End - 1] == static_cast<uint8>('\r')) --End;
		// Bytes to text only on a complete line: a multi-byte character can
		// never be split by the read boundary this way.
		const FUTF8ToTCHAR Conv(reinterpret_cast<const ANSICHAR*>(Tail.GetData() + Start), End - Start);
		OutLines.Add(FString(Conv.Length(), Conv.Get()));
		Start = I + 1;
	}
	if (Start > 0)
	{
		Tail.RemoveAt(0, Start, EAllowShrinking::No);
	}
}

bool FAgentBridgeAgentProcess::Poll(TArray<FString>& OutLines, int32& OutExitCode)
{
	OutExitCode = 0;
	if (!Proc.IsValid())
	{
		return false;
	}
	ReadAvailable();
	TakeLines(OutLines);

	if (FPlatformProcess::IsProcRunning(Proc))
	{
		if (bStopRequested && !bTerminated && FPlatformTime::Seconds() - StopRequestedAt > AGENT_STOP_GRACE_SECONDS)
		{
			FPlatformProcess::TerminateProc(Proc, /*KillTree*/ true);
			bTerminated = true;   // the exit is reported by a later tick like any other
		}
		return false;
	}

	// Exited: drain what it wrote last, flush a final line without newline
	ReadAvailable();
	TakeLines(OutLines);
	if (Tail.Num() > 0)
	{
		const FUTF8ToTCHAR Conv(reinterpret_cast<const ANSICHAR*>(Tail.GetData()), Tail.Num());
		OutLines.Add(FString(Conv.Length(), Conv.Get()));
		Tail.Reset();
	}
	int32 Code = 0;
	if (FPlatformProcess::GetProcReturnCode(Proc, &Code))
	{
		OutExitCode = Code;
	}
	Finish();
	return true;
}

void FAgentBridgeAgentProcess::Kill()
{
	if (!Proc.IsValid())
	{
		return;
	}
	if (FPlatformProcess::IsProcRunning(Proc))
	{
		FPlatformProcess::TerminateProc(Proc, /*KillTree*/ true);
	}
	Finish();
}

void FAgentBridgeAgentProcess::Finish()
{
	if (StdoutRead != nullptr || StdoutWrite != nullptr)
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		StdoutRead = StdoutWrite = nullptr;
	}
	CloseStdin();
	if (Proc.IsValid())
	{
		FPlatformProcess::CloseProc(Proc);
		Proc.Reset();
	}
	Pid = 0;
	Tail.Reset();
	bStopRequested = false;
	bTerminated = false;
	StopRequestedAt = 0.0;
}
