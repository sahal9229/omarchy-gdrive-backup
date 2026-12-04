.pragma library

function cleanText(value) {
  return String(value === undefined || value === null ? "" : value)
    .replace(/[\u0000-\u001f\u007f]/g, " ")
    .trim()
}

function formatBytes(bytes) {
  var value = Number(bytes)
  if (!isFinite(value) || value < 0) return "0 B"
  var units = ["B", "KB", "MB", "GB", "TB"]
  var idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  return (idx === 0 ? Math.round(value) : value.toFixed(1)) + " " + units[idx]
}

function formatTimestamp(isoString) {
  var raw = cleanText(isoString)
  if (raw === "") return "Never"
  var dt = new Date(raw)
  if (isNaN(dt.getTime())) return raw
  var now = new Date()
  var diffSec = Math.floor((now.getTime() - dt.getTime()) / 1000)
  if (diffSec >= 0 && diffSec < 60) return "Just now"
  if (diffSec >= 60 && diffSec < 3600) return Math.floor(diffSec / 60) + "m ago"
  if (diffSec >= 3600 && diffSec < 86400) return Math.floor(diffSec / 3600) + "h ago"
  return dt.toLocaleString(Qt.locale(), "ddd d MMM h:mm AP")
}

function formatBattery(bat) {
  if (!bat || bat.present !== true) return "AC / No battery"
  var pct = Math.round(Number(bat.percentage || 0))
  var mode = bat.ac_connected ? "On AC" : "Discharging"
  if (bat.state === "charging") mode = "Charging"
  else if (bat.state === "fully-charged") mode = "Full (AC)"
  return pct + "% · " + mode
}

function formatDriveQuota(quota) {
  if (!quota || !quota.total) return ""
  var used = formatBytes(quota.used || 0)
  var total = formatBytes(quota.total)
  return used + " / " + total
}

function parseJsonSafe(raw, fallback) {
  try {
    var parsed = JSON.parse(String(raw || ""))
    return parsed && typeof parsed === "object" ? parsed : fallback
  } catch (e) {
    return fallback
  }
}
