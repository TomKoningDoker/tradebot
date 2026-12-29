Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = dir
pyw = """" & dir & "\.venv\Scripts\pythonw.exe"""
script = """" & dir & "\scripts\launch_app.py"""
shell.Run pyw & " " & script & " --demo", 0, False
