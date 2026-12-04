# Build fault lab doc lap bang ARM Compiler 5 cua Keil (khong nap Flash).
param(
    [string]$Keil = "",
    [string]$Cpu = "Cortex-M3"
)
$ErrorActionPreference = "Stop"
if (-not $Keil) {
    $Keil = @($env:KEIL_DIR, "C:\Keil_v5", "D:\Keil_v5", "E:\Keil_v5") |
        Where-Object { $_ -and (Test-Path (Join-Path $_ "ARM\ARMCC\bin\armcc.exe")) } |
        Select-Object -First 1
}
if (-not $Keil) { throw "Khong tim thay ARM Compiler 5. Chay lai voi -Keil <thu muc Keil>." }
$bin = Join-Path $Keil "ARM\ARMCC\bin"

Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force build | Out-Null
    function Invoke-Tool($tool, [string[]]$arguments) {
        & (Join-Path $bin $tool) @arguments
        if ($LASTEXITCODE -ne 0) { throw "$tool loi (exit $LASTEXITCODE)" }
    }
    Invoke-Tool "armasm.exe" @("--cpu=$Cpu", "-g", "startup_fault_lab.s", "-o", "build\startup.o")
    foreach ($name in "fault_lab", "main_standalone") {
        Invoke-Tool "armcc.exe" @("--cpu=$Cpu", "--c99", "-O0", "-g", "-c", "$name.c", "-o", "build\$name.o")
    }
    Invoke-Tool "armlink.exe" @("--cpu=$Cpu", "--no_scanlib", "--datacompressor=off",
        "--scatter=fault_lab.sct", "--entry=Reset_Handler", "--map", "--list=build\fault_lab.map",
        "build\startup.o", "build\fault_lab.o", "build\main_standalone.o", "-o", "build\fault_lab.axf")
    Invoke-Tool "fromelf.exe" @("--i32", "--output=build\fault_lab.hex", "build\fault_lab.axf")
    Write-Host "OK: $PSScriptRoot\build\fault_lab.axf"
}
finally { Pop-Location }
