$ErrorActionPreference = 'Stop'
$llRoot = $PSScriptRoot
$llBuild = Join-Path $llRoot 'build'
$llCompiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $llCompiler)) { throw 'The Windows .NET Framework C# compiler is unavailable.' }
$llPython = (Get-Command python -ErrorAction Stop).Source
New-Item -ItemType Directory -Path $llBuild -Force | Out-Null
& $llCompiler /nologo /target:winexe /platform:x64 /reference:System.Windows.Forms.dll "/out:$llBuild\LLMaker.exe" "$llRoot\launcher\Program.cs"
if ($LASTEXITCODE -ne 0) { throw 'Launcher compilation failed.' }
[IO.File]::WriteAllText((Join-Path $llBuild 'python.path'), $llPython)
Write-Output "MO2 executable: $llBuild\LLMaker.exe"
Write-Output 'Arguments: --instance D:\FO4'
