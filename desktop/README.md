# EVA desktop listener

Say "Hello EVA" anywhere near the computer, even when the browser is in the background.

- **Audio stays on this computer.** It's recognised offline by [Vosk](https://alphacephei.com/vosk/). Only the fact that the wake phrase was heard is sent to your site.
- **A EVA tab already on screen** opens the chat and starts listening.
- **If no EVA tab is on screen,** the browser opens EVA, ready to listen.
- **After waking by voice,** EVA reads its replies aloud and listens again after each one (hands-free).

## Install

You need Python 3.10 or later.

```
pip install vosk sounddevice
```

On Linux, `sounddevice` also needs PortAudio: `sudo apt install libportaudio2`.

## Connect it to your site

1. In EVA's site, open **My Settings**, go to **API Access** and click **Generate Keys**.
2. Run the setup and paste the address, key and secret:

   ```
   python eva_listener.py --setup
   ```

The key acts as you, so it's saved readable only by your user, in `~/.config/eva/config.json` (on Windows, `%APPDATA%\eva\config.json`). To revoke it, generate new keys in My Settings.

## Run it

```
python eva_listener.py
```

The first run downloads the small English speech model (about 40 MB). To check the connection without speaking, run `python eva_listener.py --test`.

The browser must be allowed to use the microphone for your EVA site. Use your HTTPS address, because browsers only allow the microphone over HTTPS.

## Start it with the computer

- **Windows:** press Win+R, type `shell:startup`, and put a shortcut there to `pythonw eva_listener.py`.
- **Linux (GNOME, KDE and others):** create `~/.config/autostart/eva.desktop` containing:

  ```
  [Desktop Entry]
  Type=Application
  Name=EVA listener
  Exec=python3 /path/to/eva_listener.py
  ```

## Notes

- After waking, it ignores the wake phrase for 15 seconds, so EVA saying its own name doesn't wake it again.
- The wake phrase is recognised with the English model. "Hello EVA" works in Arabic speech too, as a name. If it wakes too often or too rarely, the phrases it accepts are in `WAKE` at the top of the script.
