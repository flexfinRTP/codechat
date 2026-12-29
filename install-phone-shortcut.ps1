$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "CodeChat Mobile.lnk"
$bat = Join-Path $root "start-phone.bat"
$python = Join-Path $root "venv\Scripts\python.exe"
$target = if (Test-Path $bat) { $bat } else { $python }

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $target
$shortcut.Arguments = if ($target -eq $python) { "-u `"$(Join-Path $root 'phone_app.py')`"" } else { "" }
$shortcut.WorkingDirectory = $root
$shortcut.WindowStyle = 1
$shortcut.Description = "Start CodeChat Mobile on this PC"
$icon = Join-Path $root "static\codechat.ico"
if (Test-Path $icon) {
    $shortcut.IconLocation = "$icon,0"
}
$shortcut.Save()
Write-Output $shortcutPath
