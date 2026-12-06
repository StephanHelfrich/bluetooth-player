# BT Recorder (Linux)

Schneidet die Audiowiedergabe des Rechners mit (auch während sie über Bluetooth läuft), liest Titel, Interpret, Album und Cover des laufenden Players und speichert die Aufnahme mit diesen Tags unter **~/Musik/BtRecorder**.

## Funktionsweise
- **Ton:** Monitor-Quelle von PulseAudio/PipeWire, aufgenommen mit `parec`.
- **Song-Infos:** MPRIS über D-Bus, gelesen mit `playerctl` (Spotify, VLC, Rhythmbox, Browser, …).
- **Speichern:** WAV mit `LIST/INFO`-Chunk oder FLAC/MP3 mit Tags und eingebettetem Cover (`ffmpeg`).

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
python3 btrecorder.py --cli      # ohne Oberfläche, Strg+C beendet
```

Wechselt der Titel, wird die laufende Aufnahme gespeichert und sofort eine neue für den nächsten Song begonnen. So entsteht pro Song eine Datei.

Nach dem Speichern wird die aufgenommene Dauer mit der Songlänge verglichen, die der Player über MPRIS meldet. Pausen werden dabei herausgerechnet. Im Log steht dann zum Beispiel:

```
Gespeichert: ~/Musik/BtRecorder/AC_DC - T.N.T (20261205_214513).flac
  ✓ vollständig (3:34 von 3:35)
Gespeichert: ~/Musik/BtRecorder/Queen - Bohemian Rhapsody (20261205_214749).flac
  ⚠ unvollständig, 1:12 von 5:55: Ende fehlt, zuletzt bei 1:12
```

Mit `--incomplete move` landen unvollständige Songs im Unterordner `Unvollständig`, mit `--incomplete delete` werden sie verworfen.

| Option | Bedeutung |
|---|---|
| `-f wav\|flac\|mp3` | Dateiformat (Standard: flac) |
| `--no-split` | nicht pro Song aufteilen, alles in eine Datei aufnehmen |
| `--only-playing` | nichts aufnehmen, solange der Player pausiert ist |
| `--incomplete keep\|move\|delete` | Songs, deren Länge nicht passt: behalten (Standard), nach `Unvollständig/` verschieben oder verwerfen |
| `--tolerance N` | erlaubte Abweichung von der Songlänge in Sekunden (Standard: 2) |
| `--min-seconds N` | kürzere Dateien verwerfen (Standard: 3) |
| `-p spotify` | nur diesen Player verfolgen (`playerctl -l` listet alle) |
| `-o ORDNER` | Zielordner |
| `-d QUELLE` | andere Quelle statt Monitor der Standardausgabe (`pactl list short sources`) |
| `--monitor-stream INDEX` | nur einen einzelnen Wiedergabestrom aufnehmen, z. B. nur Spotify ohne Systemtöne (`pactl list short sink-inputs`) |

Dateiname: „Interpret - Titel (Datum).flac“.

## Bluetooth
- **Rechner spielt auf Bluetooth-Kopfhörer/-Lautsprecher:** funktioniert ohne weiteres, aufgenommen wird der Monitor der aktiven Ausgabe.
- **Handy streamt per Bluetooth auf den Rechner (A2DP-Empfänger):** der Ton läuft über die normale Ausgabe und wird ebenso aufgenommen. Damit auch die Song-Infos des Handys ankommen, `mpris-proxy` (gehört zu BlueZ) starten; dann erscheint das Handy als MPRIS-Player für `playerctl`.

## Einschränkungen
- Der Titelwechsel wird über D-Bus gemeldet und kommt einige zehn bis hundert Millisekunden versetzt an; beim Aufteilen können Anfang oder Ende eines Songs daher minimal in der Nachbardatei landen.
- Die Längenprüfung braucht einen Player, der `mpris:length` meldet (Spotify, VLC, Rhythmbox u. a.; manche Browser-Player nicht). Ohne Songlänge wird nicht geprüft. Spulen innerhalb eines Songs verfälscht die Prüfung, die Datei wird dann als unvollständig gemeldet.
- Verfolgt `playerctl` mehrere Player gleichzeitig, wird der zuerst gefundene verwendet. Mit `-p` lässt sich das festlegen.
- Ohne `--monitor-stream` landen auch Benachrichtigungs- und Systemtöne in der Aufnahme.
