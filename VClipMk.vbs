' VClipMk 1.0.10: Completely silent Windows launcher (zero CMD flash)
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = fso.BuildPath(root, ".venv310\Scripts\pythonw.exe")
entry = fso.BuildPath(root, "VClipMk.pyw")

If Not fso.FileExists(pyw) Then
    MsgBox "Środowisko .venv310 nie jest zainstalowane. Uruchom setup.ps1 w PowerShell.", vbCritical, "VClipMk"
    WScript.Quit 1
End If

shell.CurrentDirectory = root
shell.Run """" & pyw & """ """ & entry & """", 0, False
