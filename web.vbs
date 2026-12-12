Option Explicit

' Double-click to open Hooks Web without a console, like ClaudeBridge's web.vbs.
Dim shell, files, root, python, loading
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
root = files.GetParentFolderName(WScript.ScriptFullName)
python = files.BuildPath(root, ".venv\Scripts\pythonw.exe")
loading = files.BuildPath(root, "core\py\tools\web-loading.html")

If Not files.FileExists(python) Then
    MsgBox "Set up Hooks once with run.bat, option 3, then open web.vbs again.", vbExclamation, "Hooks Web"
    WScript.Quit 1
End If

shell.CurrentDirectory = root
shell.Run Chr(34) & loading & Chr(34), 1, False
shell.Run Chr(34) & python & Chr(34) & " -m core.py.tools.web --no-browser", 0, False
