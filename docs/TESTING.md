# Testing Instructions

## Automated Test Suite (All 15 Scenarios)

Run the full isolated test suite using Python's built-in `unittest` runner:

```bash
cd /home/xahal/.gemini/antigravity/scratch/gdrive-backup
python3 -m unittest discover -s tests -v
```

The suite verifies:
1. First-time upload of a folder (including spaces and special characters in filenames, and excluding temporary files).
2. Second upload without changes (zero files re-transferred).
3. Upload after modifying an existing file.
4. Upload after adding a new file.
5. Local file deletion preserves the destination copy (never runs `sync` or `delete`).
6. Battery at 25%, AC disconnected -> scheduled backup skipped, `pending-backup` persisted.
7. Battery at 30%, AC disconnected -> scheduled backup allowed and pending backup triggered by monitor.
8. Battery below 30%, AC connected -> scheduled backup allowed.
9. Network unavailable -> fails gracefully with retries and preserves pending state.
10. Google Drive authentication failure -> fails immediately without infinite retries.
11. Laptop suspended at scheduled time -> timer renders `Persistent=true` and `BatteryMonitor` handles wake event.
12. Laptop restarted after missing a scheduled backup -> `pending-backup` state persists across fresh `StateStore` reload and triggers monitor recovery.
13. Manual upload while a scheduled upload is running -> blocked cleanly by `flock`.
14. Repeated button clicks -> `trigger_manual_upload` rejects duplicate concurrent launch.
15. Interrupted upload and subsequent retry -> lock releases cleanly on `SIGTERM` / child kill and retry completes missing files.

## Omarchy Plugin Validation

```bash
omarchy plugin validate .
qmllint -I "$OMARCHY_PATH/shell" *.qml
```

## Live Smoke Test (Read-Only / Dry-Run)

```bash
gdrive-backup test
gdrive-backup status
gdrive-backup run --trigger manual --dry-run
```
