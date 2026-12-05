# BT Recorder für Linux

Python-Version der Android-App. Schneidet die Audiowiedergabe des Rechners mit (auch während sie über Bluetooth läuft), liest Titel, Interpret, Album und Cover des laufenden Players und speichert die Aufnahme mit diesen Tags unter **~/Musik/BtRecorder**.

| Android-App | Linux-Version |
|---|---|
| `AudioPlaybackCapture` / `MediaProjection` | Monitor-Quelle von PulseAudio/PipeWire (`parec`) |
| `MediaSessionManager` + Benachrichtigungszugriff | MPRIS über D-Bus (`playerctl`) |
| WAV mit `LIST/INFO`-Chunk | WAV mit `LIST/INFO`-Chunk, oder FLAC/MP3 mit Tags und Cover (`ffmpeg`) |

## Installation

```bash
# Debian/Ubuntu
sudo apt install pulseaudio-utils playerctl ffmpeg python3-tk python3-pil python3-pil.imagetk
# Fedora
sudo dnf install pulseaudio-utils playerctl ffmpeg python3-tkinter python3-pillow-tk
# Arch
sudo pacman -S libpulse playerctl ffmpeg tk python-pillow
```

`parec` läuft auch auf Systemen mit PipeWire, solange `pipewire-pulse` aktiv ist (bei aktuellen Distributionen Standard). Ohne `playerctl` wird ohne Song-Infos aufgenommen, ohne `ffmpeg` geht nur `-f wav`, ohne Pillow zeigt die Oberfläche kein JPEG-Cover.

## Bedienung

```bash
python3 btrecorder.py            # Oberfläche
python3 btrecorder.py --cli -s   # ohne Oberfläche, eine Datei pro Song, Strg+C beendet
```

| Option | Bedeutung |
|---|---|
| `-f wav\|flac\|mp3` | Dateiformat (Standard: flac) |
| `-s`, `--split` | bei jedem Titelwechsel eine neue Datei beginnen |
| `--only-playing` | nichts aufnehmen, solange der Player pausiert ist |
| `--min-seconds N` | kürzere Dateien verwerfen (Standard: 3) |
| `-p spotify` | nur diesen Player verfolgen (`playerctl -l` listet alle) |
| `-o ORDNER` | Zielordner |
| `-d QUELLE` | andere Quelle statt Monitor der Standardausgabe (`pactl list short sources`) |
| `--monitor-stream INDEX` | nur einen einzelnen Wiedergabestrom aufnehmen, z. B. nur Spotify ohne Systemtöne (`pactl list short sink-inputs`) |

Dateiname wie bei der App: „Interpret - Titel (Datum).flac“.

## Bluetooth
- **Rechner spielt auf Bluetooth-Kopfhörer/-Lautsprecher:** funktioniert ohne weiteres, aufgenommen wird der Monitor der aktiven Ausgabe.
- **Handy streamt per Bluetooth auf den Rechner (A2DP-Empfänger):** der Ton läuft über die normale Ausgabe und wird ebenso aufgenommen. Damit auch die Song-Infos des Handys ankommen, `mpris-proxy` (gehört zu BlueZ) starten; dann erscheint das Handy als MPRIS-Player für `playerctl`.

## Einschränkungen
- Der Titelwechsel wird über D-Bus gemeldet und kommt einige zehn bis hundert Millisekunden versetzt an; beim Aufteilen können Anfang oder Ende eines Songs daher minimal in der Nachbardatei landen.
- Verfolgt `playerctl` mehrere Player gleichzeitig, wird der zuerst gefundene verwendet. Mit `-p` lässt sich das festlegen.
- Ohne `--monitor-stream` landen auch Benachrichtigungs- und Systemtöne in der Aufnahme.
