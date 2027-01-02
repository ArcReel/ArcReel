ManifestDPIAware true

!ifndef BUILD_UNINSTALLER
  !macro customInstallMode
    # Keep the existing install mode on auto-update so no wizard page blocks progress.
    ${if} ${isUpdated}
      ${if} $installMode == "all"
        StrCpy $isForceMachineInstall "1"
      ${else}
        StrCpy $isForceCurrentInstall "1"
      ${endif}
    ${endif}
  !macroend

  !macro customInstall
    # Relaunch immediately after visible auto-update progress instead of stopping on Finish.
    ${if} ${isUpdated}
    ${andIf} ${isForceRun}
    ${andIfNot} ${Silent}
      HideWindow
      ${StdUtils.ExecShellAsUser} $0 "$launchLink" "open" "--updated"
      !insertmacro quitSuccess
    ${endif}
  !macroend
!endif
