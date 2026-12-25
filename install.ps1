# Bootstrap packages, Python, dotfiles and Go tools on Windows.
# Runs on Windows PowerShell 5.1 (a fresh machine has no pwsh yet):
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Upgrade] [-Cloud | -Only Go|Cloud] [-List]
[CmdletBinding(DefaultParameterSetName = 'All')]
param(
    # Also upgrade installed packages, Go tools and Nerd Fonts
    [switch] $Upgrade,
    # Also install the cloud CLIs (packages\winget-cloud-packages.json)
    [Parameter(ParameterSetName = 'All')]
    [switch] $Cloud,
    # Do only this part, on a machine that is already set up
    [Parameter(ParameterSetName = 'Only')]
    [ValidateSet('Go', 'Cloud')]
    [string] $Only,
    # Only show the packages and what each is for
    [switch] $List,
    [switch] $Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$PackagesFile = Join-Path $PSScriptRoot 'packages\winget-packages.json'
$CloudPackagesFile = Join-Path $PSScriptRoot 'packages\winget-cloud-packages.json'
$CatalogFile = Join-Path $PSScriptRoot 'packages\catalog.txt'
# Installed before the other packages, so the Go tools build while those install
$GoToolchainIds = @('GoLang.Go', 'astral-sh.uv')
# The background Go tools build (Install-GoTool): its process and log file prefix
$GoToolBuild = $null

function Show-Usage {
    @'
Usage: powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Upgrade] [-Cloud | -Only Go|Cloud] [-List]

Bootstrap winget packages, Python, dotfiles and Go tools on Windows.

Options:
  -Upgrade  Upgrade the packages in packages\winget-packages.json, the Go tools
            and the Nerd Fonts even when installed
  -Cloud    Also install the cloud CLIs aws, az, gcloud and terraform
            (packages\winget-cloud-packages.json); with -Upgrade, upgrade them too
  -Only     Do only this part, on a machine that is already set up:
            Go (Go and the Go tools) or Cloud (the cloud CLIs)
  -List     Show the packages and what each is for, then exit without
            installing anything; add -Cloud to include the cloud CLIs
  -Help     Show this help and exit
'@
}

# Run a native command and fail on a non-zero exit code, like bash's set -e
function Invoke-Native {
    param([Parameter(Mandatory)] [string] $Command, [string[]] $Arguments = @())
    Write-Host "> $Command $($Arguments -join ' ')"
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "'$Command $($Arguments -join ' ')' failed with exit code $LASTEXITCODE"
    }
}

function Write-Heading {
    param([Parameter(Mandatory)] [string] $Text)
    # Plain text in CI logs and when NO_COLOR is set
    if ($env:NO_COLOR -or [Console]::IsOutputRedirected) {
        Write-Host $Text
    } else {
        Write-Host $Text -ForegroundColor Cyan
    }
}

# 1m5s, as install.sh and install.py print it
function Format-Duration {
    param([Parameter(Mandatory)] [TimeSpan] $Elapsed)
    '{0}m{1}s' -f [int][Math]::Floor($Elapsed.TotalMinutes), $Elapsed.Seconds
}

# Print the packages of this run by group, each with what it is for (packages\catalog.txt)
function Show-Package {
    param([switch] $Cloud, [string] $Only)
    Write-Host '    Packages:'
    $group = ''
    $shown = ''
    foreach ($line in Get-Content $CatalogFile) {
        if ($line -match '^\[(.+)\]$') { $group = $Matches[1] }
        if ($line -match '^(#|\[|\s*$)') { continue }
        $name, $description, $sources = $line.Split('|').Trim()
        # The sources that exist on Windows; the others belong to macOS or Ubuntu
        if ($sources -notmatch '(^| )(winget|pwsh|go|font|dotfiles):') { continue }
        $isCloud = $group -eq 'Cloud CLIs'
        $inRun = switch ($Only) {
            'Go' { $sources -match '(^| )(go:|winget:GoLang\.Go( |$))' }
            'Cloud' { $isCloud }
            default { $Cloud -or -not $isCloud }
        }
        if (-not $inRun) { continue }
        if ($group -ne $shown) {
            Write-Host "      $group"
            $shown = $group
        }
        Write-Host ('        {0,-16}  {1}' -f $name, $description)
    }
}

# Print how each step ended. $Elapsed has one entry per step that ran, the last of them the failed
# one with -Failed
function Show-StepSummary {
    param(
        [Parameter(Mandatory)] [hashtable[]] $Steps,
        [Parameter(Mandatory)] [TimeSpan[]] $Elapsed,
        [switch] $Failed
    )
    Write-Host ''
    Write-Host '    Summary:'
    for ($i = 0; $i -lt $Steps.Count; $i++) {
        $state = 'not run'
        $took = ''
        if ($i -lt $Elapsed.Count) {
            $state = 'done'
            $took = Format-Duration $Elapsed[$i]
            if ($Failed -and $i -eq $Elapsed.Count - 1) { $state = 'failed' }
        }
        Write-Host ('      {0,2}. {1,-7}  {2,6}  {3}' -f ($i + 1), $state, $took, $Steps[$i].Title)
    }
}

# Print the plan, run each @{ Title; Action } under a "==> [i/N] Title" heading and print how long
# it took, then the summary
function Invoke-Step {
    param([Parameter(Mandatory)] [hashtable[]] $Steps)
    Write-Host '    Steps:'
    for ($i = 0; $i -lt $Steps.Count; $i++) {
        Write-Host "      $($i + 1). $($Steps[$i].Title)"
    }
    $elapsed = @()
    for ($i = 0; $i -lt $Steps.Count; $i++) {
        $current = "[$($i + 1)/$($Steps.Count)] $($Steps[$i].Title)"
        Write-Host ''
        Write-Heading "==> $current"
        $stepTimer = [Diagnostics.Stopwatch]::StartNew()
        try {
            & $Steps[$i].Action
        } catch {
            Write-Host "Error: step $current failed" -ForegroundColor Red
            Show-StepSummary $Steps ($elapsed + $stepTimer.Elapsed) -Failed
            Write-Host '    Fix the error below and run the same command again; it skips what is installed.'
            throw
        }
        $elapsed += $stepTimer.Elapsed
        Write-Host "    [$($i + 1)/$($Steps.Count)] took $(Format-Duration $elapsed[-1])"
    }
    Show-StepSummary $Steps $elapsed
}

function Assert-Windows {
    # $IsWindows only exists on PowerShell 6+; 5.1 runs on Windows only
    if ((Test-Path Variable:IsWindows) -and -not $IsWindows) {
        throw 'install.ps1 supports Windows only; use install.sh on macOS and Ubuntu'
    }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw 'winget not found; install "App Installer" from the Microsoft Store'
    }
}

# Which of the package $Ids winget must not upgrade now. Copilot CLI updates its portable exe in place,
# so winget refuses to remove the "modified" package; gcloud's installer records no version, so winget
# cannot tell that it is outdated and Invoke-GcloudUpdate upgrades it; the installers of PowerShell 7
# (MSI) and Windows Terminal (MSIX) cannot replace a running pwsh, or would close the terminal this
# script runs in.
function Get-WingetUpgradeSkip {
    param([string[]] $Ids = @())
    $skip = @('GitHub.Copilot', 'Google.CloudSDK' | Where-Object { $Ids -contains $_ })
    $running = [ordered]@{
        'Microsoft.PowerShell' = @('pwsh', 'close every pwsh, then from cmd run: winget upgrade Microsoft.PowerShell')
        'Microsoft.WindowsTerminal' = @(
            'WindowsTerminal',
            "Windows 11's Store copy updates itself; elsewhere close it, then from Windows PowerShell run: winget upgrade Microsoft.WindowsTerminal"
        )
    }
    foreach ($id in $running.Keys) {
        if ($Ids -notcontains $id) { continue }
        $process, $hint = $running[$id]
        if (Get-Process $process -ErrorAction SilentlyContinue) {
            $skip += $id
            Write-Host "Skip upgrading $id while $process is running; $hint"
        }
    }
    $skip
}

# winget import of the packages in $File whose ID is in $Ids; imports nothing when $Ids is empty
function Invoke-WingetImport {
    param(
        [Parameter(Mandatory)] [string] $File,
        [string[]] $Ids = @(),
        [switch] $NoUpgrade
    )
    if ($Ids.Count -eq 0) { return }
    $importArgs = @('--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity')
    if ($NoUpgrade) { $importArgs += '--no-upgrade' }

    $config = Get-Content $File -Raw | ConvertFrom-Json
    $count = 0
    $total = 0
    foreach ($source in $config.Sources) {
        $total += @($source.Packages).Count
        $source.Packages = @($source.Packages | Where-Object { $Ids -contains $_.PackageIdentifier })
        $count += $source.Packages.Count
    }
    if ($count -eq $total) {
        Invoke-Native winget (@('import', '--import-file', $File) + $importArgs)
        return
    }
    $subset = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-$PID-$(Split-Path $File -Leaf)"
    # WriteAllText: UTF-8 without the BOM that 5.1's Set-Content -Encoding UTF8 adds
    [IO.File]::WriteAllText($subset, ($config | ConvertTo-Json -Depth 5))
    try {
        Invoke-Native winget (@('import', '--import-file', $subset) + $importArgs)
    } finally {
        Remove-Item $subset -ErrorAction SilentlyContinue
    }
}

# winget import of the packages in $File: all of them, only the -Only IDs, or all but the -Except IDs
function Install-WingetPackage {
    param([string] $File = $PackagesFile, [switch] $Upgrade, [string[]] $Only = @(), [string[]] $Except = @())
    $ids = @(foreach ($source in (Get-Content $File -Raw | ConvertFrom-Json).Sources) {
            foreach ($package in $source.Packages) { $package.PackageIdentifier }
        })
    if ($Only.Count -gt 0) { $ids = @($ids | Where-Object { $Only -contains $_ }) }
    $ids = @($ids | Where-Object { $Except -notcontains $_ })
    # import exits non-zero if any package fails
    if (-not $Upgrade) {
        Invoke-WingetImport $File -Ids $ids -NoUpgrade
        return
    }
    # Only these packages, so -Cloud does not repeat the skip messages for the main list
    $skip = @(Get-WingetUpgradeSkip -Ids $ids)
    # One pass each: the skipped packages are only installed when missing, the rest also upgraded
    Invoke-WingetImport $File -Ids @($ids | Where-Object { $skip -contains $_ }) -NoUpgrade
    Invoke-WingetImport $File -Ids @($ids | Where-Object { $skip -notcontains $_ })
}

# Upgrade gcloud with its own updater, which cannot replace the Python it runs on, so it gets Google's
# copy of that; it also needs admin rights, because winget installs gcloud into Program Files
function Invoke-GcloudUpdate {
    $gcloud = Get-Command gcloud.cmd -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if (-not $gcloud) {
        Write-Host 'skip: gcloud is not on PATH'
        return
    }
    $outdated = Invoke-Native gcloud.cmd @(
        'components', 'list', '--filter', 'state.name:Update', '--format', 'value(id)')
    if (-not $outdated) {
        Write-Host 'skip: gcloud is up to date'
        return
    }
    $oldTmpDir = $env:TMPDIR
    # TMPDIR is where the copy goes, so removing this directory removes nothing else
    $env:TMPDIR = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-gcloud-$PID"
    $null = New-Item $env:TMPDIR -ItemType Directory
    try {
        $python = Invoke-Native gcloud.cmd @('components', 'copy-bundled-python')
        $update = "set `"CLOUDSDK_PYTHON=$python`"&& `"$gcloud`" components update --quiet"
        Write-Host "Upgrading $($outdated -join ', ') in a new window; approve the administrator prompt"
        $process = Start-Process $env:ComSpec -ArgumentList "/c `"$update`"" -Verb RunAs -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            throw "'gcloud components update' failed with exit code $($process.ExitCode); " +
                "see the newest file under $env:APPDATA\gcloud\logs"
        }
    } finally {
        Remove-Item $env:TMPDIR -Recurse -Force -ErrorAction SilentlyContinue
        $env:TMPDIR = $oldTmpDir
    }
}

# winget installers update the registry PATH, not this session's
function Sync-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user;$env:Path"
}

# PSScriptAnalyzer backs `make pslint`; PSFzf adds fzf key bindings in profile.ps1.
# Runs in pwsh, whose bundled PSResourceGet (7.4+) needs no NuGet provider prompt.
function Install-PwshModule {
    $script = "foreach (`$m in 'PSScriptAnalyzer', 'PSFzf') { " +
        "if (-not (Get-Module -ListAvailable `$m)) { " +
        "Install-PSResource `$m -Scope CurrentUser -TrustRepository -Quiet } }"
    Invoke-Native pwsh @('-NoProfile', '-NonInteractive', '-Command', $script)
}

# Set up Python, then build the Go tools (install.py -t) in the background, so the compile runs
# while later steps install packages; Wait-GoTool prints its output
function Install-GoTool {
    param([switch] $Upgrade)
    # No version argument: uv reads it from .python-version; --default adds python to ~/.local/bin
    Invoke-Native uv @('python', 'install', '--default')
    # Sync once up front, so install.py runs never sync .venv at the same time; runtime
    # deps only, and --inexact keeps the dev group that the first make lint/test/check adds
    Invoke-Native uv @('sync', '--locked', '--no-dev', '--inexact')
    $installArgs = @('run', '--locked', '--no-dev', 'install.py', '-t', '-y')
    if ($Upgrade) { $installArgs += '--upgrade' }
    $log = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-go-tools-$PID"
    Write-Host "> uv $($installArgs -join ' ') (in the background)"
    $process = Start-Process uv -ArgumentList $installArgs -WorkingDirectory $PSScriptRoot -NoNewWindow -PassThru `
        -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
    # Read the handle now: without it, ExitCode stays empty once the process has exited
    $null = $process.Handle
    $script:GoToolBuild = @{ Process = $process; Log = $log }
    Write-Host 'Building the Go tools in the background; their output follows once they are done'
}

function Invoke-InstallPy {
    param([Parameter(Mandatory)] [string[]] $Actions, [switch] $Upgrade)
    $installArgs = @('run', '--locked', '--no-dev', 'install.py') + $Actions + '-y'
    if ($Upgrade) { $installArgs += '--upgrade' }
    Invoke-Native uv $installArgs
}

function Wait-GoTool {
    $build = $GoToolBuild
    $script:GoToolBuild = $null
    $build.Process.WaitForExit()
    foreach ($file in "$($build.Log).out", "$($build.Log).err") {
        if (Test-Path $file) {
            Get-Content $file | ForEach-Object { Write-Host $_ }
            Remove-Item $file -ErrorAction SilentlyContinue
        }
    }
    if ($build.Process.ExitCode -ne 0) {
        throw "the Go tools build (install.py -t) failed with exit code $($build.Process.ExitCode)"
    }
}

# Every step goes in this list, so the plan printed up front matches what runs.
# Actions read $Upgrade from Main, whose scope Invoke-Step runs them in.
function Get-InstallStep {
    param([switch] $Upgrade, [switch] $Cloud, [string] $Only)
    $verb = 'Install missing'
    if ($Upgrade) { $verb = 'Install and upgrade' }
    $cloudSteps = @(@{
            Title = "$verb cloud CLIs (packages\winget-cloud-packages.json)"
            Action = { Install-WingetPackage -File $CloudPackagesFile -Upgrade:$Upgrade }
        })
    if ($Upgrade) {
        $cloudSteps += @{
            Title = 'Upgrade gcloud with its own updater (gcloud components update)'
            Action = { Sync-SessionPath; Invoke-GcloudUpdate }
        }
    }
    if ($Only -eq 'Cloud') { return $cloudSteps }
    if ($Only -eq 'Go') {
        # No other step to run meanwhile, so the Go tools build in the foreground
        return @(
            @{
                Title = "$verb Go (packages\winget-packages.json)"
                Action = { Install-WingetPackage -Only 'GoLang.Go' -Upgrade:$Upgrade; Sync-SessionPath }
            },
            @{
                Title = "$verb Go tools (install.py -t)"
                Action = { Invoke-InstallPy -Actions '-t' -Upgrade:$Upgrade }
            }
        )
    }

    # Steps from Install-GoTool to Wait-GoTool run while the Go tools compile
    $steps = @(
        @{
            Title = "$verb Go and uv (packages\winget-packages.json)"
            Action = { Install-WingetPackage -Only $GoToolchainIds -Upgrade:$Upgrade; Sync-SessionPath }
        },
        @{
            Title = 'Set up Python, then start building the Go tools in the background (install.py -t)'
            Action = { Install-GoTool -Upgrade:$Upgrade }
        },
        # Before the packages, so a package that fails does not leave the machine without its dotfiles
        @{
            Title = 'Run install.py (dotfiles)'
            # No -Upgrade: install.py warns that it does nothing for dotfiles
            Action = { Invoke-InstallPy -Actions '-d' }
        },
        @{
            Title = "$verb the other winget packages (packages\winget-packages.json)"
            Action = { Install-WingetPackage -Except $GoToolchainIds -Upgrade:$Upgrade }
        }
    )
    if ($Cloud) { $steps += $cloudSteps }
    $steps += @(
        @{ Title = 'Reload PATH from the registry'; Action = { Sync-SessionPath } },
        @{ Title = 'Install PowerShell modules (PSScriptAnalyzer, PSFzf)'; Action = { Install-PwshModule } },
        # git repos need the Git that winget just installed
        @{
            Title = 'Run install.py (fonts, git repos)'
            Action = { Invoke-InstallPy -Actions '-f', '-g' -Upgrade:$Upgrade }
        },
        @{ Title = 'Wait for the Go tools build'; Action = { Wait-GoTool } }
    )
    $steps
}

function Main {
    param([switch] $Upgrade, [switch] $Cloud, [string] $Only, [switch] $List, [switch] $Help)
    if ($Help) {
        Show-Usage
        return
    }
    if ($List) {
        Write-Heading '==> App-env-installer: what gets installed on Windows'
        Show-Package -Cloud:$Cloud -Only $Only
        return
    }
    Assert-Windows
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $mode = 'install'
    if ($Upgrade) { $mode = 'upgrade' }
    if ($Only) { $mode += " only $($Only.ToLower())" }
    $steps = Get-InstallStep -Upgrade:$Upgrade -Cloud:$Cloud -Only $Only
    Write-Heading "==> App-env-installer: $mode on Windows"
    Show-Package -Cloud:$Cloud -Only $Only
    Push-Location $PSScriptRoot
    try {
        Invoke-Step $steps
    } finally {
        # A failed step ends Main before Wait-GoTool; stop the build and the go commands it started.
        # Continue: under Stop, 5.1 turns taskkill's stderr (the build just exited) into an error
        if ($GoToolBuild -and -not $GoToolBuild.Process.HasExited) {
            $ErrorActionPreference = 'Continue'
            & taskkill /PID $GoToolBuild.Process.Id /T /F 2>&1 | Out-Null
        }
        Pop-Location
    }
    Write-Host ''
    Write-Heading "==> Done in $(Format-Duration $timer.Elapsed) ($mode)."
    if (-not $Upgrade) {
        Write-Host "    Installed packages were kept as they are; 'make upgrade' also updates them."
    }
    if ($Only) { return }
    Write-Host @'
    Open Windows Terminal and set:
      Settings > Startup > Default profile: PowerShell (7)
      Settings > Profiles > Defaults > Appearance > Font face: MesloLGS Nerd Font
'@
}

# Dot-sourcing only defines the functions (tests/test_powershell.py)
if ($MyInvocation.InvocationName -ne '.') {
    Main -Upgrade:$Upgrade -Cloud:$Cloud -Only $Only -List:$List -Help:$Help
}
