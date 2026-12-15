# Adds an "ELRS-GS" shortcut to your Start menu, pointing at the built app.
#   powershell -ExecutionPolicy Bypass -File tools\install_shortcut.ps1
$exe = Join-Path $PSScriptRoot "..\dist\ELRS-GS\ELRS-GS.exe" | Resolve-Path -ErrorAction Stop
$lnk = Join-Path ([Environment]::GetFolderPath("Programs")) "ELRS-GS.lnk"
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = "$exe"
$s.WorkingDirectory = Split-Path "$exe"
$s.IconLocation = "$exe,0"
$s.Description = "ELRS-GS ground station"
$s.Save()
"Start menu shortcut: $lnk"
