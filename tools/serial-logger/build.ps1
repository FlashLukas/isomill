# Builds SerialLogger.exe and MachineTest.exe with the C# compiler that ships
# with .NET Framework 4.x. No SDK needed.
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
$p = $PSScriptRoot
& $csc /nologo /optimize+ /target:exe "/out:$p\SerialLogger.exe" "$p\Protocol.cs" "$p\SerialLogger.cs"
& $csc /nologo /optimize+ /target:exe "/out:$p\MachineTest.exe" "$p\Protocol.cs" "$p\MachineTest.cs"
& $csc /nologo /optimize+ /target:exe "/out:$p\UsbCapture.exe" "$p\Protocol.cs" "$p\UsbCapture.cs"
