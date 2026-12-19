' Launch GAssetVault system tray without showing a console window on Windows.
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetParentFolderName(scriptDir)
pythonw = repoDir & "\.venv\Scripts\pythonw.exe"
shell.CurrentDirectory = repoDir
shell.Run """" & pythonw & """ -m gasset_vault.cli tray", 0, False
