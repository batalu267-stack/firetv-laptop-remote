# Fire TV Laptop Keyboard & Trackpad Remote

Control your Amazon Fire TV or Android TV in **real time** using your laptop's **keyboard and trackpad** over Wi-Fi — with **zero screen mirroring**, **zero external Python packages**, and **no per-key `adb shell input` lag**.

## Why It's Fast & Reliable
- **Direct Kernel Input Streaming:** Uses `adb` once to start lightweight `toybox nc -L` listeners on your TV feeding `/dev/input/eventX` (`kcmouse` & `amzkeyboard`), then streams raw Linux `input_event` structs (`16-byte` 32-bit or `24-byte` 64-bit, auto-detected via `uname -m`) over LAN TCP (`TCP_NODELAY`).
- **Survives `adbd offline`:** Once the TV listeners are active, reconnecting opens ports `19833`/`19835` directly without waiting on Android's `adbd` daemon.
- **Zero Pip Dependencies:** Pure Python 3 standard library + built-in `tkinter`.

## Requirements
1. **Python 3.9+** (with `tkinter`, included with standard Python on Windows/macOS; on Debian/Ubuntu install `python3-tk`).
2. **Android Platform Tools (`adb`)** installed and on your `PATH` (or configured in `.env`).
3. **ADB Debugging** enabled on your Fire TV / Android TV:
   - *Fire TV:* `Settings -> My Fire TV -> Developer Options -> ADB Debugging = ON`
   - Accept the *"Allow USB/Network debugging?"* prompt on your TV the first time your PC connects.

## Quick Start
1. Clone or download this repository.
2. *(Optional)* Copy `.env.example` to `.env` if you want to pin your TV's IP or a custom `adb` path:
   ```env
   FIRETV_IP=192.168.1.50
   ADB_PATH=adb
   ```
   *(If you skip `.env`, the app automatically scans your local `/24` Wi-Fi subnet for your TV, or you can type the IP directly into the **TV IP** field in the top bar.)*
3. Launch the remote:
   - **Windows:** Double-click `start_remote.bat` (or run `python firetv_remote.py`).
   - **macOS / Linux:** Run `./start_remote.sh` (or `python3 firetv_remote.py`).

## Controls & Shortcuts
Click anywhere inside the dark trackpad canvas to focus the remote:

| Input | Pointer Cursor Mode (`F1` / `Tab`) | D-Pad Swipe Mode (`F1` / `Tab`) |
|---|---|---|
| **Move Trackpad** | Moves on-screen mouse cursor | Swipe Up/Down/Left/Right = D-Pad |
| **Left-Click** | Left mouse click | Select (`KEY_SELECT` / OK) |
| **Right-Click** | Back | Back |
| **Two-Finger Scroll** | Mouse scroll wheel | D-Pad Up / Down |
| **Arrow Keys** | D-Pad Up/Down/Left/Right | D-Pad Up/Down/Left/Right |
| **Enter** | Select (`KEY_SELECT`, `Shift+Enter` for newline) | Select (`KEY_SELECT`) |
| **Typing / Backspace / Esc** | Types directly / Backspace / Back | Types directly / Backspace / Back |
| **`F2` / `F3` / `F4` / `F5`** | Home / Play-Pause / Menu / Reconnect | Home / Play-Pause / Menu / Reconnect |
| **`Ctrl+V` / Paste Button** | Types laptop clipboard text onto TV | Types laptop clipboard text onto TV |

## Security Note
When active, the TV listens on local TCP ports `19833` and `19835` (`0.0.0.0`) without authentication. Use this only on a trusted private home network (never on public Wi-Fi). If direct LAN ports are blocked on your network, the script automatically falls back to `adb forward` over `127.0.0.1`.

## License
MIT
