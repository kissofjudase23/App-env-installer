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

# Print a line that starts with $Mark in color; plain text in CI logs and when NO_COLOR is set
function Write-Marked {
    param([Parameter(Mandatory)] [string] $Mark, [Parameter(Mandatory)] [ConsoleColor] $Color, [string] $Text)
    if ($env:NO_COLOR -or [Console]::IsOutputRedirected) {
        Write-Host "$Mark$Text"
    } else {
        Write-Host $Mark -NoNewline -ForegroundColor $Color
        Write-Host $Text
    }
}

function Write-Heading {
    param([Parameter(Mandatory)] [string] $Text)
    Write-Marked $Text -Color Cyan
}

# Print $Entries as a list, wrapped to 80 columns
function Write-List {
    param([Parameter(Mandatory)] [string[]] $Entries)
    $line = ''
    foreach ($entry in $Entries) {
        if ($line -and $line.Length + $entry.Length -gt 71) {
            Write-Host "      $line,"
            $line = ''
        }
        if ($line) { $line += ', ' }
        $line += $entry
    }
    Write-Host "      $line"
}

# 1m5s, as install.sh and install.py print it
function Format-Duration {
    param([Parameter(Mandatory)] [TimeSpan] $Elapsed)
    '{0}m{1}s' -f [int][Math]::Floor($Elapsed.TotalMinutes), $Elapsed.Seconds
}

# packages\catalog.txt without what Windows does not install, one hashtable per package
function Get-Catalog {
    $group = ''
    foreach ($line in Get-Content $CatalogFile) {
        if ($line -match '^\[(.+)\]$') { $group = $Matches[1] }
        if ($line -match '^(#|\[|\s*$)') { continue }
        $name, $description, $sources = $line.Split('|').Trim()
        # The other sources belong to macOS or Ubuntu
        $source = $sources.Split(' ') -match '^(winget|pwsh|go|font|dotfiles):' | Select-Object -First 1
        if ($source) { @{ Group = $group; Name = $name; Description = $description; Source = $source } }
    }
}

# The packages of $Catalog that are part of this run
function Select-Package {
    param([Parameter(Mandatory)] [hashtable[]] $Catalog, [switch] $Cloud, [string] $Only)
    foreach ($package in $Catalog) {
        $isCloud = $package.Group -eq 'Cloud CLIs'
        $inRun = switch ($Only) {
            'Go' { $package.Group -eq 'Go' }
            'Cloud' { $isCloud }
            default { $Cloud -or -not $isCloud }
        }
        if ($inRun) { $package }
    }
}

# Versions of what winget knows to be installed, by "winget:<id>"
function Get-WingetVersion {
    $versions = @{}
    $file = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-export-$PID.json"
    & winget export --output $file --include-versions --accept-source-agreements --disable-interactivity *> $null
    if (Test-Path $file) {
        $export = Get-Content $file -Raw | ConvertFrom-Json
        Remove-Item $file
        foreach ($source in $export.Sources) {
            foreach ($package in $source.Packages) {
                $version = $package.PSObject.Properties['Version']
                $versions["winget:$($package.PackageIdentifier)"] = if ($version) { $version.Value } else { '' }
            }
        }
    }
    $versions
}

# Versions of the Go tools in the Go bin directory, by "go:<package path>"
function Get-GoToolVersion {
    $versions = @{}
    $dir = go env GOBIN
    if (-not $dir) { $dir = Join-Path ((go env GOPATH) -split [IO.Path]::PathSeparator)[0] 'bin' }
    # For each binary a line "path <package>", then "mod <module> v1.2.3 <checksum>"
    foreach ($line in go version -m $dir) {
        if ($line -match '^\s+path\s+(\S+)') { $path = $Matches[1] }
        if ($line -match '^\s+mod\s+\S+\s+v(\S+)') { $versions["go:$path"] = $Matches[1] }
    }
    $versions
}

# The installed version of each package in $Catalog, by source: '-' when it has none, no entry when it
# is missing. The versions are only shown, so a lookup that fails never stops the run.
function Get-InstalledVersion {
    param([Parameter(Mandatory)] [hashtable[]] $Catalog)
    $ErrorActionPreference = 'SilentlyContinue'
    $found = @{}
    try { $found += Get-WingetVersion } catch { Write-Verbose "winget export: $_" }
    try { $found += Get-GoToolVersion } catch { Write-Verbose "go version: $_" }
    foreach ($package in $Catalog) {
        $kind, $name = $package.Source -split ':', 2
        switch ($kind) {
            'dotfiles' {
                if (Select-String 'Managed by App-env-installer' "$env:USERPROFILE\.gitconfig" -Quiet) {
                    $found[$package.Source] = ''
                }
            }
            'font' {
                $dir = "$env:LOCALAPPDATA\Microsoft\Windows\Fonts\NerdFonts\$name"
                if (Test-Path $dir) { $found[$package.Source] = "$(Get-Content "$dir\.release")".TrimStart('v') }
            }
            'pwsh' {
                $dirs = [Environment]::GetFolderPath('MyDocuments'), $env:ProgramFiles |
                    ForEach-Object { "$_\PowerShell\Modules\$name\*" }
                $module = Get-Item $dirs | Sort-Object { [version] $_.Name } | Select-Object -Last 1
                if ($module) { $found[$package.Source] = $module.Name }
            }
        }
    }
    $versions = @{}
    foreach ($package in $Catalog) {
        $source = $package.Source
        if ($found.ContainsKey($source)) { $versions[$source] = if ($found[$source]) { $found[$source] } else { '-' } }
    }
    $versions
}

# "name version", or only the name when the version is not known
function Format-Package {
    param([Parameter(Mandatory)] [hashtable] $Package, [string] $Version)
    "$($Package.Name) $Version".TrimEnd(' ', '-')
}

# Print $Packages by group, each with its installed version and what it is for
function Show-Package {
    param([Parameter(Mandatory)] [hashtable[]] $Packages, [Parameter(Mandatory)] [hashtable] $Versions)
    Write-Host '    Packages (+ is not installed yet):'
    $group = ''
    foreach ($package in $Packages) {
        if ($package.Group -ne $group) {
            $group = $package.Group
            Write-Host "      $group"
        }
        $version = $Versions[$package.Source]
        $text = ' {0,-24}  {1}' -f (Format-Package $package $version), $package.Description
        if ($version) { Write-Host "       $text" } else { Write-Marked '      +' -Color Green -Text $text }
    }
}

# Print what this run installed and upgraded: the versions $Before it against those $After it
function Show-Change {
    param(
        [Parameter(Mandatory)] [hashtable[]] $Packages,
        [Parameter(Mandatory)] [hashtable] $Before,
        [Parameter(Mandatory)] [hashtable] $After
    )
    $installed = @()
    $upgraded = @()
    foreach ($package in $Packages) {
        $old = $Before[$package.Source]
        $new = $After[$package.Source]
        if ($new -and -not $old) {
            $installed += Format-Package $package $new
        } elseif ($new -and $new -ne $old) {
            $upgraded += "$($package.Name) $old -> $new"
        }
    }
    Write-Host ''
    if ($installed.Count + $upgraded.Count -eq 0) {
        Write-Host '    No package was installed or upgraded.'
    }
    if ($installed.Count -gt 0) {
        Write-Host "    Installed ($($installed.Count)):"
        Write-List $installed
    }
    if ($upgraded.Count -gt 0) {
        Write-Host "    Upgraded ($($upgraded.Count)):"
        Write-List $upgraded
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
        $color = @{ 'done' = 'Green'; 'failed' = 'Red'; 'not run' = 'Yellow' }[$state]
        Write-Marked ('      {0,2}. {1,-7}' -f ($i + 1), $state) -Color $color `
            -Text ('  {0,6}  {1}' -f $took, $Steps[$i].Title)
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
    $packages = @(Select-Package (Get-Catalog) -Cloud:$Cloud -Only $Only)
    if ($List) {
        Write-Heading '==> App-env-installer: what gets installed on Windows'
        Show-Package $packages (Get-InstalledVersion $packages)
        return
    }
    Assert-Windows
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $mode = 'install'
    if ($Upgrade) { $mode = 'upgrade' }
    if ($Only) { $mode += " only $($Only.ToLower())" }
    $steps = Get-InstallStep -Upgrade:$Upgrade -Cloud:$Cloud -Only $Only
    Write-Heading "==> App-env-installer: $mode on Windows"
    $before = Get-InstalledVersion $packages
    Show-Package $packages $before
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
    Show-Change $packages -Before $before -After (Get-InstalledVersion $packages)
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
