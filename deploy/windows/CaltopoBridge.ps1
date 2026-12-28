<#
.SYNOPSIS
  Set up and run the CalTopo TAK Bridge on a Windows computer.

.DESCRIPTION
  Usually only two are needed, once each, from PowerShell opened with "Run as administrator":

    .\CaltopoBridge.ps1 -Setup       Install what the bridge needs, make its settings folder, and choose the
                                     setup page's password. Safe to run again.
    .\CaltopoBridge.ps1 -Install     Run the bridge and its setup page in the background, from now on and
                                     every time Windows starts, with no windows to keep open. Puts a
                                     "CalTopo TAK Bridge" shortcut on the desktop that opens the setup page.

  The others:

    .\CaltopoBridge.ps1 -Run         Run the bridge and the setup page in this one window, instead of in the
                                     background (Ctrl+C stops both). Handy for a first try.
    .\CaltopoBridge.ps1 -Page        Run only the setup page in this window.
    .\CaltopoBridge.ps1 -Uninstall   (as Administrator) Stop both and remove them from Windows startup.
    .\CaltopoBridge.ps1 -Restart     (as Administrator) Restart the bridge that starts with Windows.
    .\CaltopoBridge.ps1 -Status      Show whether the bridge is running, each map's state, and the newest log lines.

  Settings, certificates, saved passwords and logs live in C:\ProgramData\CaltopoTakBridge.
  Passwords are encrypted with this computer's key, and the folder is owned by Administrators and
  limited to Administrators, SYSTEM, the bridge and its page (each by its own task ID) and the person
  who ran -Setup.

  Keep this folder in C:\Program Files\CaltopoTakBridge, where only Administrators can change it, not
  Downloads or the Desktop (-Setup and -Install refuse to run from there) or the top of C:\ (every user
  can change a new folder there until -Setup locks it).

  The bridge and its page run as Windows' Local Service account, which has very few rights on this
  computer, each with an ID of its own and without the right to act as another account. Only Administrators can change the bridge's folder, and the Python it uses must be one
  installed for all users (in Program Files), so nobody without Administrator rights can change
  what the bridge runs.

  Map choices and filters changed on the setup page take effect within a few seconds, and so do new
  CalTopo or TAK settings: the bridge reconnects by itself. There is no need to restart it.

  If CalTopo turns the credential down, the bridge stops itself, as if Stop had been pressed, so a
  wrong secret isn't tried over and over. Fix it on the setup page, then press Start on its Status screen.
  If TAK can't be reached for a long time (exit 4), the bridge tries again every 5 minutes.
#>
[CmdletBinding(DefaultParameterSetName = 'Help')]
param(
    [Parameter(ParameterSetName = 'Setup')]     [switch]$Setup,
    [Parameter(ParameterSetName = 'Page')]      [switch]$Page,
    [Parameter(ParameterSetName = 'Run')]       [switch]$Run,
    [Parameter(ParameterSetName = 'Install')]   [switch]$Install,
    [Parameter(ParameterSetName = 'Uninstall')] [switch]$Uninstall,
    [Parameter(ParameterSetName = 'Restart')]   [switch]$Restart,
    [Parameter(ParameterSetName = 'Status')]    [switch]$Status,
    [int]$PagePort = 8766,
    [switch]$Service   # set by the startup task
)

# PowerShell modules only from Windows' own folder and Program Files. The startup task runs this script as
# Local Service, and a module of the same name in that account's own Documents folder (which any program running
# as Local Service can write) would otherwise be loaded into the bridge's task.
$env:PSModulePath = "$PSHOME\Modules;$env:ProgramFiles\WindowsPowerShell\Modules"
# pip takes no settings from anywhere: not from PIP_* variables, nor from its config files, one of which
# (C:\ProgramData\pip\pip.ini) any user can make. pip skips them all when PIP_CONFIG_FILE is the null device.
Get-ChildItem Env: | Where-Object { $_.Name -like 'PIP_*' } | ForEach-Object { Remove-Item "Env:$($_.Name)" }
$env:PIP_CONFIG_FILE = 'nul'
$ErrorActionPreference = 'Stop'
$TaskName  = 'CalTopo TAK Bridge'
$FirewallRule = 'CalTopo TAK Bridge setup page'
$PageTask  = 'CalTopo TAK Bridge Setup Page'
$BridgeDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Python    = Join-Path $BridgeDir 'venv\Scripts\python.exe'
$DataDir   = Join-Path $env:ProgramData 'CaltopoTakBridge'
$Config    = Join-Path $DataDir 'config.yaml'
$LogDir    = Join-Path $DataDir 'logs'

function Test-Admin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Need-Admin([string]$What) {
    if (-not (Test-Admin)) { throw "Run $What from PowerShell opened with 'Run as administrator'." }
}

function Test-Setting([string]$Path) {
    # The settings folder is open only to Administrators, the bridge and the person who ran -Setup.
    try { return [bool](Test-Path -LiteralPath $Path -ErrorAction Stop) }
    catch { throw "You can't open ${DataDir}: only Administrators and the person who ran -Setup can. Open PowerShell with 'Run as administrator' and try again." }
}

function Need-Setup {
    if (-not (Test-Path $Python)) { throw 'Run .\CaltopoBridge.ps1 -Setup first.' }
    if (-not (Test-Setting $Config)) { throw "No settings yet ($Config). Run .\CaltopoBridge.ps1 -Setup first." }
}

function Test-PagePassword {
    # The page's password is chosen by -Setup. Without one, whoever first opened the page on this computer
    # would choose it.
    try {
        $j = Get-Content -LiteralPath (Join-Path $DataDir 'setup-page.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
        return ("$($j.password_hash)" -like 'scrypt$*')
    } catch { return $false }
}

function Get-PageListen {
    # Only this computer can open the page, unless other computers were allowed (the firewall question), so a
    # firewall that is off, or a rule allowing python.exe, doesn't open it to the network by accident. A page
    # kept to this computer with set-password --listen 127.0.0.1 stays that way.
    $saved = ''
    try {
        $saved = "$((Get-Content -LiteralPath (Join-Path $DataDir 'setup-page.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json).listen)"
    } catch { }
    if ($saved -ne '127.0.0.1' -and (Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue)) { '0.0.0.0' } else { '127.0.0.1' }
}

function Show-PageFingerprint {
    # The browser warns about the page's own certificate. Its fingerprint, shown here, tells the real page
    # from one someone else on the network puts in its place.
    $cert = Join-Path $DataDir 'setup-page-cert.pem'
    for ($i = 0; $i -lt 15 -and -not (Test-Setting $cert); $i++) { Start-Sleep 1 }
    if (-not (Test-Setting $cert)) { return }
    try {
        $b64 = (Get-Content -LiteralPath $cert -Raw -Encoding UTF8 -ErrorAction Stop) -replace '-----[^-]+-----', '' -replace '\s', ''
        $sha = [Security.Cryptography.SHA256]::Create()
        $hex = ($sha.ComputeHash([Convert]::FromBase64String($b64)) | ForEach-Object { $_.ToString('X2') }) -join ':'
        Write-Host "Setup page certificate fingerprint (SHA-256): $hex"
        Write-Host '  When the browser warns about the page''s certificate, its details should show this. If not, don''t type the password.'
    } catch { }
}

$NeedPython = 'Python 3.11 or newer, installed for all users, is needed. On https://www.python.org/downloads/windows/ ' +
              'choose "Windows installer (64-bit)" under the version you want, not the Python install manager, which ' +
              'puts Python in your own user folders. In the installer choose "Customize installation", then on ' +
              '"Advanced Options" tick "Install Python 3.x for all users". Then run .\CaltopoBridge.ps1 -Setup again.'

function Test-AdminOnlyPath([string]$Path) {
    # Program Files can only be changed by Administrators. A Python installed "just for me" lives in the
    # user's own folders, which anything running as that user could change, and the bridge would run it.
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
        if ($root -and $Path -and ([IO.Path]::GetFullPath($Path) + '\').StartsWith(([IO.Path]::GetFullPath($root) + '\'), 'OrdinalIgnoreCase')) {
            return $true
        }
    }
    return $false
}

function Find-Python {
    $found = Get-ChildItem -Path (Join-Path $env:ProgramFiles 'Python3*\python.exe') -ErrorAction SilentlyContinue |
        Sort-Object { [int]($_.Directory.Name -replace '\D', '') } -Descending
    foreach ($exe in $found) {
        & $exe.FullName -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
        if ($LASTEXITCODE -eq 0) { return $exe.FullName }
    }
    throw $NeedPython
}

function Get-VenvHome {
    # Where the bridge's venv takes its Python from (the "home" line in venv\pyvenv.cfg).
    $cfg = Join-Path $BridgeDir 'venv\pyvenv.cfg'
    if (-not (Test-Path $cfg)) { return $null }
    $line = Get-Content $cfg -Encoding UTF8 | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
    if ($line) { return ($line -split '=', 2)[1].Trim() }
    return $null
}

# How Python is run here. -I (isolated) for Python's own tools run as Administrator (venv, pip): no module is
# taken from the folder this window is in, where any user may have put one (C:\pip\ for instance), nor from
# PYTHON* settings. -E for the bridge and its page: no PYTHON* settings either (the Local Service account's
# own, which any program running as it can change), but modules from the bridge's folder, which they run in and
# only Administrators can change.

function Install-Libraries {
    # The exact versions in requirements.lock, each checked against its hash, the same as the Docker image:
    # a changed or swapped download is refused instead of being run as the bridge.
    # pip itself isn't upgraded first: that would be a download nothing checks, run with administrator rights.
    # The pip that comes with Python 3.11 or newer installs these as they are.
    # Ready-built only (--only-binary): building one from source would fetch build tools nothing checks, and
    # run them as Administrator.
    & $Python -I -m pip install --quiet --disable-pip-version-check --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r (Join-Path $BridgeDir 'requirements.lock')
    if ($LASTEXITCODE -ne 0) {
        throw "pip install failed (exit $LASTEXITCODE). Check the internet connection and try again. pip's own settings " +
              '(pip.ini, PIP_* variables) are not used here, so a network that needs a proxy for pip needs it set in Windows.'
    }
}

# SYSTEM, Administrators and TrustedInstaller: the only ones that may own or change the folders the bridge runs from.
$TrustedSids = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')

function Get-OwnerSid([string]$Path) {
    (Get-Acl -LiteralPath $Path).GetOwner([Security.Principal.SecurityIdentifier]).Value
}

function Get-OpenRights([string]$Path, [switch]$Contents) {
    # Who other than SYSTEM, Administrators and TrustedInstaller owns the folder or could rename, delete or
    # change it; with -Contents, also who could write in it or change what is inside it.
    $risky = [Security.AccessControl.FileSystemRights]'Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
    if ($Contents) { $risky = $risky -bor [Security.AccessControl.FileSystemRights]'Write' }
    $acl = Get-Acl -LiteralPath $Path
    $bad = @()
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($TrustedSids -notcontains $owner) { $bad += "owned by $($acl.Owner)" }
    foreach ($ace in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($ace.AccessControlType -ne 'Allow') { continue }
        # An entry only for what is inside the folder: it matters for what is in it, not for the folder itself.
        if (-not $Contents -and ($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
        $sid = $ace.IdentityReference.Value
        if ($TrustedSids -contains $sid -or $sid -eq 'S-1-3-0') { continue }   # S-1-3-0: CREATOR OWNER
        # 0x50000000: GENERIC_ALL or GENERIC_WRITE, which an access list can hold instead of the named rights.
        if (($ace.FileSystemRights -band $risky) -or ([int64]$ace.FileSystemRights -band 0x50000000)) {
            try { $name = $ace.IdentityReference.Translate([Security.Principal.NTAccount]).Value } catch { $name = $sid }
            $bad += "$name can change it"
        }
    }
    return $bad
}

function Assert-SafeParents {
    # The startup task runs the script in this folder. Whoever can rename or delete the folder, or any folder
    # above it, can put another one in its place, and the task would run theirs as the bridge. That is true of
    # anything under a user's own folders, such as Downloads or the Desktop.
    $dir = Split-Path -Parent $BridgeDir
    while ($dir) {
        $bad = Get-OpenRights $dir
        if ($bad) {
            throw ("The bridge can't be installed from $BridgeDir, because $dir is not limited to Administrators " +
                   "($($bad -join '; ')). Anything running as that account could put another program in the bridge's place, " +
                   'and Windows would run it at startup. Move the folder to C:\Program Files\CaltopoTakBridge, ' +
                   'then run -Setup and -Install from there.' + $(if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
                   ' The bridge already set to start with Windows still runs from here until then: run -Uninstall first.' } else { '' }))
        }
        $dir = Split-Path -Parent $dir
    }
}

function Test-AdminSid([string]$Sid) {
    # SYSTEM, Administrators, TrustedInstaller, or an account in the Administrators group (one that ran an
    # earlier -Setup, which can own what it made).
    if ($TrustedSids -contains $Sid) { return $true }
    try {
        return [bool](Get-LocalGroupMember -SID 'S-1-5-32-544' -ErrorAction Stop | Where-Object { $_.SID.Value -eq $Sid })
    } catch { return $false }
}

function Assert-DataDirOwner {
    # Any user may make a folder in ProgramData. One made before -Setup by someone else stays theirs, and its
    # owner can always give themselves access again, so they could read the saved passwords later.
    if (-not (Test-Path -LiteralPath $DataDir)) { return }
    $owner = Get-OwnerSid $DataDir
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($owner -ne $me -and -not (Test-AdminSid $owner)) {
        $name = (Get-Acl -LiteralPath $DataDir).Owner
        throw ("$DataDir was made by $name, not by an Administrator. Someone may have made it to read the bridge's " +
               'saved passwords later. Check what is in it, delete the folder, and run -Setup again.')
    }
}

function Get-ServiceSids {
    # Each startup task runs with its own ID (NT TASK\<task name>), so the settings folder can be opened by the
    # bridge and its page only, and not by every other Windows service running as Local Service. Tasks made by
    # an older -Install don't have one: they get Local Service (S-1-5-19), as before, until -Install runs again.
    $sids = @()
    foreach ($t in @($TaskName, $PageTask)) {
        $task = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
        if (-not $task) { continue }
        $sid = $null
        if ("$($task.Principal.ProcessTokenSidType)" -eq 'Unrestricted') {
            try { $sid = (New-Object Security.Principal.NTAccount("NT TASK\$t")).Translate([Security.Principal.SecurityIdentifier]).Value } catch { }
        }
        if (-not $sid) {
            # A task from an older -Install. One that runs as SYSTEM needs nothing here (SYSTEM has the folder
            # already), and -Install replaces it with a Local Service one.
            if ("$($task.Principal.UserId)" -notmatch 'LOCAL ?SERVICE|S-1-5-19') { continue }
            Write-Warning "The task '$t' was made by an older -Install and has no ID of its own, so the settings folder is opened to Local Service for it until -Install runs."
            $sid = 'S-1-5-19'
        }
        $sids += $sid
    }
    return ($sids | Select-Object -Unique)
}

function Find-Links([string]$Path) {
    # Every link (junction or symbolic link) inside the folder, found without going through any of them.
    $links = New-Object Collections.Generic.List[string]
    $todo = New-Object Collections.Generic.Stack[string]
    $todo.Push($Path)
    while ($todo.Count) {
        $dir = $todo.Pop()
        try { $entries = @((New-Object IO.DirectoryInfo $dir).GetFileSystemInfos()) }
        catch { throw "Could not look inside $dir ($($_.Exception.Message)). Check who owns it, then run this again." }
        foreach ($e in $entries) {
            if ($e.Attributes -band [IO.FileAttributes]::ReparsePoint) { $links.Add($e.FullName) }
            elseif ($e.Attributes -band [IO.FileAttributes]::Directory) { $todo.Push($e.FullName) }
        }
    }
    return ,$links
}

function Set-ExactAcl([string]$Path, [string[]]$Grants) {
    # The folder's whole access list, made from nothing: entries left by an older install, or added by anyone
    # else, are gone, and nothing is taken from the folder above. Owned by Administrators. Each grant is
    # "<SID>=<rights>", and applies to the folder and everything in it.
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "$Path is a link to another folder, not a folder of its own. Delete the link and run this again."
    }
    $sec = New-Object Security.AccessControl.DirectorySecurity
    $sec.SetAccessRuleProtection($true, $false)
    $sec.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
    foreach ($g in $Grants) {
        $sid, $rights = $g -split '=', 2
        $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            (New-Object Security.Principal.SecurityIdentifier $sid), [Security.AccessControl.FileSystemRights]$rights,
            'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    Set-Acl -LiteralPath $Path -AclObject $sec
    # icacls goes through a link (a junction) into the folder it points to, and would change that folder's
    # owner and rights as well: anything that can write here could make it unlock a folder elsewhere.
    $links = Find-Links $Path
    if ($links.Count) {
        throw ("Found a link to another folder in $Path, which nothing here makes: $($links -join ', '). " +
               'Check where it points, delete it (rmdir <link> deletes only the link), then run this again.')
    }
    # Everything inside: owned by Administrators too, and taking its access from the folder.
    if (Get-ChildItem -LiteralPath $Path -Force | Select-Object -First 1) {
        & icacls.exe (Join-Path $Path '*') /setowner '*S-1-5-32-544' /T /Q | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Could not make Administrators the owner of what is in $Path (icacls exit $LASTEXITCODE)." }
        & icacls.exe (Join-Path $Path '*') /reset /T /Q | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Could not limit who can change what is in $Path (icacls exit $LASTEXITCODE)." }
    }
}

function Lock-BridgeDir {
    # The code: owned and changed only by SYSTEM and Administrators; read and run by everyone, including the
    # bridge's own account (Local Service). Done before anything runs from the folder as Administrator: a folder
    # made at the top of C:\ would otherwise let every user change what is inside it.
    $open = Get-OpenRights $BridgeDir -Contents
    if ($open) {
        Write-Warning ("Until now others could change what is in $BridgeDir ($($open -join '; ')). From now on only " +
                       'Administrators can. If anyone else uses this computer, a fresh copy of the bridge in ' +
                       'C:\Program Files\CaltopoTakBridge is safer than this one: they could have changed it already.')
    }
    Set-ExactAcl $BridgeDir @('S-1-5-18=FullControl', 'S-1-5-32-544=FullControl', 'S-1-5-32-545=ReadAndExecute',
                              'S-1-5-19=ReadAndExecute')
}

function Lock-DataDir {
    # The settings: SYSTEM, Administrators, the bridge and its page (their own task IDs) and the person running
    # this. OWNER RIGHTS (S-1-3-4) with almost nothing: a file the bridge makes is owned by Local Service, and an
    # owner could otherwise change who may read it, so any other Local Service program could open it.
    New-Item -ItemType Directory -Force $DataDir | Out-Null
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $grants = @('S-1-5-18=FullControl', 'S-1-5-32-544=FullControl', "$me=Modify", 'S-1-3-4=Synchronize')
    foreach ($sid in Get-ServiceSids) { $grants += "$sid=Modify" }
    Set-ExactAcl $DataDir $grants
    New-Item -ItemType Directory -Force $LogDir, (Join-Path $DataDir 'certs') | Out-Null
}

function Invoke-Setup {
    Need-Admin '-Setup'
    Assert-SafeParents
    Assert-DataDirOwner
    # The bridge and its page are stopped while their folders are locked and their libraries installed (a
    # library in use can't be replaced), and started again at the end.
    $wasRunning = @(foreach ($t in @($TaskName, $PageTask)) {
        $task = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
        if ($task -and $task.State -eq 'Running') { $t }
    })
    try {
        foreach ($t in $wasRunning) { Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue }
        Stop-Ours '*caltopo_tak_bridge run*'
        Stop-Ours '*caltopo_tak_setup serve*'
        Set-Up
    } finally {
        foreach ($t in $wasRunning) { Start-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue }
    }
}

function Set-Up {
    Lock-BridgeDir
    $venv = Join-Path $BridgeDir 'venv'
    if ((Test-Path $Python) -and -not (Test-AdminOnlyPath (Get-VenvHome))) {
        # Made from a Python that isn't one only Administrators can change: make it again from one that is.
        $py = Find-Python
        Write-Host "The bridge's Python folder was made from $(Get-VenvHome). Making it again from $py..." -ForegroundColor Cyan
        Start-Sleep 2
        Remove-Item -Recurse -Force $venv
    }
    if (-not (Test-Path $Python)) {
        $py = Find-Python
        Write-Host 'Making the bridge''s own Python folder (venv)...' -ForegroundColor Cyan
        & $py -I -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "Could not make the venv (exit $LASTEXITCODE)." }
    }
    Write-Host 'Installing what the bridge needs...' -ForegroundColor Cyan
    Install-Libraries

    Lock-DataDir
    if (-not (Test-Path $Config)) {
        Copy-Item (Join-Path $BridgeDir 'config.example.yaml') $Config
        Write-Host "Made $Config from config.example.yaml"
    }

    $choose = $true
    if (Test-PagePassword) {
        $choose = (Read-Host 'The setup page already has a password. Choose a new one? [y/N]') -match '^[Yy]'
    }
    if ($choose) {
        Push-Location $BridgeDir
        try { & $Python -E -m caltopo_tak_setup set-password -c $Config --port $PagePort } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) { throw "Could not save the page password (exit $LASTEXITCODE)." }
    }
    Write-Host ''
    Write-Host 'Done. Next: .\CaltopoBridge.ps1 -Install to run the bridge and its setup page in the background.' -ForegroundColor Green
}

function Ask-Firewall {
    if (-not (Test-Admin)) { return }
    $existing = Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue
    if ($existing) {
        # Kept on the page's port when -PagePort changes.
        if ("$(($existing | Get-NetFirewallPortFilter).LocalPort)" -ne "$PagePort") {
            $existing | Set-NetFirewallRule -LocalPort $PagePort
        }
    } else {
        $other = (Read-Host 'Allow other computers on this network to open the setup page? [y/N]') -match '^[Yy]'
        if ($other) {
            New-NetFirewallRule -DisplayName $FirewallRule -Direction Inbound -Protocol TCP -LocalPort $PagePort -Action Allow -Profile Domain, Private | Out-Null
        }
    }
}

function Stop-Ours([string]$Like) {
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -like $Like -and $_.ProcessId -ne $PID } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Invoke-Page {
    Need-Setup
    Ask-Firewall
    Start-Job -ScriptBlock { param($u) Start-Sleep 3; Start-Process $u } -ArgumentList "https://localhost:$PagePort" | Out-Null
    Write-Host "Setup page: https://localhost:$PagePort  (Ctrl+C here to close it)" -ForegroundColor Cyan
    Write-Host 'Your browser will warn that the page''s certificate isn''t trusted. That is expected: the page made its own.'
    Push-Location $BridgeDir
    try { & $Python -E -m caltopo_tak_setup serve -c $Config --port $PagePort --listen (Get-PageListen) } finally { Pop-Location }
}

function Rotate-Log([string]$Path) {
    for ($i = 4; $i -ge 1; $i--) {
        if (Test-Path "$Path.$i") { Move-Item -Force "$Path.$i" "$Path.$($i + 1)" }
    }
    if (Test-Path $Path) { Move-Item -Force $Path "$Path.1" }
}

function Invoke-Run {
    Need-Setup
    $others = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -like '*caltopo_tak_bridge run*' -and $_.ProcessId -ne $PID }
    if ($others) {
        throw "A bridge is already running (process $(@($others.ProcessId) -join ', ')). Stop it first so the two don't send everything twice."
    }
    New-Item -ItemType Directory -Force $LogDir | Out-Null
    Set-Location $BridgeDir
    $pageProc = $null
    if (-not $Service) {
        $running = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" | Where-Object { $_.CommandLine -like '*caltopo_tak_setup serve*' }
        if (-not $running) {
            $pageProc = Start-Process -FilePath $Python -ArgumentList @('-E', '-m', 'caltopo_tak_setup', 'serve', '-c', "`"$Config`"", '--port', $PagePort, '--listen', (Get-PageListen)) `
                          -WorkingDirectory $BridgeDir -NoNewWindow -PassThru `
                          -RedirectStandardOutput (Join-Path $LogDir 'page-console.log') -RedirectStandardError (Join-Path $LogDir 'page-console.err')
        }
        Write-Host "Setup page: https://localhost:$PagePort" -ForegroundColor Cyan
    }
    try { Run-Loop } finally { if ($pageProc -and -not $pageProc.HasExited) { Stop-Process -Id $pageProc.Id -Force } }
}

function Run-Loop {
    $delay = 15
    while ($true) {
        $started = Get-Date
        if ($Service) {
            $console = Join-Path $LogDir 'service-console.log'
            Rotate-Log $console
            Rotate-Log "$console.err"
            $p = Start-Process -FilePath $Python -ArgumentList @('-E', '-m', 'caltopo_tak_bridge', 'run', '-c', "`"$Config`"") `
                   -WorkingDirectory $BridgeDir -NoNewWindow -PassThru -Wait `
                   -RedirectStandardOutput $console -RedirectStandardError "$console.err"
            $code = $p.ExitCode
        } else {
            Write-Host 'Starting the bridge (Ctrl+C stops the bridge and the setup page)...' -ForegroundColor Cyan
            & $Python -E -m caltopo_tak_bridge run -c $Config
            $code = $LASTEXITCODE
        }
        if ($code -eq 3) {
            Write-Warning 'The bridge stopped because CalTopo turned the credential down. It will not restart by itself. Fix the credential on the setup page, then run -Restart.'
            exit 3
        }
        if (-not $Service) { Write-Host "The bridge stopped (exit $code)."; exit $code }
        if (((Get-Date) - $started).TotalMinutes -gt 10) { $delay = 15 }
        if ($code -eq 4) { $delay = 300 }
        Start-Sleep -Seconds $delay
        $delay = [Math]::Min($delay * 2, 300)
    }
}

function Invoke-Install {
    Need-Admin '-Install'
    Need-Setup
    if (-not (Test-PagePassword)) { throw 'The setup page has no password yet. Run .\CaltopoBridge.ps1 -Setup first: it asks for one.' }
    # Checked before anything is stopped: a refused install leaves what is running as it was.
    Assert-SafeParents
    Assert-DataDirOwner
    Ask-Firewall
    # Anything already running (an earlier install, or -Run / -Page by hand) is stopped first,
    # so the background copies don't clash with it.
    foreach ($t in @($TaskName, $PageTask)) { Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue }
    Stop-Ours '*caltopo_tak_bridge run*'
    Stop-Ours '*caltopo_tak_setup serve*'
    if (-not (Test-AdminOnlyPath (Get-VenvHome))) {
        throw "The bridge's Python folder was made from $(Get-VenvHome), which isn't one only Administrators can change. " +
              'Run .\CaltopoBridge.ps1 -Setup again: it makes it again from a Python installed for all users. ' + $NeedPython
    }
    # An update may come with newer libraries (security fixes).
    Write-Host 'Checking what the bridge needs is up to date...' -ForegroundColor Cyan
    Lock-BridgeDir
    Install-Libraries
    # Windows' Local Service account, with each task given its own ID (so the settings folder can be limited to
    # the bridge and its page, not every service running as Local Service) and only the one right a program
    # needs to open files. Above all, not the right to act as another account (SeImpersonatePrivilege), which
    # would let a fault in the page be turned into full control of the computer.
    $principal = New-ScheduledTaskPrincipal -UserId 'LOCALSERVICE' -LogonType ServiceAccount -RunLevel Limited `
                   -ProcessTokenSidType Unrestricted -RequiredPrivilege 'SeChangeNotifyPrivilege'
    $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                   -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
                   -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

    $trigger = New-ScheduledTaskTrigger -AtStartup
    $trigger.Delay = 'PT1M'
    $action = New-ScheduledTaskAction -Execute $ps -WorkingDirectory $PSScriptRoot `
                -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Run -Service"
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description "CalTopo to TAK bridge ($PSCommandPath)" -Force | Out-Null

    $pageAction = New-ScheduledTaskAction -Execute $Python -WorkingDirectory $BridgeDir `
                    -Argument "-E -m caltopo_tak_setup serve -c `"$Config`" --port $PagePort --listen $(Get-PageListen)"
    Register-ScheduledTask -TaskName $PageTask -Action $pageAction -Trigger (New-ScheduledTaskTrigger -AtStartup) `
        -Principal $principal -Settings $settings -Description "CalTopo TAK Bridge setup page" -Force | Out-Null

    # Let the page's Start button run the bridge task: the page's own task ID may read and run it, nothing more.
    # (Windows itself also lets every program running as Local Service start a task that runs as Local Service,
    # and puts that entry back if it is taken off. Starting it only runs the bridge.)
    try {
        $who = $null
        try { $who = (New-Object Security.Principal.NTAccount("NT TASK\$PageTask")).Translate([Security.Principal.SecurityIdentifier]).Value } catch { }
        if (-not $who) { $who = 'LS' }
        $sched = New-Object -ComObject Schedule.Service
        $sched.Connect()
        $task = $sched.GetFolder('\').GetTask($TaskName)
        $sd = $task.GetSecurityDescriptor(4)
        if ($sd -notmatch ";;;$([regex]::Escape($who))\)") { $task.SetSecurityDescriptor($sd + "(A;;GRGX;;;$who)", 0) }
    } catch {
        Write-Warning "The setup page's Start button may not be able to start the bridge: $($_.Exception.Message). Use -Restart instead."
    }
    foreach ($t in @($TaskName, $PageTask)) {
        $who = (Get-ScheduledTask -TaskName $t).Principal.UserId
        if ($who -notmatch 'LOCAL ?SERVICE') { throw "The task '$t' would run as '$who', not Local Service. Nothing was started." }
    }
    # After the tasks are made, so the settings folder can be opened to each task's own ID.
    Write-Host "Setting who may change the bridge's settings..." -ForegroundColor Cyan
    try {
        Lock-DataDir
    } catch {
        # Not left to start at the next boot with a settings folder it can't open.
        foreach ($t in @($TaskName, $PageTask)) { Disable-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue | Out-Null }
        throw "$($_.Exception.Message) The bridge's startup tasks are turned off until -Install succeeds."
    }
    Start-ScheduledTask -TaskName $TaskName
    Start-ScheduledTask -TaskName $PageTask

    $lnk = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'CalTopo TAK Bridge.url'
    Set-Content -Path $lnk -Value "[InternetShortcut]`r`nURL=https://localhost:$PagePort/`r`n" -Encoding ASCII
    Write-Host ''
    Write-Host 'The bridge and its setup page are running in the background, and start with Windows from now on.' -ForegroundColor Green
    Write-Host "Open the setup page with the 'CalTopo TAK Bridge' shortcut on the desktop, or https://localhost:$PagePort"
    Show-PageFingerprint
    Start-Process "https://localhost:$PagePort"
}

function Invoke-Uninstall {
    Need-Admin '-Uninstall'
    foreach ($t in @($TaskName, $PageTask)) {
        if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $t -Confirm:$false
        }
    }
    Stop-Ours '*caltopo_tak_bridge run*'
    Stop-Ours '*caltopo_tak_setup serve*'
    Remove-Item (Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'CalTopo TAK Bridge.url') -ErrorAction SilentlyContinue
    Get-NetFirewallRule -DisplayName $FirewallRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host 'The bridge and setup page are stopped and no longer start with Windows. Settings in ProgramData are kept.'
}

function Invoke-Restart {
    Need-Admin '-Restart'
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { throw 'The bridge isn''t set to start with Windows. Use -Install, or -Run.' }
    Remove-Item (Join-Path $DataDir 'bridge.stopped') -ErrorAction SilentlyContinue
    Stop-ScheduledTask -TaskName $TaskName
    Stop-Ours '*caltopo_tak_bridge run*'
    Start-Sleep 2
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Restarted.' -ForegroundColor Green
}

function Invoke-Status {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) { Write-Host "Startup task: $($t.State)" } else { Write-Host 'Startup task: not installed (or open this window as Administrator to see it)' }
    $statusFile = Join-Path $DataDir 'status.json'
    if (Test-Setting $statusFile) {
        # Windows PowerShell 5.1 reads a file as the older Windows text format unless told it is UTF-8, which
        # garbles accented letters in map and TAK user names.
        $s = Get-Content $statusFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $age = [int]((([DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) - $s.time))
        if ($age -gt 30) { Write-Host "Bridge: not running (last report $age seconds ago)" -ForegroundColor Yellow }
        elseif ($s.waiting) { Write-Host "Bridge: waiting for its settings: $($s.waiting)" -ForegroundColor Yellow }
        elseif ($s.paused -and $s.paused_why -and $s.paused_why -notmatch '^stopped from the setup page') { Write-Host "Bridge: stopped. $($s.paused_why) Or run -Restart." -ForegroundColor Yellow }
        elseif ($s.paused) { Write-Host 'Bridge: stopped from the setup page (press Start there, or run -Restart)' -ForegroundColor Yellow }
        else { Write-Host 'Bridge: running' -ForegroundColor Green }
        foreach ($p in $s.tak.PSObject.Properties) { Write-Host ("  TAK {0}: {1}" -f $p.Name, $(if ($p.Value.connected) { 'connected' } else { 'not connected' })) }
        foreach ($m in $s.maps) { Write-Host ("  Map {0} ({1}): {2} {3}" -f $m.title, $m.id, $m.state, $m.error) }
    }
    Show-PageFingerprint
    $log = Join-Path $LogDir 'bridge.log'
    if (Test-Setting $log) { Write-Host ''; Get-Content $log -Tail 15 -Encoding UTF8 }
}

switch ($PSCmdlet.ParameterSetName) {
    'Setup'     { Invoke-Setup }
    'Page'      { Invoke-Page }
    'Run'       { Invoke-Run }
    'Install'   { Invoke-Install }
    'Uninstall' { Invoke-Uninstall }
    'Restart'   { Invoke-Restart }
    'Status'    { Invoke-Status }
    default     { Get-Help $PSCommandPath -Detailed }
}
