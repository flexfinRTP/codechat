$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktop "CodeChat.lnk"
$exe = Join-Path $root "CodeChat.exe"
$pythonw = Join-Path $root "venv\Scripts\pythonw.exe"
$bat = Join-Path $root "start-codechat.bat"
$target = if (Test-Path $exe) { $exe } elseif (Test-Path $pythonw) { $pythonw } else { $bat }

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $target
$shortcut.Arguments = if ($target -eq $pythonw) { "`"$(Join-Path $root 'launcher.py')`"" } else { "" }
$shortcut.WorkingDirectory = $root
$shortcut.WindowStyle = 7
$shortcut.Description = "Start local CodeChat and llama-server"
$icon = Join-Path $root "static\codechat.ico"
if (Test-Path $icon) {
    $shortcut.IconLocation = "$icon,0"
}
$shortcut.Save()
Write-Output $shortcutPath
