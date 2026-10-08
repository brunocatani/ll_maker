$ErrorActionPreference = 'Stop'
$llRoot = $PSScriptRoot
$llBuild = Join-Path $llRoot 'build'
$llQt = 'C:\msys64\ucrt64\bin'
$llPython = (Get-Command python -ErrorAction Stop).Source
New-Item -ItemType Directory -Path "$llBuild\native", "$llRoot\workspace\temp" -Force | Out-Null
$llOldPath, $llOldTemp, $llOldTmp = $env:PATH, $env:TEMP, $env:TMP
try {
    $env:PATH = "$llQt;$env:PATH"
    $env:TEMP = "$llRoot\workspace\temp"
    $env:TMP = $env:TEMP
    Push-Location "$llBuild\native"
    try {
        & "$llQt\qmake6.exe" "$llRoot\native\LLMaker.pro"
        if ($LASTEXITCODE -ne 0) { throw 'qmake failed.' }
        & "$llQt\mingw32-make.exe" -j2
        if ($LASTEXITCODE -ne 0) { throw 'Native Qt build failed.' }
    } finally { Pop-Location }
    $llDeploy = Join-Path $llQt 'windeployqt6.exe'
    if (-not (Test-Path -LiteralPath $llDeploy)) { $llDeploy = Join-Path $llQt 'windeployqt.exe' }
    & $llDeploy --release --no-translations --no-opengl-sw --no-system-d3d-compiler "$llBuild\LLMaker.exe"
    if ($LASTEXITCODE -ne 0) { throw 'Qt runtime deployment failed.' }
    # MSYS2's Qt deployment tool does not copy all non-Qt runtime DLLs.
    $llQueue = [Collections.Generic.Queue[string]]::new()
    $llSeen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    Get-ChildItem -LiteralPath $llBuild -Recurse -File | Where-Object { $_.Extension -in '.exe','.dll' } | ForEach-Object { $llQueue.Enqueue($_.FullName) }
    while ($llQueue.Count -gt 0) {
        $llFile = $llQueue.Dequeue()
        if (-not $llSeen.Add($llFile)) { continue }
        $llImports = & "$llQt\objdump.exe" -p $llFile
        foreach ($llLine in $llImports) {
            if ($llLine -match 'DLL Name:\s*(\S+)') {
                $llDependency = Join-Path $llQt $Matches[1]
                if (Test-Path -LiteralPath $llDependency) {
                    $llDestination = Join-Path $llBuild $Matches[1]
                    if (-not $llSeen.Contains($llDestination)) {
                        Copy-Item -LiteralPath $llDependency -Destination $llDestination -Force
                        $llQueue.Enqueue($llDestination)
                    }
                }
            }
        }
    }
    [IO.File]::WriteAllText((Join-Path $llBuild 'python.path'), $llPython)
} finally { $env:PATH=$llOldPath; $env:TEMP=$llOldTemp; $env:TMP=$llOldTmp }
Write-Output "MO2 executable: $llBuild\LLMaker.exe"
Write-Output 'No arguments or source configuration required.'
