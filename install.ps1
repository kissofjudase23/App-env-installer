# Bootstrap packages, Python, dotfiles and Go tools on Windows.
# Runs on Windows PowerShell 5.1 (a fresh machine has no pwsh yet):
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 [options]    (-Help lists them)
[CmdletBinding(DefaultParameterSetName = 'All')]
param(
    # Also upgrade installed packages, Go tools and Nerd Fonts
    [switch] $Upgrade,
    # Also install these optional groups of packages\catalog.txt, e.g. cloud
    [Parameter(ParameterSetName = 'All')]
    [ValidatePattern('^\w')]
    [string[]] $With,
    # Same as -With cloud
    [Parameter(ParameterSetName = 'All')]
    [switch] $Cloud,
    # Leave these groups of packages\catalog.txt out, e.g. ai,fonts
    [Parameter(ParameterSetName = 'All')]
    [ValidatePattern('^\w')]
    [string[]] $Skip,
    # Install only these groups, e.g. go
    [Parameter(ParameterSetName = 'Only')]
    [ValidatePattern('^\w')]
    [string[]] $Only,
    # Only show the packages and what each is for
    [switch] $List,
    # Also show the steps and what install.py would do, but change nothing
    [switch] $DryRun,
    # Also add the output to this file
    [string] $Log,
    # Do not ask which groups to install; nor does any other option
    [switch] $Yes,
    [switch] $Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$PackagesFile = Join-Path $PSScriptRoot 'packages\winget-packages.json'
$CloudPackagesFile = Join-Path $PSScriptRoot 'packages\winget-cloud-packages.json'
$CatalogFile = Join-Path $PSScriptRoot 'packages\catalog.txt'
# How the groups differ from the default ones, as chosen in the menu: -ai leaves one out, +cloud adds one.
# USERPROFILE, like install.py: 5.1's $HOME can be on a network drive
$ChoiceFile = "$env:USERPROFILE\.config\app-env-installer\groups"
$VenvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
# Installed before the other packages, so the Go tools build while those install
$GoToolchainIds = @('GoLang.Go', 'astral-sh.uv')
# The background Go tools build (Install-GoTool): its process and log file prefix
$GoToolBuild = $null

function Show-Usage {
    @'
Usage: powershell -ExecutionPolicy Bypass -File .\install.ps1
           [-Upgrade] [-With groups] [-Skip groups] [-Cloud]
           [-List | -DryRun] [-Log file] [-Yes]
       powershell -ExecutionPolicy Bypass -File .\install.ps1
           [-Upgrade] -Only groups [...]

Bootstrap winget packages, Python, dotfiles and Go tools on Windows.
Without options, it asks which groups of packages to install and remembers the
answer for later runs.

Options:
  -Upgrade      Also upgrade what is already installed (winget packages, Go
                tools, Nerd Fonts); without it, only what is missing gets
                installed. Details: docs\configuration.md#updating
  -With groups  Also install these optional groups, e.g. -With cloud; pass it
                together with -Upgrade to upgrade them too
  -Cloud        Same as -With cloud: the CLIs aws, az, gcloud and terraform
  -Skip groups  Leave these groups out, e.g. -Skip ai,fonts
  -Only groups  Install only these groups, e.g. -Only go or -Only git,search
  -List         Show the packages of each group and what they are for, then
                exit without installing anything
  -DryRun       Also show the steps and what they would do to the dotfiles,
                then exit without changing anything
  -Log file     Also add the output to this file
  -Yes          Do not ask which groups to install (nor does any other option)
  -Help         Show this help and exit

-List shows the names of the groups in brackets.
'@
}

# Run a native command and fail on a non-zero exit code, like bash's set -e
function Invoke-Native {
    param([Parameter(Mandatory)] [string] $Command, [string[]] $Arguments = @())
    Write-Host "> $Command $($Arguments -join ' ')"
    if ($Log) {
        # The transcript copies the output from the screen, where long output has scrolled off, unless it
        # goes through PowerShell. Continue: under Stop, 5.1 turns the first line on stderr into an error
        $ErrorActionPreference = 'Continue'
        & $Command @Arguments 2>&1 | ForEach-Object {
            if ($_ -is [Management.Automation.ErrorRecord]) { Write-Host $_.Exception.Message } else { $_ }
        }
    } else {
        & $Command @Arguments
    }
    if ($LASTEXITCODE -ne 0) {
        throw "'$Command $($Arguments -join ' ')' failed with exit code $LASTEXITCODE"
    }
}

# Run $Action and add its output to the file $Path
function Invoke-Logged {
    param([Parameter(Mandatory)] [string] $Path, [Parameter(Mandatory)] [scriptblock] $Action)
    $encoding = [Console]::OutputEncoding
    $null = Start-Transcript -Path $Path -Append
    try {
        # Invoke-Native reads what the tools print, which is UTF-8
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        & $Action
    } catch {
        # PowerShell prints the error once the script has ended, too late for the transcript
        Write-Host "Error: $_"
        throw
    } finally {
        [Console]::OutputEncoding = $encoding
        $null = Stop-Transcript
    }
}

# Print a line that starts with $Mark in color; plain text in logs and when NO_COLOR is set
function Write-Marked {
    param([Parameter(Mandatory)] [string] $Mark, [Parameter(Mandatory)] [ConsoleColor] $Color, [string] $Text)
    if ($env:NO_COLOR -or $Log -or [Console]::IsOutputRedirected) {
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

# $Entries as the lines of a list behind $Prefix, wrapped to 80 columns
function Get-ListLine {
    param([Parameter(Mandatory)] [string] $Prefix, [Parameter(Mandatory)] [string[]] $Entries)
    $line = ''
    foreach ($entry in $Entries) {
        if ($line -and $Prefix.Length + $line.Length + $entry.Length -gt 77) {
            "$Prefix$line,"
            $Prefix = ' ' * $Prefix.Length
            $line = ''
        }
        if ($line) { $line += ', ' }
        $line += $entry
    }
    "$Prefix$line"
}

# 1m5s, as install.sh and install.py print it
function Format-Duration {
    param([Parameter(Mandatory)] [TimeSpan] $Elapsed)
    '{0}m{1}s' -f [int][Math]::Floor($Elapsed.TotalMinutes), $Elapsed.Seconds
}

# The groups of packages\catalog.txt, one hashtable each
function Get-Group {
    foreach ($line in Get-Content $CatalogFile) {
        if ($line -match '^\[(\w+)\] ([^|]+?)\s*(\| optional)?$') {
            @{ Id = $Matches[1]; Title = $Matches[2]; Optional = $Matches.ContainsKey(3) }
        }
    }
}

# Its packages without those that Windows does not install, one hashtable each
function Get-Catalog {
    $group = ''
    foreach ($line in Get-Content $CatalogFile) {
        if ($line -match '^\[(\w+)\]') { $group = $Matches[1] }
        if ($line -match '^(#|\[|\s*$)') { continue }
        $name, $description, $sources = $line.Split('|').Trim()
        # The other sources belong to macOS or Ubuntu
        $source = $sources.Split(' ') -match '^(winget|pwsh|go|font|dotfiles):' | Select-Object -First 1
        if ($source) { @{ Group = $group; Name = $name; Description = $description; Source = $source } }
    }
}

# The lines of $ChoiceFile
function Get-GroupChoice {
    if (Test-Path $ChoiceFile) { Get-Content $ChoiceFile | Where-Object { $_ -match '^[-+]\w+$' } }
}

# The IDs of the $Groups in this run: those of -Only, or the default ones changed by the options and
# by $Choice (Get-GroupChoice)
function Select-Group {
    param(
        [Parameter(Mandatory)] [hashtable[]] $Groups,
        [string[]] $With,
        [string[]] $Skip,
        [string[]] $Only,
        [string[]] $Choice
    )
    # powershell -File passes a,b as one string
    $added = @($With -split '[\s,]+' | Where-Object { $_ })
    $skipped = @($Skip -split '[\s,]+' | Where-Object { $_ })
    $chosen = @($Only -split '[\s,]+' | Where-Object { $_ })
    foreach ($id in $added + $skipped + $chosen) {
        if ($Groups.Id -notcontains $id) { throw "Unknown group: $id (there are: $($Groups.Id -join ' '))" }
    }
    if ($skipped -contains 'core') { throw 'The core group cannot be skipped: the installers need it' }
    foreach ($group in $Groups) {
        $id = $group.Id
        $inRun = if ($chosen) {
            $chosen -contains $id
        } elseif ($skipped -contains $id) {
            $false
        } elseif ($added -contains $id -or $id -eq 'core') {
            $true
        } elseif ($group.Optional) {
            $Choice -contains "+$id"
        } else {
            $Choice -notcontains "-$id"
        }
        if ($inRun) { $id }
    }
}

# What follows "$Kind:" in the sources of $Packages
function Get-SourceName {
    param([Parameter(Mandatory)] [hashtable[]] $Packages, [Parameter(Mandatory)] [string] $Kind)
    foreach ($package in $Packages) {
        $sourceKind, $name = $package.Source -split ':', 2
        if ($sourceKind -eq $Kind) { $name }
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
                # winget says Unknown when the installer recorded no version, as gcloud's
                $known = $version -and $version.Value -ne 'Unknown'
                $versions["winget:$($package.PackageIdentifier)"] = if ($known) { $version.Value } else { '' }
            }
        }
    }
    $versions
}

# gcloud's version from its own files: its installer records none, and its updater tells winget nothing
function Get-GcloudVersion {
    $gcloud = Get-Command gcloud.cmd -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if ($gcloud) {
        Get-Content (Join-Path (Split-Path (Split-Path $gcloud)) 'VERSION') -ErrorAction SilentlyContinue
    }
}

# The newest version of the PowerShell module $Name where every pwsh window finds it. Get-Module in a
# pwsh started from 5.1 would also search the user's modules for 5.1, which other pwsh windows do not
function Get-PwshModuleVersion {
    param([Parameter(Mandatory)] [string] $Name)
    $dirs = "$([Environment]::GetFolderPath('MyDocuments'))\PowerShell\Modules",
        "$env:ProgramFiles\PowerShell\Modules", "$env:ProgramFiles\WindowsPowerShell\Modules"
    Get-Item ($dirs | ForEach-Object { "$_\$Name\*" }) -ErrorAction SilentlyContinue |
        ForEach-Object { $_.Name -as [version] } | Sort-Object | Select-Object -Last 1 | ForEach-Object { "$_" }
}

# Versions of the Go tools in the Go bin directory, by "go:<package path>"
function Get-GoToolVersion {
    $versions = @{}
    $dir = go env GOBIN
    if (-not $dir) { $dir = Join-Path ((go env GOPATH) -split [IO.Path]::PathSeparator)[0] 'bin' }
    # For each binary a line "path <package>", then "mod <module> v1.2.3 <checksum>"
    foreach ($line in go version -m $dir 2>$null) {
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
                $version = Get-PwshModuleVersion $name
                if ($version) { $found[$package.Source] = $version }
            }
            'winget' {
                if ($name -eq 'Google.CloudSDK' -and $found.ContainsKey($package.Source)) {
                    $found[$package.Source] = Get-GcloudVersion
                }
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
    param(
        [Parameter(Mandatory)] [hashtable[]] $Packages,
        [Parameter(Mandatory)] [hashtable] $Versions,
        [Parameter(Mandatory)] [hashtable[]] $Groups
    )
    Write-Host '    Packages (+ is not installed yet):'
    foreach ($group in $Groups) {
        $members = @($Packages | Where-Object { $_.Group -eq $group.Id })
        if ($members.Count -eq 0) { continue }
        Write-Host "      $($group.Title) [$($group.Id)]"
        foreach ($package in $members) {
            $version = $Versions[$package.Source]
            $text = ' {0,-24}  {1}' -f (Format-Package $package $version), $package.Description
            if ($version) { Write-Host "       $text" } else { Write-Marked '      +' -Color Green -Text $text }
        }
    }
}

# Whether the user can answer: on a terminal, but not in CI or with powershell -NonInteractive
function Test-Interactive {
    -not ($env:CI -or [Console]::IsInputRedirected -or [Console]::IsOutputRedirected -or
        ([Environment]::GetCommandLineArgs() -match '^-noni'))
}

# The lines of the menu: whether each of the $Groups is in $Run, and its packages. They are numbered
# from 0, which is core and stays blank, because it cannot be switched off
function Get-MenuLine {
    param(
        [Parameter(Mandatory)] [hashtable[]] $Groups,
        [Parameter(Mandatory)] [hashtable[]] $Packages,
        [Parameter(Mandatory)] [hashtable] $Versions,
        [Parameter(Mandatory)] [string[]] $Run
    )
    for ($i = 0; $i -lt $Groups.Count; $i++) {
        $id = $Groups[$i].Id
        $mark = ' '
        if ($Run -contains $id) { $mark = 'x' }
        $names = foreach ($package in $Packages) {
            if ($package.Group -ne $id) { continue }
            if ($Versions[$package.Source]) { $package.Name } else { "+$($package.Name)" }
        }
        Get-ListLine ('     {0,2} [{1}] {2,-6}  ' -f "$i".TrimStart('0'), $mark, $id) -Entries $names
    }
}

# Let the user change which groups are in $Run, save them for later runs and return them; returns
# nothing when the user quits
function Read-GroupChoice {
    param(
        [Parameter(Mandatory)] [hashtable[]] $Groups,
        [Parameter(Mandatory)] [hashtable[]] $Packages,
        [Parameter(Mandatory)] [hashtable] $Versions,
        [Parameter(Mandatory)] [string[]] $Run
    )
    $esc = [char] 27
    $codes = $Host.UI.SupportsVirtualTerminal -and -not $env:NO_COLOR -and -not [Console]::IsOutputRedirected
    $lines = 0
    $notes = @()
    while ($true) {
        $menu = @('', '    Groups to install (+ is not installed yet, core is always included):', '')
        $menu += Get-MenuLine $Groups $Packages -Versions $Versions -Run $Run
        $menu += @('') + $notes
        $menu += '    Type numbers to switch groups, l to list the packages or q to quit.'
        $text = $menu -join "`n"
        if ($codes) {
            $text = $text -replace '\[x\]', "$esc[32m[x]$esc[0m" -replace ' \+(?=\w)', " $esc[32m+$esc[0m"
            # Go up and clear, to draw over the last menu
            if ($lines -gt 0) { $text = "$esc[$($lines)A$esc[J$text" }
        }
        Write-Host $text
        # The menu and the line of the prompt
        $lines = $menu.Count + 1

        $words = @((Read-Host '    Press Enter to install') -split '[\s,]+' | Where-Object { $_ })
        if ($words.Count -eq 0) { break }
        $notes = @()
        foreach ($word in $words) {
            if ($word -eq 'q') {
                Write-Host '    Nothing was installed.'
                return
            }
            if ($word -eq 'l') {
                Write-Host ''
                Show-Package $Packages $Versions -Groups $Groups
                # The next menu goes below the list
                $lines = 0
                continue
            }
            if ($word -match '^\d\d?$' -and [int] $word -lt $Groups.Count) { $word = $Groups[[int] $word].Id }
            if ($word -eq 'core') {
                $notes += '    The installers need core.'
            } elseif ($Groups.Id -notcontains $word) {
                $notes += "    There is no group $word."
            } elseif ($Run -contains $word) {
                $Run = @($Run | Where-Object { $_ -ne $word })
            } else {
                $Run += $word
            }
        }
    }
    Save-GroupChoice $Groups $Run
    $Run
}

# Keep how $Run differs from the default groups for later runs
function Save-GroupChoice {
    param([Parameter(Mandatory)] [hashtable[]] $Groups, [Parameter(Mandatory)] [string[]] $Run)
    $choice = @(foreach ($group in $Groups) {
            $inRun = $Run -contains $group.Id
            if ($group.Optional -and $inRun) { "+$($group.Id)" }
            if (-not $group.Optional -and -not $inRun) { "-$($group.Id)" }
        })
    if ($choice) {
        $null = New-Item (Split-Path $ChoiceFile) -ItemType Directory -Force
        Set-Content $ChoiceFile $choice
        Write-Host "    Saved in $($ChoiceFile.Replace($env:USERPROFILE, '~')); later runs use the same groups."
    } elseif (Test-Path $ChoiceFile) {
        Remove-Item $ChoiceFile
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
        Get-ListLine '      ' $installed | ForEach-Object { Write-Host $_ }
    }
    if ($upgraded.Count -gt 0) {
        Write-Host "    Upgraded ($($upgraded.Count)):"
        Get-ListLine '      ' $upgraded | ForEach-Object { Write-Host $_ }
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

function Show-Plan {
    param([Parameter(Mandatory)] [hashtable[]] $Steps)
    Write-Host '    Steps:'
    for ($i = 0; $i -lt $Steps.Count; $i++) {
        Write-Host "      $($i + 1). $($Steps[$i].Title)"
    }
}

# Run the Action of each @{ Title; Action } with that step as its argument, under a "==> [i/N] Title"
# heading, and print how long it took, then the summary
function Invoke-Step {
    param([Parameter(Mandatory)] [hashtable[]] $Steps)
    $elapsed = @()
    for ($i = 0; $i -lt $Steps.Count; $i++) {
        $current = "[$($i + 1)/$($Steps.Count)] $($Steps[$i].Title)"
        Write-Host ''
        Write-Heading "==> $current"
        $stepTimer = [Diagnostics.Stopwatch]::StartNew()
        try {
            & $Steps[$i].Action $Steps[$i]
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
# (MSI), Windows Terminal (MSIX) and Claude Code (portable exe) cannot replace a running pwsh or
# claude, or would close the terminal this script runs in.
function Get-WingetUpgradeSkip {
    param([string[]] $Ids = @())
    $skip = @('GitHub.Copilot', 'Google.CloudSDK' | Where-Object { $Ids -contains $_ })
    # Process name, what to do, and where the process runs from if other programs have that name too
    $running = [ordered]@{
        'Anthropic.ClaudeCode' = @(
            'claude',
            'close every Claude Code session, then run: winget upgrade Anthropic.ClaudeCode',
            # not Claude Desktop, or a Claude Code from its native installer
            '*\WinGet\*'
        )
        'Microsoft.PowerShell' = @('pwsh', 'close every pwsh, then from cmd run: winget upgrade Microsoft.PowerShell')
        'Microsoft.WindowsTerminal' = @(
            'WindowsTerminal',
            "Windows 11's Store copy updates itself; elsewhere close it, then from Windows PowerShell run: winget upgrade Microsoft.WindowsTerminal"
        )
    }
    foreach ($id in $running.Keys) {
        if ($Ids -notcontains $id) { continue }
        $process, $hint, $path = $running[$id]
        if (Get-Process $process -ErrorAction SilentlyContinue | Where-Object { -not $path -or $_.Path -like $path }) {
            $skip += $id
            Write-Host "Skip upgrading $id while $process is running; $hint"
        }
    }
    $skip
}

# One winget import of the packages $Ids from both lists in packages\; nothing when $Ids is empty
function Invoke-WingetImport {
    param([string[]] $Ids = @(), [switch] $NoUpgrade)
    if ($Ids.Count -eq 0) { return }
    $importArgs = @('--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity')
    if ($NoUpgrade) { $importArgs += '--no-upgrade' }

    # winget is the only source of either list
    $list = Get-Content $PackagesFile -Raw | ConvertFrom-Json
    $cloudList = Get-Content $CloudPackagesFile -Raw | ConvertFrom-Json
    $list.Sources[0].Packages = @(
        $list.Sources[0].Packages + $cloudList.Sources[0].Packages |
            Where-Object { $Ids -contains $_.PackageIdentifier }
    )
    $file = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-import-$PID.json"
    # WriteAllText: UTF-8 without the BOM that 5.1's Set-Content -Encoding UTF8 adds
    [IO.File]::WriteAllText($file, ($list | ConvertTo-Json -Depth 5))
    try {
        Invoke-Native winget (@('import', '--import-file', $file) + $importArgs)
    } finally {
        Remove-Item $file -ErrorAction SilentlyContinue
    }
}

# Install the winget packages $Ids; -Upgrade also upgrades them
function Install-WingetPackage {
    param([Parameter(Mandatory)] [string[]] $Ids, [switch] $Upgrade)
    # import exits non-zero if any package fails
    if (-not $Upgrade) {
        Invoke-WingetImport $Ids -NoUpgrade
        return
    }
    # One pass each: the skipped packages are only installed when missing, the rest also upgraded
    $skip = @(Get-WingetUpgradeSkip -Ids $Ids)
    Invoke-WingetImport $skip -NoUpgrade
    Invoke-WingetImport @($Ids | Where-Object { $skip -notcontains $_ })
}

# Where only administrators can change files; $env:ProgramFiles is up to the user
function Get-ProgramFilesDir {
    'ProgramFiles', 'ProgramFilesX86' | ForEach-Object { [Environment]::GetFolderPath($_) } | Where-Object { $_ }
}

# Upgrade gcloud with its own updater, which cannot replace the Python it runs on, so it gets a copy of
# that. A gcloud in Program Files, where winget installs it, needs admin rights for this. What then runs
# as administrator must not be open to changes by other programs of the user, so the elevated process
# makes the copy itself, in Program Files too, and a gcloud from elsewhere is not elevated.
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
    $gcloud = [IO.Path]::GetFullPath($gcloud)
    $python = Join-Path (Split-Path (Split-Path $gcloud)) 'platform\bundledpython'
    if (-not (Test-Path $python)) {
        Write-Host "skip: $gcloud has no Python of its own; run: gcloud components update"
        return
    }
    $parent = Get-ProgramFilesDir |
        Where-Object { $gcloud.StartsWith($_ + [IO.Path]::DirectorySeparatorChar, 'OrdinalIgnoreCase') } |
        Select-Object -First 1
    $elevate = @{}
    $prompt = ''
    if ($parent) {
        $elevate.Verb = 'RunAs'
        $prompt = '; approve the administrator prompt'
    } else {
        $parent = [IO.Path]::GetTempPath()
    }
    $copy = Join-Path $parent "app-env-installer-gcloud-$PID"
    $system = [Environment]::SystemDirectory
    # The user's own values of these would make gcloud.cmd run other code
    $unset = 'CLOUDSDK_ROOT_DIR', 'CLOUDSDK_PYTHON_ARGS', 'CLOUDSDK_PYTHON_SITEPACKAGES', 'VIRTUAL_ENV',
        'PYTHONPATH', 'updated' | ForEach-Object { "set `"$_=`"" }
    $update = @(
        "`"$system\xcopy.exe`" /e /i /q /y `"$python`" `"$copy`""
        "call `"$gcloud`" components update --quiet"
        'set "updated=1"'
    ) -join '&& '
    $script = @(
        $unset
        "set `"ComSpec=$system\cmd.exe`""
        "set `"CLOUDSDK_PYTHON=$copy\python.exe`""
        $update
        "rd /s /q `"$copy`""
        'if defined updated (exit 0) else (exit 1)'
    ) -join '& '
    Write-Host "Upgrading $($outdated -join ', ') in a new window$prompt"
    # /d: without the user's AutoRun commands
    $process = Start-Process "$system\cmd.exe" -ArgumentList "/d /c `"$script`"" -Wait -PassThru @elevate
    if ($process.ExitCode -ne 0) {
        throw "'gcloud components update' failed; see the newest file under $env:APPDATA\gcloud\logs"
    }
}

# winget installers update the registry PATH, not this session's. Each directory only once: cmd, which
# runs gcloud.cmd, fails on a PATH of over 8191 characters
function Sync-SessionPath {
    $separator = [IO.Path]::PathSeparator
    $all = @(
        [Environment]::GetEnvironmentVariable('Path', 'Machine')
        [Environment]::GetEnvironmentVariable('Path', 'User')
        $env:Path
    ) -join $separator
    $dirs = @()
    foreach ($dir in $all -split $separator) {
        if ($dir -and $dirs -notcontains $dir) { $dirs += $dir }
    }
    $env:Path = $dirs -join $separator
}

# PSScriptAnalyzer backs `make pslint`; PSFzf adds fzf key bindings in profile.ps1.
# Runs in pwsh, whose bundled PSResourceGet (7.4+) needs no NuGet provider prompt.
function Install-PwshModule {
    param([Parameter(Mandatory)] [string[]] $Names)
    $missing = @($Names | Where-Object { -not (Get-PwshModuleVersion $_) })
    if (-not $missing) {
        Write-Host 'skip: already installed'
        return
    }
    # PSGallery: another registered repository may have a module of the same name.
    # Stop: a failed download is otherwise only printed, and pwsh may still exit with 0
    $script = "Install-PSResource '$($missing -join "', '")' -Repository PSGallery -Scope CurrentUser " +
        '-TrustRepository -Quiet -ErrorAction Stop'
    Invoke-Native pwsh @('-NoProfile', '-NonInteractive', '-Command', $script)
}

function Install-Python {
    # No version argument: uv reads it from .python-version; --default adds python to ~/.local/bin
    Invoke-Native uv @('python', 'install', '--default')
    # Sync once up front, so install.py runs never sync .venv at the same time; runtime
    # deps only, and --inexact keeps the dev group that the first make lint/test/check adds
    Invoke-Native uv @('sync', '--locked', '--no-dev', '--inexact')
}

# Build the Go tools (install.py -t) in the background, so the compile runs while later steps install
# packages; Wait-GoTool prints its output
function Install-GoTool {
    param([switch] $Upgrade)
    $installArgs = @('run', '--locked', '--no-dev', 'install.py', '-t', '-y')
    if ($Upgrade) { $installArgs += '--upgrade' }
    $prefix = Join-Path ([IO.Path]::GetTempPath()) "app-env-installer-go-tools-$PID"
    Write-Host "> uv $($installArgs -join ' ') (in the background)"
    $process = Start-Process uv -ArgumentList $installArgs -WorkingDirectory $PSScriptRoot -NoNewWindow -PassThru `
        -RedirectStandardOutput "$prefix.out" -RedirectStandardError "$prefix.err"
    # Read the handle now: without it, ExitCode stays empty once the process has exited
    $null = $process.Handle
    $script:GoToolBuild = @{ Process = $process; Log = $prefix }
    Write-Host 'Building the Go tools in the background; their output follows once they are done'
}

function Invoke-InstallPy {
    param([Parameter(Mandatory)] [string[]] $Actions, [switch] $Upgrade)
    $installArgs = @('run', '--locked', '--no-dev', 'install.py') + $Actions + '-y'
    if ($Upgrade) { $installArgs += '--upgrade' }
    Invoke-Native uv $installArgs
}

# Print what the install.py steps of a run with $Groups would do. Not through uv, which would set up .venv
function Show-InstallPyPlan {
    param([Parameter(Mandatory)] [string[]] $Groups, [switch] $Upgrade)
    $actions = @(
        if ($Groups -contains 'shell') { '-d', '-g' }
        if ($Groups -contains 'fonts') { '-f' }
        if ($Groups -contains 'go') { '-t' }
    )
    if (-not $actions) { return }
    Write-Host ''
    if (-not (Test-Path $VenvPython)) {
        Write-Host '    Python is not set up yet, so what install.py would do is not shown.'
        return
    }
    if ($Upgrade -and ($actions -contains '-f' -or $actions -contains '-t')) { $actions += '--upgrade' }
    Invoke-Native $VenvPython (@((Join-Path $PSScriptRoot 'install.py')) + $actions + @('-y', '--dry-run'))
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

# Every step goes in this list, so the plan printed up front matches what runs; those that have
# nothing to do for $Groups and their $Packages stay out. The actions get their step, and read
# $Upgrade from Main, whose scope Invoke-Step runs them in.
function Get-InstallStep {
    param(
        [Parameter(Mandatory)] [string[]] $Groups,
        [Parameter(Mandatory)] [hashtable[]] $Packages,
        [switch] $Upgrade
    )
    $verb = 'Install missing'
    if ($Upgrade) { $verb = 'Install and upgrade' }
    $first = @($Packages | Where-Object { $GoToolchainIds -contains ($_.Source -replace '^winget:') })
    $others = @(Get-SourceName $Packages winget | Where-Object { $GoToolchainIds -notcontains $_ })
    $modules = @(Get-SourceName $Packages pwsh)
    $import = { param($Step) Install-WingetPackage $Step.Ids -Upgrade:$Upgrade; Sync-SessionPath }

    $steps = @()
    if ($first) {
        $steps += @{
            Title = "$verb $($first.Name -join ', ') (winget)"
            Ids = @(Get-SourceName $first winget)
            Action = $import
        }
    }
    # The steps that run install.py need it too
    if ('core', 'shell', 'go', 'fonts' | Where-Object { $Groups -contains $_ }) {
        $steps += @{ Title = 'Set up Python'; Action = { Install-Python } }
    }

    # These run while the Go tools compile
    $meanwhile = @()
    if ($Groups -contains 'shell') {
        # Before the packages, so a package that fails does not leave the machine without its dotfiles.
        # No -Upgrade: install.py warns that it does nothing for dotfiles
        $meanwhile += @{ Title = 'Run install.py (dotfiles)'; Action = { Invoke-InstallPy -Actions '-d' } }
    }
    if ($others) {
        $meanwhile += @{ Title = "$verb winget packages"; Ids = $others; Action = $import }
    }
    if ($Upgrade -and $Groups -contains 'cloud') {
        $meanwhile += @{
            Title = 'Upgrade gcloud with its own updater (gcloud components update)'
            Action = { Invoke-GcloudUpdate }
        }
    }
    if ($modules) {
        $meanwhile += @{
            Title = "Install PowerShell modules ($($modules -join ', '))"
            Modules = $modules
            Action = { param($Step) Install-PwshModule $Step.Modules }
        }
    }
    # After the packages: git repos need the Git that winget installs
    $extras = @(
        if ($Groups -contains 'fonts') { @{ Name = 'fonts'; Flag = '-f' } }
        if ($Groups -contains 'shell') { @{ Name = 'git repos'; Flag = '-g' } }
    )
    if ($extras) {
        $meanwhile += @{
            Title = "Run install.py ($($extras.Name -join ', '))"
            Flags = @($extras.Flag)
            Action = { param($Step) Invoke-InstallPy -Actions $Step.Flags -Upgrade:$Upgrade }
        }
    }

    if ($Groups -notcontains 'go') { return $steps + $meanwhile }
    if ($meanwhile.Count -eq 0) {
        return $steps + @{
            Title = "$verb Go tools (install.py -t)"
            Action = { Invoke-InstallPy -Actions '-t' -Upgrade:$Upgrade }
        }
    }
    $steps + @{
        Title = 'Start building the Go tools in the background (install.py -t)'
        Action = { Install-GoTool -Upgrade:$Upgrade }
    } + $meanwhile + @{ Title = 'Wait for the Go tools build'; Action = { Wait-GoTool } }
}

function Main {
    param(
        [switch] $Upgrade, [string[]] $With, [switch] $Cloud, [string[]] $Skip, [string[]] $Only,
        [switch] $List, [switch] $DryRun, [switch] $Menu, [switch] $Help
    )
    if ($Help) {
        Show-Usage
        return
    }
    $catalog = @(Get-Catalog)
    # Without those that have nothing for Windows
    $groups = @(Get-Group | Where-Object { $catalog.Group -contains $_.Id })
    $choice = @(Get-GroupChoice)
    if ($Cloud) { $With += 'cloud' }
    $run = @(Select-Group $groups -With $With -Skip $Skip -Only $Only -Choice $choice)
    if (-not $List) { Assert-Windows }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $mode = 'install'
    if ($Upgrade) { $mode = 'upgrade' }
    if ($Only) { $mode += " only $($run -join ', ')" }
    $title = "$mode on Windows"
    if ($DryRun) { $title += ' (dry run)' }
    if ($List) { $title = 'what gets installed on Windows' }
    Write-Heading "==> App-env-installer: $title"

    # What earlier runs installed, which this window may have started without
    Sync-SessionPath
    $before = Get-InstalledVersion $catalog
    if ($Menu) {
        $run = @(Read-GroupChoice $groups $catalog -Versions $before -Run $run)
        if (-not $run) { return }
    } elseif ($choice -and -not $Only) {
        Write-Host "    Using the groups saved in $($ChoiceFile.Replace($env:USERPROFILE, '~'))."
        Write-Host '    To change them, run install.ps1 without options.'
    }
    # The other groups need the core one, so -Only adds what is missing of it
    $packages = @($catalog | Where-Object {
            $run -contains $_.Group -or ($_.Group -eq 'core' -and -not $before[$_.Source])
        })
    Show-Package $packages $before -Groups $groups
    $leftOut = @($groups.Id | Where-Object { $run -notcontains $_ })
    if ($leftOut -and -not $Only) { Write-Host "    Not in this run: $($leftOut -join ' ')" }
    if ($List) { return }

    $steps = @(Get-InstallStep $run $packages -Upgrade:$Upgrade)
    Show-Plan $steps
    if ($DryRun) {
        Show-InstallPyPlan $run -Upgrade:$Upgrade
        Write-Host ''
        Write-Heading '==> Dry run: nothing was changed.'
        return
    }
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
    Show-Change $catalog -Before $before -After (Get-InstalledVersion $catalog)
    Write-Host ''
    Write-Heading "==> Done in $(Format-Duration $timer.Elapsed) ($mode)."
    if (-not $Upgrade) {
        Write-Host "    Installed packages were kept as they are; 'make upgrade' also updates them."
    }
    if ($run -notcontains 'shell') { return }
    Write-Host '    Open Windows Terminal and set:'
    Write-Host '      Settings > Startup > Default profile: PowerShell (7)'
    if ($run -contains 'fonts') {
        Write-Host '      Settings > Profiles > Defaults > Appearance > Font face: MesloLGS Nerd Font'
    }
}

# Dot-sourcing only defines the functions (tests/test_powershell.py)
if ($MyInvocation.InvocationName -ne '.') {
    $menu = $PSBoundParameters.Count -eq 0 -and -not $Yes -and (Test-Interactive)
    $action = {
        Main -Upgrade:$Upgrade -With $With -Cloud:$Cloud -Skip $Skip -Only $Only -List:$List `
            -DryRun:$DryRun -Menu:$menu -Help:$Help
    }
    if ($Log) { Invoke-Logged $Log -Action $action } else { & $action }
}
