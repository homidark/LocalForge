; LocalForge NSIS installer
; Build with: makensis /V2 localforge.nsi   (from installer/)
; Expects ..\dist\LocalForge\ to exist (PyInstaller onedir output).
;
; The installer builds for one product identity. A plain build installs
; "LocalForge"; a branded clone (for example BETA2) installs beside it:
; its own program folder, its own Start menu group, its own Add/Remove
; Programs entry and its own command-line tool.
;
; Identity is passed on the command line:
;
;   /DVERSION=1.9.0-BETA2     the version shown by the installer
;   /DPRODUCTVERSION=1.9.0.2  the numeric file version (X.X.X.X)
;   /DAPPNAME="LocalForge BETA2"   display name, folder, registry, shortcuts
;   /DCLINAME=localforge-beta2.exe the command-line tool this build installs
;   /DSTATESUB=\brands\BETA2       the per-build state folder under the
;                                  shared %LOCALAPPDATA%\LocalForge home
;   /DAPPDIR=LocalForgeBETA2        the payload folder in dist\app
;   /DOUTNAME=LocalForge-BETA2-1.9.0-BETA2-Setup.exe   the installer file name
;
; Models and the llama.cpp runtime always stay in the shared home, so a
; clone reuses the library the user already downloaded.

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
!ifndef APPNAME
  !define APPNAME     "LocalForge"
!endif
!ifndef CLINAME
  !define CLINAME     "localforge.exe"
!endif
!ifndef STATESUB
  !define STATESUB    ""
!endif
!define PUBLISHER   "LocalForge"
!ifndef VERSION
  !define VERSION   "1.9.0-beta"
!endif
!ifndef PRODUCTVERSION
  !define PRODUCTVERSION "1.9.0.0"
!endif
; The payload folder inside dist\app that this build copies.
!ifndef APPDIR
  !define APPDIR     "LocalForge"
!endif
; The installer file name.
!ifndef OUTNAME
  !define OUTNAME    "LocalForge-${VERSION}-Setup.exe"
!endif
!define EXENAME     "LocalForge.exe"
!define UNINSTKEY   "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPNAME}"
!define APPKEY      "Software\${APPNAME}"

; The shared home holds the model library and the llama.cpp runtime.
!define SHAREDDATA  "$LOCALAPPDATA\LocalForge"
; The per-build state holds the settings, chats, logs and workspace.
!define STATEDATA   "$LOCALAPPDATA\LocalForge${STATESUB}"

Name "${APPNAME} ${VERSION}"
BrandingText "${APPNAME} · local inference workbench"
OutFile "..\dist\installer\${OUTNAME}"
InstallDir "$PROGRAMFILES64\${APPNAME}"
InstallDirRegKey HKLM "${APPKEY}" "InstallDir"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
SetCompressorDictSize 32
Icon "${ROOT}\assets\localforge.ico"
UninstallIcon "${ROOT}\assets\localforge.ico"

VIProductVersion "${PRODUCTVERSION}"
VIAddVersionKey "ProductName"     "${APPNAME}"
VIAddVersionKey "ProductVersion"  "${VERSION}"
VIAddVersionKey "CompanyName"     "${PUBLISHER}"
VIAddVersionKey "FileDescription" "${APPNAME} installer"
VIAddVersionKey "FileVersion"     "${VERSION}"
VIAddVersionKey "LegalCopyright"  "© 2026 ${PUBLISHER}"

!define MUI_ABORTWARNING
!define MUI_ICON "${ROOT}\assets\localforge.ico"
!define MUI_UNICON "${ROOT}\assets\localforge.ico"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_BITMAP "${ROOT}\assets\header.bmp"
!define MUI_WELCOMEFINISHPAGE_BITMAP "${ROOT}\assets\welcome.bmp"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXENAME}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APPNAME}"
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

        MessageBox MB_YESNO|MB_ICONQUESTION "${APPNAME} $ExistingVersion is already installed.$\n$\nLocation: $ExistingInstallDir$\n$\nYes = Repair the existing installation$\nNo = Reinstall ${APPNAME}" IDYES repair_existing IDNO reinstall_existing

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

; The installer and the uninstaller need their own copy: NSIS keeps the
; "un." functions apart from the plain ones, and the string helper that
; works in the uninstaller is the "Un" flavour.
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
    ; Only the instances running from this install folder are closed, so a
    ; clone never shuts the release it was cloned from.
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
            DetailPrint "Reinstall selected - removing the previous ${APPNAME} payload…"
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

    File /r "${ROOT}\dist\app\${APPDIR}\*.*"
    File "/oname=README.md" "${ROOT}\README.md"

    ; Per-machine registry metadata
    WriteRegStr HKLM "${APPKEY}" "InstallDir" "$INSTDIR"
    WriteRegStr HKLM "${APPKEY}" "Version" "${VERSION}"

    ; Add/Remove Programs entry
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayName"     "${APPNAME}"
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayVersion"  "${VERSION}"
    WriteRegStr HKLM "${UNINSTKEY}" "Publisher"       "${PUBLISHER}"
    WriteRegStr HKLM "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKLM "${UNINSTKEY}" "DisplayIcon"     "$INSTDIR\${EXENAME}"
    WriteRegStr HKLM "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKLM "${UNINSTKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKLM "${UNINSTKEY}" "NoModify" 1
    WriteRegDWORD HKLM "${UNINSTKEY}" "NoRepair" 1
    WriteRegStr HKLM "${UNINSTKEY}" "URLInfoAbout" "https://huggingface.co"

    WriteUninstaller "$INSTDIR\Uninstall.exe"

    ; The app keeps models and runtimes outside Program Files, shared by
    ; every installed build. Settings, chats and logs belong to this build.
    CreateDirectory "${SHAREDDATA}\runtime"
    CreateDirectory "${SHAREDDATA}\models"
    CreateDirectory "${STATEDATA}\workspace"
    CreateDirectory "${STATEDATA}\logs"

    ; Models Folder and Workspace Folder shortcuts
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Models Folder.lnk" \
        "${SHAREDDATA}\models"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Workspace Folder.lnk" \
        "${STATEDATA}\workspace"
SectionEnd

Section "Start menu shortcuts" SEC_START
    SetShellVarContext all
    CreateDirectory "$SMPROGRAMS\${APPNAME}"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" \
        "$INSTDIR\${EXENAME}" "" "$INSTDIR\${EXENAME}" 0
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Models Folder.lnk" \
        "${SHAREDDATA}\models"
    CreateShortCut "$SMPROGRAMS\${APPNAME}\Workspace Folder.lnk" \
        "${STATEDATA}\workspace"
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
    File "/oname=${CLINAME}" "${ROOT}\dist\cli\localforge.exe"
    Call AddCliToPath
SectionEnd

Section "llama.cpp runtime (CMD engine)" SEC_RUNTIME
    DetailPrint "Installing the llama.cpp CPU runtime for the CMD engine…"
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

Section /o "Ollama (OLLAMA engine)" SEC_OLLAMA
    DetailPrint "Installing Ollama for the OLLAMA engine…"
    SetOutPath "$TEMP"
    File "/oname=install_ollama.ps1" "${ROOT}\installer\install_ollama.ps1"
    nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -File "$TEMP\install_ollama.ps1"'
    Pop $0
    ${If} $0 == 0
        DetailPrint "Ollama ready - the OLLAMA engine can run."
    ${Else}
        DetailPrint "Ollama could not be installed (error $0)."
        DetailPrint "You can install it later from https://ollama.com/download"
    ${EndIf}
    Delete "$TEMP\install_ollama.ps1"
SectionEnd

Section "-Remove CLI when not selected" SEC_CLI_CLEANUP
    SectionGetFlags ${SEC_CLI} $0
    IntOp $0 $0 & ${SF_SELECTED}
    ${If} $0 == 0
        Call RemoveCliFromPath
        Delete "$INSTDIR\cli\${CLINAME}"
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
    !insertmacro MUI_HEADER_TEXT "Ready to install" "Review these options before installation"
    nsDialogs::Create 1018
    Pop $SummaryDialog
    ${If} $SummaryDialog == error
        Abort
    ${EndIf}

    StrCpy $SummaryText "Install folder: $INSTDIR"
    !insertmacro AppendSectionSummary ${SEC_CLI} "Command-line interface (CLI)"
    !insertmacro AppendSectionSummary ${SEC_RUNTIME} "llama.cpp CPU runtime"
    !insertmacro AppendSectionSummary ${SEC_OLLAMA} "Ollama"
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
    !insertmacro MUI_HEADER_TEXT "Command-line interface" "Optional LocalForge CLI setup"
    nsDialogs::Create 1018
    Pop $SummaryDialog
    ${If} $SummaryDialog == error
        Abort
    ${EndIf}

    ${NSD_CreateLabel} 0 0 100% 18u "Optional LocalForge command-line interface"
    Pop $SummaryLabel
    ${NSD_CreateLabel} 0 24u 100% 110u \
        "If you selected the CLI component, setup installs ${CLINAME} and adds it to PATH.$\r$\n$\r$\nOpen a new terminal and run: ${CLINAME} --help$\r$\n$\r$\nThe first time you open ${APPNAME}, a quick-start tutorial will show you how to find a model, choose an engine and start chatting."
    Pop $SummaryLabel
    nsDialogs::Show
FunctionEnd

Function CliInfoPageLeave
FunctionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_MAIN} \
        "The application, the PySide6 runtime and all bundled components."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_CLI} \
        "Install the command-line interface and add the CLI folder to PATH."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_START} \
        "Add ${APPNAME} to the Start menu."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} \
        "Place a ${APPNAME} shortcut on the desktop."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_RUNTIME} \
        "Download the llama.cpp CPU binaries so the CMD engine can run models."
    !insertmacro MUI_DESCRIPTION_TEXT ${SEC_OLLAMA} \
        "Install Ollama so the OLLAMA engine can run models."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

; ---------------------------------------------------------------- uninstall
Section "Uninstall"
    SetShellVarContext all
    ; Only the instances running from this install folder are closed, so
    ; uninstalling a clone never shuts down the release beside it.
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
    Delete "$INSTDIR\cli\${CLINAME}"
    RMDir "$INSTDIR\cli"
    Delete "$INSTDIR\*.dll"
    Delete "$INSTDIR\*.pyd"
    Delete "$INSTDIR\*.exe"
    Delete "$INSTDIR\*.md"
    Delete "$INSTDIR\*.txt"
    RMDir "$INSTDIR"

    DeleteRegKey HKLM "${UNINSTKEY}"
    DeleteRegKey HKLM "${APPKEY}"

    ; This build's own state (settings, chats, logs, workspace). The model
    ; library and the runtime live in the shared home and are kept.
    MessageBox MB_YESNO|MB_ICONQUESTION \
        "Also delete this build's settings, chats and logs?$\n$\nLocation: ${STATEDATA}" \
        IDNO keep_data
        RMDir /r "${STATEDATA}"
    keep_data:
SectionEnd
