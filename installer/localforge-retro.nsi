; LocalForge RETRO - NSIS installer (CRT terminal edition)
; Build with: makensis /V2 /DVERSION=1.8.0 localforge-retro.nsi   (from installer/)
; Expects ..\dist\app\LocalForge\ to exist (PyInstaller onedir output).
;
; The retro edition installs beside a normal LocalForge: its own program
; folder, its own Start menu group and its own Add/Remove Programs entry.
; Models, runtimes and settings stay in %LOCALAPPDATA%\LocalForge so both
; builds share the same library.

Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "StrFunc.nsh"
!include "nsDialogs.nsh"
${Using:StrFunc} StrStr
${Using:StrFunc} StrRep
${Using:StrFunc} UnStrRep

!define ROOT "${__FILEDIR__}\.."
!define APPNAME     "LocalForge Retro"
!define PUBLISHER   "LocalForge"
!ifndef VERSION
  !define VERSION   "1.9.0-beta"
!endif
!ifndef PRODUCTVERSION
  !define PRODUCTVERSION "1.9.0.0"
!endif
!define EDITION     "RETRO"
!define EXENAME     "LocalForge.exe"
!define UNINSTKEY   "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}"
!define APPKEY      "Software\${APPNAME}"

Name "${APPNAME} ${VERSION}"
BrandingText "${APPNAME} · CRT terminal edition"
OutFile "..\dist\installer\LocalForge-${VERSION}-Retro-Setup.exe"
InstallDir "$PROGRAMFILES64\LocalForge Retro"
InstallDirRegKey HKLM "${APPKEY}" "InstallDir"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
SetCompressorDictSize 32
Icon "${ROOT}\assets\retro.ico"
UninstallIcon "${ROOT}\assets\retro.ico"

VIProductVersion "${PRODUCTVERSION}"
VIAddVersionKey "ProductName"     "${APPNAME}"
VIAddVersionKey "ProductVersion"  "${VERSION}-${EDITION}"
VIAddVersionKey "CompanyName"     "${PUBLISHER}"
VIAddVersionKey "FileDescription" "${APPNAME} installer"
VIAddVersionKey "FileVersion"     "${VERSION}"
VIAddVersionKey "LegalCopyright"  "© 2026 ${PUBLISHER}"

!define MUI_ABORTWARNING
!define MUI_ICON "${ROOT}\assets\retro.ico"
!define MUI_UNICON "${ROOT}\assets\retro.ico"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_BITMAP "${ROOT}\assets\retro-header.bmp"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${ROOT}\assets\retro-welcome.bmp"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXENAME}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch LocalForge Retro"
!define MUI_FINISHPAGE_LINK "Open the project README"
!define MUI_FINISHPAGE_LINK_LOCATION "$INSTDIR\README.md"

!insertmacro MUI_PAGE_WELCOME
!define MUI_LICENSEPAGE_TEXT_TOP "Please review the LocalForge license and third-party component notices."
!insertmacro MUI_PAGE_LICENSE "${ROOT}\assets\license.txt"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
Page custom CliInfoPageCreate CliInfoPageLeave
Page custom SummaryPageCreate SummaryPageLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ------------------------------------------------------------------ helpers
Var ExistingInstallDir
Var ExistingVersion
Var ExistingChoice
Var CliPathValue
Var CliPathMatch
Var SummaryDialog
Var SummaryLabel
Var SummaryText

Function .onInit
    StrCpy $ExistingInstallDir ""
    StrCpy $ExistingVersion ""
    StrCpy $ExistingChoice "repair"

    ReadRegStr $ExistingVersion HKLM "${UNINSTKEY}" "DisplayVersion"
    ReadRegStr $ExistingInstallDir HKLM "${APPKEY}" "InstallDir"
    ${If} $ExistingInstallDir == ""
        ReadRegStr $ExistingInstallDir HKLM "${UNINSTKEY}" "InstallLocation"
    ${EndIf}

    ${If} $ExistingInstallDir != ""
    ${AndIf} ${FileExists} "$ExistingInstallDir\${EXENAME}"
        ${If} $ExistingVersion == ""
            StrCpy $ExistingVersion "an earlier version"
        ${EndIf}

        ; Silent upgrades must never wait on a modal prompt.
        IfSilent reinstall_existing

        MessageBox MB_YESNO|MB_ICONQUESTION "LocalForge Retro $ExistingVersion is already installed.$\n$\nLocation: $ExistingInstallDir$\n$\nYes = Repair the existing installation$\nNo = Reinstall LocalForge Retro" IDYES repair_existing IDNO reinstall_existing

        repair_existing:
            StrCpy $ExistingChoice "repair"
            Goto check_done
        reinstall_existing:
            StrCpy $ExistingChoice "reinstall"
            Goto check_done
        check_done:
    ${EndIf}
FunctionEnd

Function AddCliToPath
    ReadRegStr $CliPathValue HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path"
    ${StrStr} $CliPathMatch "$CliPathValue" "$INSTDIR\cli"
    ${If} $CliPathMatch == ""
        ${If} $CliPathValue == ""
            StrCpy $CliPathValue "$INSTDIR\cli"
        ${Else}
            StrCpy $CliPathValue "$CliPathValue;$INSTDIR\cli"
        ${EndIf}
        WriteRegExpandStr HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path" "$CliPathValue"
        WriteRegDWORD HKLM "${APPKEY}" "CliPathAdded" 1
        System::Call 'user32::SendMessageTimeoutW(p 0xFFFF, i 0x001A, p 0, w "Environment", i 2, i 5000, *p .r0)'
    ${EndIf}
FunctionEnd

Function RemoveCliFromPath
    ReadRegDWORD $1 HKLM "${APPKEY}" "CliPathAdded"
    ${If} $1 == 1
        ReadRegStr $0 HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path"
        ${StrRep} $0 "$0" ";$INSTDIR\cli" ""
        ${StrRep} $0 "$0" "$INSTDIR\cli;" ""
        ${If} $0 == "$INSTDIR\cli"
            StrCpy $0 ""
        ${EndIf}
        WriteRegExpandStr HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path" "$0"
        DeleteRegValue HKLM "${APPKEY}" "CliPathAdded"
        System::Call 'user32::SendMessageTimeoutW(p 0xFFFF, i 0x001A, p 0, w "Environment", i 2, i 5000, *p .r0)'
    ${EndIf}
FunctionEnd

Function un.RemoveCliFromPath
    ReadRegDWORD $1 HKLM "${APPKEY}" "CliPathAdded"
    ${If} $1 == 1
        ReadRegStr $0 HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path"
        ${UnStrRep} $0 "$0" ";$INSTDIR\cli" ""
        ${UnStrRep} $0 "$0" "$INSTDIR\cli;" ""
        ${If} $0 == "$INSTDIR\cli"
            StrCpy $0 ""
        ${EndIf}
        WriteRegExpandStr HKLM "SYSTEM\CurrentControlSet\Control\Session Manager\Environment" "Path" "$0"
        DeleteRegValue HKLM "${APPKEY}" "CliPathAdded"
        System::Call 'user32::SendMessageTimeoutW(p 0xFFFF, i 0x001A, p 0, w "Environment", i 2, i 5000, *p .r0)'
    ${EndIf}
FunctionEnd

!macro KillRunning
    Push $OUTDIR
    DetailPrint "Closing any running ${APPNAME} instance…"
    SetOutPath "$TEMP"
    File "/oname=close_running.ps1" "${ROOT}\installer\close_running.ps1"
    ; Only the instances running from this install folder are closed, so the
    ; retro edition never shuts down a normal LocalForge.
    nsExec::ExecToLog '"$WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$TEMP\close_running.ps1" -InstallDir "$INSTDIR"'
    Pop $0
    Delete "$TEMP\close_running.ps1"
    Sleep 500
    Pop $OUTDIR
!macroend

; -------------------------------------------------------------------- pages
Section "!${APPNAME} (required)" SEC_MAIN
    SectionIn RO
    SetShellVarContext all
    SetOutPath "$INSTDIR"
    SetOverwrite on

    !insertmacro KillRunning

    ${If} $ExistingChoice == "reinstall"
        ${If} $ExistingInstallDir != ""
        ${AndIf} $INSTDIR == $ExistingInstallDir
            DetailPrint "Reinstall selected - removing the previous payload…"
            RMDir /r "$INSTDIR\_internal"
            RMDir /r "$INSTDIR\assets"
            Delete "$INSTDIR\*.dll"
            Delete "$INSTDIR\*.pyd"
            Delete "$INSTDIR\*.exe"
            Delete "$INSTDIR\*.md"
            Delete "$INSTDIR\*.txt"
        ${EndIf}
    ${Else}
        DetailPrint "Repair selected - preserving user data and settings…"
    ${EndIf}

    File /r "${ROOT}\dist\app\LocalForge\*.*"
    File "/oname=README.md" "${ROOT}\README-retro.md"

    ; Per-machine registry metadata
    WriteRegStr HKLM "${APPKEY}" "InstallDir" "$INSTDIR"
    WriteRegStr HKLM "${APPKEY}" "Version" "${VERSION}"
    WriteRegStr HKLM "${APPKEY}" "Edition" "${EDITION}"

    ; Add/Remove Programs entry
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayName"     "${APPNAME} ${VERSION}"
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayVersion"  "${VERSION}-${EDITION}"
    WriteRegStr HKLM "${UNINSTKEY}" "Publisher"       "${PUBLISHER}"
    WriteRegStr HKLM "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayIcon"     "$INSTDIR\${EXENAME}"
    WriteRegStr HKLM "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKLM "${UNINSTKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKLM "${UNINSTKEY}" "NoModify" 1
    WriteRegDWORD HKLM "${UNINSTKEY}" "NoRepair" 1
    WriteRegStr HKLM "${UNINSTKEY}" "URLInfoAbout" "https://huggingface.co"

    WriteUninstaller "$INSTDIR\Uninstall.exe"

    ; The app keeps models, runtimes and settings outside Program Files.
    CreateDirectory "$LOCALAPPDATA\LocalForge\runtime"
    CreateDirectory "$LOCALAPPDATA\LocalForge\models"
    CreateDirectory "$LOCALAPPDATA\LocalForge\workspace"
SectionEnd

Section "Start menu shortcuts" SEC_START
    SetShellVarContext all
    CreateDirectory "$SMPROGRAMS\${APPNAME}"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" \
        "$INSTDIR\${EXENAME}" "" "$INSTDIR\${EXENAME}" 0
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Models Folder.lnk" \
        "$LOCALAPPDATA\LocalForge\models"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Workspace Folder.lnk" \
        "$LOCALAPPDATA\LocalForge\workspace"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME} README.lnk" \
        "$INSTDIR\README.md"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Uninstall ${APPNAME}.lnk" \
        "$INSTDIR\Uninstall.exe"
SectionEnd

Section "Desktop shortcut" SEC_DESKTOP
    SetShellVarContext all
    CreateShortCut "$DESKTOP\${APPNAME}.lnk" \
        "$INSTDIR\${EXENAME}" "" "$INSTDIR\${EXENAME}" 0
SectionEnd

Section "LocalForge command-line interface (CLI)" SEC_CLI
    CreateDirectory "$INSTDIR\cli"
    SetOutPath "$INSTDIR\cli"
    File "${ROOT}\dist\cli\localforge.exe"
    Call AddCliToPath
SectionEnd

Section "llama.cpp runtime (CMD engine)" SEC_RUNTIME
    DetailPrint "Installing the llama.cpp CPU runtime…"
    SetOutPath "$TEMP"
    File "/oname=install_runtime.ps1" "${ROOT}\installer\install_runtime.ps1"
    nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -File "$TEMP\install_runtime.ps1"'
    Pop $0
    ${If} $0 == 0
        DetailPrint "llama.cpp runtime ready - the CMD engine can run."
    ${Else}
        DetailPrint "The llama.cpp runtime could not be downloaded (error $0)."
        DetailPrint "You can install it later from Runtime > Install CPU runtime."
    ${EndIf}
    Delete "$TEMP\install_runtime.ps1"
SectionEnd

Section "-Remove CLI when not selected" SEC_CLI_CLEANUP
    SectionGetFlags ${SEC_CLI} $0
    IntOp $0 $0 & ${SF_SELECTED}
    ${If} $0 == 0
        Call RemoveCliFromPath
        Delete "$INSTDIR\cli\localforge.exe"
        RMDir "$INSTDIR\cli"
    ${EndIf}
    ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
    WriteRegDWORD HKLM "${UNINSTKEY}" "EstimatedSize" "$0"
SectionEnd

!macro AppendSectionSummary SECTION_ID LABEL
    SectionGetFlags ${SECTION_ID} $0
    IntOp $0 $0 & ${SF_SELECTED}
    ${If} $0 != 0
        StrCpy $SummaryText "$SummaryText$\r$\nYes - ${LABEL}"
    ${Else}
        StrCpy $SummaryText "$SummaryText$\r$\nNo  - ${LABEL}"
    ${EndIf}
!macroend

Function SummaryPageCreate
    nsDialogs::Create 1018
    Pop $SummaryDialog
    ${If} $SummaryDialog == error
        Abort
    ${EndIf}

    StrCpy $SummaryText "Install folder: $INSTDIR"
    !insertmacro AppendSectionSummary ${SEC_CLI} "Command-line interface (CLI)"
    !insertmacro AppendSectionSummary ${SEC_RUNTIME} "llama.cpp CPU runtime"
    !insertmacro AppendSectionSummary ${SEC_START} "Start menu shortcuts"
    !insertmacro AppendSectionSummary ${SEC_DESKTOP} "Desktop shortcut"

    ${NSD_CreateLabel} 0 0 100% 14u "Review these options before installation:"
    Pop $SummaryLabel
    ${NSD_CreateLabel} 0 22u 100% 125u "$SummaryText"
    Pop $SummaryLabel
    nsDialogs::Show
FunctionEnd

Function SummaryPageLeave
FunctionEnd

Function CliInfoPageCreate
    nsDialogs::Create 1018
    Pop $SummaryDialog
    ${If} $SummaryDialog == error
        Abort
    ${EndIf}

    ${NSD_CreateLabel} 0 0 100% 18u "Optional LocalForge command-line interface"
    Pop $SummaryLabel
    ${NSD_CreateLabel} 0 24u 100% 110u \
        "If you selected the CLI component, setup installs localforge.exe and adds it to PATH.$\r$\n$\r$\nOpen a new terminal and run: localforge --help$\r$\n$\r$\nThe retro edition talks to local models only: no cloud provider, no screen control, no prompt router."
    Pop $SummaryLabel
    nsDialogs::Show
FunctionEnd

Function CliInfoPageLeave
FunctionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_MAIN} \
        "The application, the PySide6 runtime and all bundled components."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_CLI} \
        "Install localforge.exe and add the CLI folder to PATH."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_START} \
        "Add LocalForge Retro to the Start menu."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} \
        "Place a LocalForge Retro shortcut on the desktop."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_RUNTIME} \
        "Download the llama.cpp CPU binaries so the CMD engine can run models."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

; ---------------------------------------------------------------- uninstall
Section "Uninstall"
    SetShellVarContext all
    ; Only the instances running from this install folder are closed, so
    ; uninstalling the retro edition never shuts down a normal LocalForge.
    SetOutPath "$TEMP"
    File "/oname=close_running.ps1" "${ROOT}\installer\close_running.ps1"
    nsExec::ExecToLog '"$WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$TEMP\close_running.ps1" -InstallDir "$INSTDIR"'
    Pop $0
    Delete "$TEMP\close_running.ps1"
    Call un.RemoveCliFromPath

    Delete "$DESKTOP\${APPNAME}.lnk"
    Delete "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk"
    Delete "$SMPROGRAMS\${APPNAME}\Models Folder.lnk"
    Delete "$SMPROGRAMS\${APPNAME}\Workspace Folder.lnk"
    Delete "$SMPROGRAMS\${APPNAME}\${APPNAME} README.lnk"
    Delete "$SMPROGRAMS\${APPNAME}\Uninstall ${APPNAME}.lnk"
    RMDir  "$SMPROGRAMS\${APPNAME}"

    RMDir /r "$INSTDIR\_internal"
    RMDir /r "$INSTDIR\assets"
    Delete "$INSTDIR\cli\localforge.exe"
    RMDir "$INSTDIR\cli"
    Delete "$INSTDIR\*.dll"
    Delete "$INSTDIR\*.pyd"
    Delete "$INSTDIR\*.exe"
    Delete "$INSTDIR\*.md"
    Delete "$INSTDIR\*.txt"
    RMDir "$INSTDIR"

    DeleteRegKey HKLM "${UNINSTKEY}"
    DeleteRegKey HKLM "${APPKEY}"

    ; User data (models, chats, logs) lives outside Program Files.
    MessageBox MB_YESNO|MB_ICONQUESTION \
        "Also delete downloaded models, settings and logs?$\n$\nLocation: $LOCALAPPDATA\LocalForge" \
        IDNO keep_data
        RMDir /r "$LOCALAPPDATA\LocalForge"
    keep_data:
SectionEnd
