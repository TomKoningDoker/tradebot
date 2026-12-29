param(
    [switch]$Desktop,
    [switch]$StartMenu
)

if (-not $Desktop -and -not $StartMenu) {
    $Desktop = $true
    $StartMenu = $true
}

$Root = Split-Path -Parent $PSScriptRoot
$Pyw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$Launch = Join-Path $Root "scripts\launch_app.py"
$Wsh = New-Object -ComObject WScript.Shell

function New-AppShortcut($Folder, $Name, $ArgsStr) {
    $LnkPath = Join-Path $Folder "$Name.lnk"
    $Shortcut = $Wsh.CreateShortcut($LnkPath)
    $Shortcut.TargetPath = $Pyw
    $Shortcut.Arguments = "`"$Launch`" $ArgsStr".Trim()
    $Shortcut.WorkingDirectory = $Root
    $Shortcut.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,21"
    $Shortcut.Description = $Name
    $Shortcut.Save()
    Write-Host "Created shortcut: $LnkPath"
}

if ($Desktop) {
    $DesktopDir = [Environment]::GetFolderPath("Desktop")
    New-AppShortcut $DesktopDir "TradeBot" ""
    New-AppShortcut $DesktopDir "TradeBot (Test Sandbox)" "--demo"
}
if ($StartMenu) {
    $StartDir = Join-Path ([Environment]::GetFolderPath("Programs")) "TradeBot"
    New-Item -ItemType Directory -Force -Path $StartDir | Out-Null
    New-AppShortcut $StartDir "TradeBot" ""
    New-AppShortcut $StartDir "TradeBot (Test Sandbox)" "--demo"
}
