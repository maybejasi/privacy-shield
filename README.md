# Privacy Shield（防窥屏）

A **zero-dependency, no-UI screen privacy cover** for Windows. Keep your machine running (e.g. working remotely) while covering the local physical display with a plain gray full-screen layer — passersby and shoulder-surfers see nothing.

- **Pure Python stdlib** (`ctypes` builds the fullscreen topmost gray window + global hotkey + low-level keyboard hook). **No tkinter / pywin32 / pygame / external DLLs.** Works on any Windows with Python 3.
- **No UI, by design**: just a solid gray screen. Nothing is shown, nothing is clickable.
- **Fake-lock strength**: while covered it swallows `Alt+Tab` / `Win` / `Alt+F4`, re-tops the window every second, and hides the system cursor — people can't Alt+Tab away to peek at your real content.
- **Unlock without a password**: your own permanent hotkey (`Ctrl+Alt+S`) instantly lifts the cover, unlimited.

## Features

- Fullscreen solid-gray topmost cover, no borders, no taskbar entry, no UI
- Swallows `Alt+Tab` / `Win` / `Alt+F4` and re-tops every second while locked
- Hidden mouse cursor while locked
- **Permanent unlock** — your hotkey `Ctrl+Alt+S`, no time limit (the hotkey itself is the key; keep it secret)
- **Temporary unlock** for borrowing — **hold Space for 2 s**; auto re-locks after **30 min**, so a borrower can't stay in forever or learn your permanent key. It is also **one-shot**: a successful borrow immediately closes the channel (writes a `temp_consumed.flag` state file), so nobody can keep re-borrowing. Only you can re-enable it by running `--reset-temp`
- **Lock on startup** option (`lock_on_startup`)
- **Idle auto-lock**: enters cover after N minutes without local physical input (remote/remote-desktop input does NOT reset the local timer — exactly what you want)
- **Resolution / display change** → cover automatically re-lays across the primary screen
- **Windows lock / shutdown safe**: uses `GetTickCount64` (no ~49.7-day wrap-around), `Ctrl+C` always exits. At runtime the daemon writes only a troubleshooting log (`runtime.log`) and its own `privacy_shield.pid`; the one-shot borrow state is the `temp_consumed.flag` marker (clear via `--reset-temp`). Nothing sensitive is written, so unclean shutdowns are harmless.
- **Self-healing watchdog**: an optional `privacy_shield_watcher.py` keeps the daemon alive — every 30 s it checks the daemon's pid, and if it has died (crash / manual stop / system kill) it respawns it automatically. In the included implementation, the `Run`-on-login auto-start only fires once at login, so without a watchdog a background daemon silently disappears and never comes back. (Details below.)

## Requirements

- Windows 10/11, x64
- Python 3.x (uses only the standard library; tested on a Python without Tkinter)
- No administration rights needed

## Quick Start

```bash
python privacy_shield.py            # daemon: idles into cover, stays resident
python privacy_shield.py --lock     # cover immediately
python privacy_shield.py --off      # physically turn the monitor off (one-shot)
python privacy_shield.py --config   # print current config (incl. temp-unlock state)
python privacy_shield.py --reset-temp   # re-enable the one-shot temporary unlock (only you)

# keep the daemon alive (recommended for a resident setup):
python privacy_shield_watcher.py          # watchdog: respawns the daemon if it dies
```

### Locking / unlocking

1. The gray cover is up (there is **no UI** — just a plain gray layer).
2. **You**: press **`Ctrl+Alt+S`** → permanent unlock, back to your desktop.
3. **Borrower** (while covered): **hold Space for 2 s** → temporary unlock; **re-locks automatically after 30 min**. They never get your permanent hotkey.
4. **One-shot = closes after a successful use**: once that temporary unlock succeeds, the hold-Space channel is permanently closed (writes `temp_consumed.flag`). Even if the screen gets covered again, nobody can re-open it by holding Space.
5. **Only you can re-enable it**: run `python privacy_shield.py --reset-temp` (locally, or remotely via your Trae session) to clear the flag and restore the single-use channel.
6. `Ctrl+C` in the launching terminal exits the process (the cover goes away).

The hold-to-trigger uses **key-edge timing** so keyboard auto-repeat does not reset the countdown; a quick tap or a hold under 2 s does not unlock. Try the 2-second feel yourself before handing it to someone. The one-shot design stops a borrower from re-borrowing forever — every time you grant borrow access, you have to `--reset-temp` it yourself.

## Configuration

Copy `config.example.json` to `config.json` next to the script (optional — defaults shown under it are used if absent):

| Field | Default | Meaning |
|---|---|---|
| `idle_minutes` | `3` | Minutes of local inactivity before auto-covering |
| `auto_monitor_off` | `false` | Also physically turn the monitor off when covering |
| `grey_color` | `#3d3d3d` | Cover color |
| `unlock_hotkey` | `Ctrl+Alt+S` | Documented; registration is fixed to `Ctrl+Alt+S` |
| `lock_on_startup` | `true` | Lock once immediately when the daemon starts |
| `temp_hold_seconds` | `2` | Hold Space this long to temporarily unlock (one-shot) |
| `temp_relock_minutes` | `30` | Minutes before a temporary unlock re-locks |
| state file `temp_consumed.flag` | — | Whether the one-shot temporary unlock has been spent; clear it via `--reset-temp` to re-enable |

## Keeping the daemon alive (watchdog)

`privacy_shield.py` in daemon mode stays resident — but if it ever exits (crash, manual `Ctrl+C`, process killed), nothing brings it back on its own. `privacy_shield_watcher.py` is a small companion that fixes exactly that:

- **Polls every 30 s** and reads the daemon's `privacy_shield.pid`.
- **If the daemon is gone**, it respawns `privacy_shield.py` automatically.
- **Single-instance**: the daemon claims ownership via its pid file, so a watchdog respawn and a manual start never double up two covers.
- **Traceable**: both write timestamped logs in the script directory — the daemon's `runtime.log` (start / cover / unlock / exit events) and the watchdog's own `watcher.log` (probe + respawn actions) — so if it does die, you can read the last event to see why.

Run the watchdog with `pythonw` (windowless) and, if you auto-start on login, make the watchdog your login entry (it boots the daemon on first run):

```bash
pythonw privacy_shield_watcher.py
```

## Auto-start on login

The script has no tray/UI by design, so it exits with `Ctrl+C`. To start it automatically at login:

1. `Win+R` → `shell:startup` → open that folder.
2. Create a shortcut to `pythonw.exe "…\privacy_shield.py"` (use `pythonw` so no console window appears; `python` only for CLI/debug).

## Known limitations (honest list)

- **The hotkey is the only guard**: no password. Anyone who learns `Ctrl+Alt+S` can unlock. Choose a combination you don't type casually.
- **Not security isolation**: the cover is a high-z-order window; a determined user can kill the process from Task Manager. Fine for everyday privacy, not for hostile security.
- **`Ctrl+Alt+Del` cannot be blocked**: that's the system secure desktop (kernel-level); pressing it opens lock / Task Manager, where the process can be killed → cover disappears. Ordinary people won't go there.
- **Local-input detection only**: idle detection is based on Windows `GetLastInputInfo`, which counts only local keyboard/mouse. Remote / remote-desktop input does not reset it — so while you work remotely, the local machine still covers, which is the intended behavior.
- **After `auto_monitor_off`**: the monitor is physically off; press any key/move the mouse **on the local machine** to light it, then use `Ctrl+Alt+S` (a global hotkey fires from anywhere).
- **Multi-monitor**: the cover fills the primary display only; secondary screens are not covered. On multi-screen desks prefer `auto_monitor_off: true`.

## License

MIT — see [LICENSE](LICENSE).