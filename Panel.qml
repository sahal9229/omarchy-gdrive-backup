import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "sahal9229.gdrive-backup"
  ipcTarget: "sahal9229.gdrive-backup"
  manageIpc: false

  readonly property string homeDir: Quickshell.env("HOME")
  readonly property string stateFilePath: (Quickshell.env("XDG_STATE_HOME") || (homeDir + "/.local/state")) + "/gdrive-backup/state.json"
  readonly property string pluginMainPy: {
    var raw = String(Qt.resolvedUrl("main.py"))
    return raw.indexOf("file://") === 0 ? decodeURIComponent(raw.substring(7)) : raw
  }
  readonly property string installedCliBin: homeDir + "/.local/bin/gdrive-backup"
  property bool hasLocalMainPy: false

  property var snapshot: ({})
  property var liveState: ({})
  property bool refreshing: false
  property bool testingDrive: false
  property bool savingSettings: false
  property bool settingsMode: false
  property string actionBanner: ""
  property bool actionBannerError: false

  // Settings form state
  property string editLocalFolder: ""
  property string editDestination: ""
  property string editThreshold: "30"
  property bool editScheduleEnabled: false
  property string editScheduleDays: "Mon..Fri"
  property string editScheduleTime: "07:00:00"
  property string editScheduleTimezone: "Asia/Kolkata"
  property bool editChecksum: true
  property bool editNotifications: true

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color accent: Commons.Color.accent
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property var stateObj: {
    var s = snapshot && snapshot.state ? snapshot.state : {}
    if (liveState && liveState.status) return liveState
    return s
  }
  readonly property var batteryObj: snapshot && snapshot.battery ? snapshot.battery : ({})
  readonly property var scheduleObj: snapshot && snapshot.schedule ? snapshot.schedule : ({})
  readonly property var configObj: snapshot && snapshot.config ? snapshot.config : ({})

  readonly property string backupStatus: Model.cleanText(stateObj.status || "Idle") || "Idle"
  readonly property string statusMessage: Model.cleanText(stateObj.status_message || "Ready")
  readonly property bool isUploading: backupStatus === "Uploading" || backupStatus === "Checking" || !!(stateObj.progress && stateObj.progress.active)
  readonly property bool isFailed: backupStatus === "Failed"
  readonly property bool isSkippedLowBattery: backupStatus === "Skipped: Low battery"
  readonly property bool hasPending: stateObj.pending_scheduled_backup === true
  readonly property int uploadPercent: stateObj.progress ? Number(stateObj.progress.percent || 0) : 0

  readonly property real quotaUsed: stateObj.drive_quota && stateObj.drive_quota.used ? Number(stateObj.drive_quota.used) : 0
  readonly property real quotaTotal: stateObj.drive_quota && stateObj.drive_quota.total ? Number(stateObj.drive_quota.total) : 0
  readonly property real quotaFraction: quotaTotal > 0 ? Math.min(1, Math.max(0.02, quotaUsed / quotaTotal)) : 0

  readonly property string heroMetaText: {
    if (settingsMode) return "SETTINGS"
    if (isUploading) return backupStatus.toUpperCase() + (uploadPercent > 0 ? " · " + uploadPercent + "%" : "")
    var ts = Model.formatTimestamp(stateObj.last_backup_time)
    if (ts !== "Never") return backupStatus.toUpperCase() + " · " + ts.toUpperCase()
    return backupStatus.toUpperCase()
  }

  readonly property color barIconColor: {
    if (isFailed) return urgent
    if (isUploading) return accent
    if (isSkippedLowBattery) return Qt.darker(barForeground, 1.55)
    return barForeground
  }

  readonly property string barTooltip: {
    var tip = "Google Drive Backup: " + backupStatus
    if (isUploading && uploadPercent > 0) tip += " (" + uploadPercent + "%)"
    if (hasPending) tip += "\nPending retry: waiting for battery threshold"
    return tip
  }

  function cliCommand(args) {
    if (hasLocalMainPy) return ["python3", root.pluginMainPy].concat(args)
    return [root.installedCliBin].concat(args)
  }

  function refreshSnapshot() {
    if (snapshotProc.running) return
    refreshing = true
    snapshotProc.command = cliCommand(["panel", "snapshot"])
    snapshotProc.running = true
  }

  function applySnapshot(raw) {
    refreshing = false
    var parsed = Model.parseJsonSafe(raw, null)
    if (!parsed || !parsed.ok) return
    snapshot = parsed
    if (parsed.state) liveState = parsed.state
    if (!settingsMode) syncFormFromConfig(parsed.config || {})
  }

  function syncFormFromConfig(cfg) {
    editLocalFolder = Model.cleanText(cfg.local_folder || "~/Documents/ML-Projects")
    editDestination = Model.cleanText(cfg.destination || "gdrive:Omarchy-Backups/ML-Projects")
    editThreshold = String(cfg.battery_threshold !== undefined ? cfg.battery_threshold : 30)
    editScheduleEnabled = cfg.schedule_enabled === true
    editScheduleDays = Model.cleanText(cfg.schedule_days || "Mon..Fri")
    editScheduleTime = Model.cleanText(cfg.schedule_time || "07:00:00")
    editScheduleTimezone = Model.cleanText(cfg.schedule_timezone || "Asia/Kolkata")
    editChecksum = cfg.checksum !== false
    editNotifications = cfg.notifications_enabled !== false
  }

  function requestUploadConfirmation() {
    if (isUploading) {
      actionBanner = "A backup is already running."
      actionBannerError = false
      return
    }
    var folder = Model.cleanText(configObj.local_folder || "~/Documents/ML-Projects")
    var dest = Model.cleanText(configObj.destination || "gdrive:Omarchy-Backups/ML-Projects")
    var confirmMsg = "Upload " + folder + " to " + dest + " now?"
    if (batteryObj && batteryObj.low_battery_warning === true) {
      var pct = Math.round(Number(batteryObj.percentage || 0))
      var thr = Number(batteryObj.threshold || 30)
      confirmMsg = "Low Battery Warning: Battery is at " + pct + "% (below " + thr + "% threshold) and AC power is disconnected.\n\n" + confirmMsg
    }
    var dlg = panel.loadedContent ? panel.loadedContent.confirmDialog : null
    if (dlg) {
      dlg.message = confirmMsg
      dlg.selectedIndex = 1
      dlg.opened = true
    }
  }

  function startManualUpload() {
    if (uploadProc.running || isUploading) return
    actionBanner = "Starting backup..."
    actionBannerError = false
    uploadProc.command = cliCommand(["panel", "upload"])
    uploadProc.running = true
  }

  function testConnection() {
    if (testProc.running) return
    testingDrive = true
    actionBanner = "Testing Google Drive connection..."
    actionBannerError = false
    testProc.command = cliCommand(["panel", "test-drive"])
    testProc.running = true
  }

  function openLogs() {
    if (actionProc.running) return
    actionProc.command = cliCommand(["panel", "open-logs"])
    actionProc.running = true
  }

  function reconnectDrive() {
    if (actionProc.running) return
    actionProc.command = cliCommand(["panel", "reconnect"])
    actionProc.running = true
    actionBanner = "Opened OAuth reconnect terminal."
    actionBannerError = false
  }

  function toggleSettingsView() {
    if (!settingsMode) syncFormFromConfig(configObj)
    actionBanner = ""
    actionBannerError = false
    settingsMode = !settingsMode
  }

  function saveSettings() {
    if (saveProc.running) return
    savingSettings = true
    actionBanner = ""
    actionBannerError = false
    var payload = JSON.stringify({
      local_folder: editLocalFolder.trim(),
      destination: editDestination.trim(),
      battery_threshold: parseInt(editThreshold, 10) || 30,
      schedule_enabled: editScheduleEnabled,
      schedule_days: editScheduleDays.trim(),
      schedule_time: editScheduleTime.trim(),
      schedule_timezone: editScheduleTimezone.trim(),
      checksum: editChecksum,
      notifications_enabled: editNotifications
    })
    saveProc.command = cliCommand(["panel", "set-settings", "--payload", payload])
    saveProc.running = true
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Component.onCompleted: refreshSnapshot()
  onOpenedChanged: {
    if (opened) {
      actionBanner = ""
      actionBannerError = false
      refreshSnapshot()
      Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
    } else {
      settingsMode = false
      var dlg = panel.loadedContent ? panel.loadedContent.confirmDialog : null
      if (dlg) dlg.opened = false
    }
  }

  // Probe whether main.py sits inside this plugin directory (e.g. omarchy plugin add)
  FileView {
    id: localMainProbe
    path: root.pluginMainPy
    watchChanges: false
    printErrors: false
    blockLoading: true
    onLoaded: root.hasLocalMainPy = text().length > 0
  }

  // Event-driven watch on state.json (zero polling while idle & closed)
  FileView {
    id: stateFileView
    path: root.stateFilePath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      var parsed = Model.parseJsonSafe(text(), null)
      if (parsed && parsed.status) {
        root.liveState = parsed
      }
    }
  }

  // Live refresh only while panel is open or an upload is actively transferring
  Timer {
    id: liveTimer
    interval: 2000
    running: root.opened || root.isUploading
    repeat: true
    onTriggered: root.refreshSnapshot()
  }

  Process {
    id: snapshotProc
    stdout: StdioCollector { waitForEnd: true; onStreamFinished: root.applySnapshot(text) }
    onExited: root.refreshing = false
  }

  Process {
    id: uploadProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var res = Model.parseJsonSafe(text, {})
        root.actionBanner = Model.cleanText(res.message || "")
        root.actionBannerError = res.ok === false
        root.refreshSnapshot()
      }
    }
  }

  Process {
    id: testProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.testingDrive = false
        var res = Model.parseJsonSafe(text, {})
        root.actionBanner = Model.cleanText(res.message || (res.ok ? "Google Drive connected" : "Connection check failed"))
        root.actionBannerError = res.ok !== true
        root.refreshSnapshot()
      }
    }
    onExited: root.testingDrive = false
  }

  Process {
    id: saveProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.savingSettings = false
        var res = Model.parseJsonSafe(text, {})
        if (res.ok) {
          if (res.snapshot) root.applySnapshot(JSON.stringify(res.snapshot))
          root.settingsMode = false
          root.actionBanner = "Settings saved."
          root.actionBannerError = false
        } else {
          root.actionBanner = Model.cleanText(res.error || "Failed to save settings.")
          root.actionBannerError = true
        }
      }
    }
    onExited: root.savingSettings = false
  }

  Process {
    id: actionProc
  }

  ShellIpc {
    target: root.ipcTarget
    function open() { root.open() }
    function close() { root.close() }
    function show() { root.open() }
    function hide() { root.close() }
    function toggle() { root.toggle() }
    function refresh() { root.refreshSnapshot(); return "ok" }
    function upload() {
      root.open()
      Qt.callLater(function() { root.requestUploadConfirmation() })
      return "ok"
    }
    function status() { return root.backupStatus }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelText: root.isUploading && !vertical ? root.uploadPercent + "%" : ""
    slotSize: Style.bar.iconSlot * (root.isUploading && !vertical ? 2.1 : 1)
    tooltipText: root.barTooltip
    iconComponent: Component {
      Item {
        GDriveIcon {
          x: (parent.width - width) / 2
          y: (parent.height - height) / 2
          iconSize: button.iconSize / aspectRatio
          color: root.barIconColor
        }
      }
    }
    onPressed: function(b) {
      if (b === Qt.RightButton) {
        if (!root.opened) root.open()
        Qt.callLater(function() { root.requestUploadConfirmation() })
      } else {
        root.toggle()
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(390))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight, Style.space(580))

    content: PanelKeyCatcher {
      id: keyCatcher
      property alias confirmDialog: confirmDialog
      anchors.fill: parent
      implicitHeight: mainColumn.implicitHeight
      onCloseRequested: {
        if (confirmDialog.opened) confirmDialog.opened = false
        else if (root.settingsMode) root.settingsMode = false
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (confirmDialog.opened || root.settingsMode) return
        var k = t.toLowerCase()
        if (k === "r") root.refreshSnapshot()
        else if (k === "u") root.requestUploadConfirmation()
        else if (k === "t") root.testConnection()
        else if (k === "l") root.openLogs()
        else if (k === "s") root.toggleSettingsView()
      }

      Keys.onPressed: function(event) {
        if (confirmDialog.handleKey(event)) event.accepted = true
      }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: mainColumn.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: mainColumn
          width: panelFlick.width
          spacing: Style.space(12)

          // ---------- Header ----------
          PanelHero {
            width: parent.width
            title: "Google Drive Backup"
            meta: root.heroMetaText
            detail: root.hasPending ? "Pending" : ""
            foreground: root.foreground
            fontFamily: root.fontFamily
            iconComponent: Component {
              GDriveIcon {
                iconSize: Style.font.display
                color: root.isFailed ? root.urgent : root.foreground
              }
            }
            trailingControl: Component {
              Row {
                spacing: Style.space(4)

                PanelActionButton {
                  iconText: "󰑐"
                  tooltipText: "Refresh (R)"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  enabled: !root.refreshing
                  onClicked: root.refreshSnapshot()
                }

                PanelActionButton {
                  iconText: root.settingsMode ? "󰅖" : "󰒓"
                  tooltipText: root.settingsMode ? "Back to overview (Esc)" : "Settings (S)"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  bordered: root.settingsMode
                  onClicked: root.toggleSettingsView()
                }
              }
            }
          }

          // ---------- Action / Error Feedback ----------
          BorderSurface {
            visible: root.actionBanner !== "" || (root.isFailed && Model.cleanText(root.stateObj.last_error) !== "")
            width: parent.width
            implicitHeight: bannerText.implicitHeight + Style.space(14)
            radius: Style.cornerRadius
            color: (root.actionBannerError || (root.actionBanner === "" && root.isFailed))
              ? Util.alpha(root.urgent, 0.14)
              : Style.normalFillFor(root.foreground, root.accent)
            borderSpec: Border.controlSpec(
              "normal",
              (root.actionBannerError || (root.actionBanner === "" && root.isFailed)) ? root.urgent : root.foreground,
              root.accent
            )

            Text {
              id: bannerText
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.margins: Style.space(10)
              textFormat: Text.PlainText
              text: root.actionBanner !== "" ? root.actionBanner : Model.cleanText(root.stateObj.last_error)
              color: (root.actionBannerError || (root.actionBanner === "" && root.isFailed)) ? root.urgent : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
            }
          }

          // ---------------- OVERVIEW MODE ----------------
          Column {
            visible: !root.settingsMode
            width: parent.width
            spacing: Style.space(12)

            // ---------- Primary & Secondary Actions ----------
            Column {
              width: parent.width
              spacing: Style.space(8)

              Button {
                width: parent.width
                text: root.isUploading
                  ? ("Uploading… " + root.uploadPercent + "%")
                  : "Upload Now"
                iconText: root.isUploading ? "󰑐" : "󰕒"
                iconSpinning: root.isUploading
                fontSize: Style.font.subtitle
                verticalPadding: Style.spacing.controlPaddingY + Style.space(3)
                bordered: true
                selected: !root.isUploading
                enabled: !root.isUploading
                foreground: root.foreground
                accent: root.accent
                tooltipText: "Start incremental backup now (U)"
                onClicked: root.requestUploadConfirmation()
              }

              Row {
                width: parent.width
                spacing: Style.space(8)

                readonly property real halfWidth: (width - spacing) / 2

                Button {
                  width: parent.halfWidth
                  text: root.testingDrive ? "Testing…" : (root.stateObj.drive_connected === false ? "Reconnect" : "Test Drive")
                  iconText: root.stateObj.drive_connected === false ? "󰌆" : "󰖟"
                  fontSize: Style.font.bodySmall
                  verticalPadding: Style.spacing.controlPaddingY + Style.space(1)
                  bordered: true
                  enabled: !root.testingDrive
                  foreground: root.stateObj.drive_connected === false ? root.urgent : root.foreground
                  accent: root.stateObj.drive_connected === false ? root.urgent : root.accent
                  tooltipText: root.stateObj.drive_connected === false ? "Re-authenticate Google Drive OAuth" : "Verify network & Google Drive (T)"
                  onClicked: root.stateObj.drive_connected === false ? root.reconnectDrive() : root.testConnection()
                }

                Button {
                  width: parent.halfWidth
                  text: "View Logs"
                  iconText: "󰌱"
                  fontSize: Style.font.bodySmall
                  verticalPadding: Style.spacing.controlPaddingY + Style.space(1)
                  bordered: true
                  foreground: root.foreground
                  accent: root.accent
                  tooltipText: "Open rotating backup log in terminal (L)"
                  onClicked: root.openLogs()
                }
              }
            }

            // ---------- Live Transfer Progress OR Drive Quota Bar ----------
            Column {
              visible: root.isUploading || root.quotaTotal > 0
              width: parent.width
              spacing: Style.space(5)

              Item {
                width: parent.width
                implicitHeight: Style.space(6)

                Rectangle {
                  anchors.fill: parent
                  radius: height / 2
                  color: Util.alpha(root.foreground, 0.12)
                }

                Rectangle {
                  height: parent.height
                  radius: height / 2
                  color: root.foreground
                  width: root.isUploading
                    ? Math.max(height, parent.width * Math.min(1, Math.max(0.04, root.uploadPercent / 100)))
                    : Math.max(height, parent.width * root.quotaFraction)
                  Behavior on width { NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } }
                }
              }

              Row {
                width: parent.width

                Text {
                  textFormat: Text.PlainText
                  text: root.isUploading
                    ? (root.stateObj.progress && root.stateObj.progress.current_file
                      ? Model.cleanText(root.stateObj.progress.current_file)
                      : "Transferring files…")
                    : "Drive Storage"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  width: parent.width - rightProgressText.implicitWidth - Style.space(8)
                  elide: Text.ElideMiddle
                }

                Text {
                  id: rightProgressText
                  textFormat: Text.PlainText
                  text: {
                    if (root.isUploading) {
                      var p = root.stateObj.progress || {}
                      var parts = []
                      if (p.bytes_done && p.bytes_total) parts.push(Model.cleanText(p.bytes_done) + "/" + Model.cleanText(p.bytes_total))
                      if (p.speed) parts.push(Model.cleanText(p.speed))
                      if (p.eta) parts.push(Model.cleanText(p.eta))
                      return parts.length > 0 ? parts.join(" · ") : (root.uploadPercent + "%")
                    }
                    return Model.formatDriveQuota(root.stateObj.drive_quota)
                  }
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }
              }
            }

            PanelSeparator { foreground: root.foreground }

            // ---------- Compact Key-Value Telemetry ----------
            Column {
              width: parent.width
              spacing: Style.space(7)

              InfoPair {
                label: "Status"
                value: root.statusMessage || root.backupStatus
              }
              InfoPair {
                label: "Last Backup"
                value: {
                  var ts = Model.formatTimestamp(root.stateObj.last_backup_time)
                  var sum = root.stateObj.last_summary
                  if (sum && sum.files_transferred !== undefined && root.stateObj.last_backup_time) {
                    return ts + " · " + sum.files_transferred + " files (" + Model.formatBytes(sum.bytes_transferred || 0) + ")"
                  }
                  return ts
                }
              }
              InfoPair {
                label: "Next Scheduled"
                value: root.scheduleObj.enabled
                  ? (Model.cleanText(root.scheduleObj.next_elapse || "Enabled") + " (" + Model.cleanText(root.configObj.schedule_days || "Mon..Fri") + ")")
                  : "Disabled"
              }
              InfoPair {
                label: "Battery"
                value: Model.formatBattery(root.batteryObj) + (root.batteryObj.low_battery_warning ? " (Below " + (root.batteryObj.threshold || 30) + "%)" : "")
              }
              InfoPair {
                label: "Google Drive"
                value: Model.cleanText(root.stateObj.drive_status_message || "Not checked")
              }
            }

            // ---------- Source & Destination Card ----------
            BorderSurface {
              width: parent.width
              implicitHeight: pathsCol.implicitHeight + Style.space(18)
              radius: Style.cornerRadius
              color: Style.normalFillFor(root.foreground, root.accent)
              borderSpec: Border.controlSpec("normal", root.foreground, root.accent)

              Column {
                id: pathsCol
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.margins: Style.space(10)
                spacing: Style.space(5)

                PathLineItem {
                  icon: "󰉋"
                  text: Model.cleanText(root.configObj.local_folder || "~/Documents/ML-Projects")
                }

                PathLineItem {
                  icon: "󰊭"
                  text: Model.cleanText(root.configObj.destination || "gdrive:Omarchy-Backups/ML-Projects")
                }
              }
            }
          }

          // ---------------- SETTINGS MODE ----------------
          Column {
            visible: root.settingsMode
            width: parent.width
            spacing: Style.space(12)

            PanelSeparator { foreground: root.foreground }

            Column {
              width: parent.width
              spacing: Style.space(8)

              PanelSectionHeader {
                text: "BACKUP PATHS"
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              SettingField {
                label: "Local backup folder"
                value: root.editLocalFolder
                placeholder: "~/Documents/ML-Projects"
                onValueEdited: function(v) { root.editLocalFolder = v }
              }

              SettingField {
                label: "Google Drive destination"
                value: root.editDestination
                placeholder: "gdrive:Omarchy-Backups/ML-Projects"
                onValueEdited: function(v) { root.editDestination = v }
              }
            }

            PanelSeparator { foreground: root.foreground }

            Column {
              width: parent.width
              spacing: Style.space(8)

              PanelSectionHeader {
                text: "BATTERY & SCHEDULE"
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              Row {
                width: parent.width
                spacing: Style.space(8)

                SettingField {
                  width: (parent.width - Style.space(8)) * 0.42
                  label: "Min battery (%)"
                  value: root.editThreshold
                  placeholder: "30"
                  onValueEdited: function(v) { root.editThreshold = v }
                }

                SettingField {
                  width: (parent.width - Style.space(8)) * 0.58
                  label: "Timezone"
                  value: root.editScheduleTimezone
                  placeholder: "Asia/Kolkata"
                  onValueEdited: function(v) { root.editScheduleTimezone = v }
                }
              }

              Row {
                width: parent.width
                spacing: Style.space(8)

                SettingField {
                  width: (parent.width - Style.space(8)) * 0.5
                  label: "Days"
                  value: root.editScheduleDays
                  placeholder: "Mon..Fri"
                  onValueEdited: function(v) { root.editScheduleDays = v }
                }

                SettingField {
                  width: (parent.width - Style.space(8)) * 0.5
                  label: "Time"
                  value: root.editScheduleTime
                  placeholder: "07:00:00"
                  onValueEdited: function(v) { root.editScheduleTime = v }
                }
              }

              SettingToggleRow {
                label: "Scheduled weekday backup"
                checked: root.editScheduleEnabled
                onToggled: root.editScheduleEnabled = !root.editScheduleEnabled
              }

              SettingToggleRow {
                label: "Checksum comparison"
                checked: root.editChecksum
                onToggled: root.editChecksum = !root.editChecksum
              }

              SettingToggleRow {
                label: "Desktop notifications"
                checked: root.editNotifications
                onToggled: root.editNotifications = !root.editNotifications
              }
            }

            Column {
              width: parent.width
              spacing: Style.space(8)

              Row {
                width: parent.width
                spacing: Style.space(8)
                readonly property real halfWidth: (width - spacing) / 2

                Button {
                  width: parent.halfWidth
                  text: root.savingSettings ? "Saving…" : "Save"
                  iconText: "󰄬"
                  bordered: true
                  selected: true
                  enabled: !root.savingSettings
                  foreground: root.foreground
                  accent: root.accent
                  onClicked: root.saveSettings()
                }

                Button {
                  width: parent.halfWidth
                  text: "Cancel"
                  bordered: true
                  foreground: root.foreground
                  accent: root.accent
                  onClicked: root.settingsMode = false
                }
              }

              Button {
                width: parent.width
                text: "Reconnect Google Drive (OAuth)"
                iconText: "󰌆"
                fontSize: Style.font.bodySmall
                bordered: true
                foreground: root.foreground
                accent: root.accent
                onClicked: root.reconnectDrive()
              }
            }
          }
        }
      }

      ConfirmDialog {
        id: confirmDialog
        anchors.fill: parent
        background: Commons.Color.popups.background
        foreground: root.foreground
        fontFamily: root.fontFamily
        confirmText: "Upload"
        cancelText: "Cancel"
        onCanceled: opened = false
        onConfirmed: {
          opened = false
          root.startManualUpload()
        }
      }
    }
  }

  component InfoPair: Row {
    property string label: ""
    property string value: ""
    width: parent ? parent.width : Style.space(300)
    spacing: Style.space(10)

    Text {
      id: pairLabel
      textFormat: Text.PlainText
      text: parent.label
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }

    Text {
      textFormat: Text.PlainText
      text: parent.value
      width: Math.max(0, parent.width - pairLabel.implicitWidth - parent.spacing)
      horizontalAlignment: Text.AlignRight
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      elide: Text.ElideRight
    }
  }

  component PathLineItem: Row {
    property string icon: ""
    property string text: ""
    width: parent ? parent.width : Style.space(300)
    spacing: Style.space(8)

    Text {
      id: pathIcon
      textFormat: Text.PlainText
      text: parent.icon
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      anchors.verticalCenter: parent.verticalCenter
    }

    Text {
      textFormat: Text.PlainText
      text: parent.text
      width: Math.max(0, parent.width - pathIcon.implicitWidth - parent.spacing)
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      elide: Text.ElideMiddle
      anchors.verticalCenter: parent.verticalCenter
    }
  }

  component SettingField: Column {
    property string label: ""
    property string value: ""
    property string placeholder: ""
    signal valueEdited(string nextValue)

    width: parent ? parent.width : Style.space(300)
    spacing: Style.space(3)

    Text {
      textFormat: Text.PlainText
      text: parent.label
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    TextField {
      width: parent.width
      text: parent.value
      placeholderText: parent.placeholder
      foreground: root.foreground
      accent: root.accent
      verticalPadding: Style.space(5)
      onTextEdited: parent.valueEdited(text)
    }
  }

  component SettingToggleRow: Item {
    property string label: ""
    property bool checked: false
    signal toggled()

    width: parent ? parent.width : Style.space(300)
    implicitHeight: Math.max(lbl.implicitHeight, sw.implicitHeight)

    Text {
      id: lbl
      anchors.left: parent.left
      anchors.right: sw.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: parent.label
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      elide: Text.ElideRight
    }

    ToggleSwitch {
      id: sw
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      checked: parent.checked
      foreground: root.foreground
      accent: root.accent
      onToggled: parent.toggled()
    }
  }
}
