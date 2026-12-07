# BT Recorder (Linux)

Schneidet die Audiowiedergabe des Rechners mit (auch während sie über Bluetooth läuft), liest Titel, Interpret, Album und Cover des laufenden Players und speichert die Aufnahme mit diesen Tags unter **~/Musik/BtRecorder** (änderbar, siehe [Zielordner](#zielordner)).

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
Gespeichert: ~/Musik/BtRecorder/AC_DC - High Voltage - T.N.T.flac
  ✓ vollständig (3:34 von 3:35)
Verworfen: Queen - Bohemian Rhapsody, unvollständig, 1:12 von 5:55: Ende fehlt, zuletzt bei 1:12
```

Unvollständige Songs werden standardmäßig verworfen. Mit `--incomplete keep` bleiben sie erhalten, mit `--incomplete move` landen sie im Unterordner `Unvollständig`.

| Option | Bedeutung |
|---|---|
| `-f wav\|flac\|mp3` | Dateiformat (Standard: flac) |
| `--no-split` | nicht pro Song aufteilen, alles in eine Datei aufnehmen |
| `--only-playing` | nichts aufnehmen, solange der Player pausiert ist |
| `--incomplete keep\|move\|delete` | Songs, deren Länge nicht passt: behalten, nach `Unvollständig/` verschieben oder verwerfen (Standard) |
| `--tolerance N` | erlaubte Abweichung von der Songlänge in Sekunden (Standard: 2) |
| `--min-seconds N` | kürzere Dateien verwerfen (Standard: 3) |
| `-p spotify` | nur diesen Player verfolgen (`playerctl -l` listet alle) |
| `-o ORDNER` | Zielordner (hat Vorrang vor `BTRECORDER_OUTDIR`) |
| `-d QUELLE` | andere Quelle statt Monitor der Standardausgabe (`pactl list short sources`) |
| `-a NAME`, `--app NAME` | nur den Ton dieser App aufnehmen, mehrfach angebbar (siehe unten) |
| `--list-apps` | Apps anzeigen, die gerade Ton ausgeben |
| `--monitor-stream INDEX` | nur einen einzelnen Wiedergabestrom aufnehmen, z. B. nur Spotify ohne Systemtöne (`pactl list short sink-inputs`) |

Dateiname: „Interpret - Album - Titel.flac“. Fehlt eine Angabe, entfällt sie. Gibt es die Datei schon, wird sie durch eine vollständige Aufnahme ersetzt. Bei einer unvollständigen Aufnahme oder unbekannter Songlänge bleibt sie erhalten, und die neue Datei bekommt eine Nummer („… 2.flac“). Ohne Song-Infos heißt die Datei „BT_Datum_Uhrzeit.flac“.

## Nur bestimmte Apps aufnehmen

```bash
python3 btrecorder.py --list-apps                      # welche Apps geben gerade Ton aus?
python3 btrecorder.py --app spotify --app audacity     # nur diese beiden aufnehmen
```

Aufgenommen wird dann nur der Ton der gewählten Apps; Systemtöne, Browser oder Messenger bleiben draußen. Gesucht wird ohne Rücksicht auf Groß-/Kleinschreibung in App-Name und Programmname, ein Teil des Namens genügt. Audacity heißt in PipeWire z. B. „ALSA plug-in [audacity]“ und wird über `--app audacity` trotzdem gefunden.

So funktioniert es: Beim Start wird ein virtuelles Ausgabegerät „BtRecorder“ angelegt. Die Wiedergabeströme der gewählten Apps werden per `pw-link` zusätzlich damit verbunden, auch solche, die erst später auftauchen. Die normale Ausgabe auf Lautsprecher oder Bluetooth-Kopfhörer bleibt unverändert, du hörst also alles wie gewohnt. Beim Beenden wird das Gerät wieder entfernt.

- Braucht PipeWire (`pactl info` zeigt „PulseAudio (on PipeWire …)“) mit `pw-dump` und `pw-link` (Paket `pipewire-bin` bzw. `pipewire`).
- Song-Infos werden mit `--app` automatisch nur von den gewählten Apps gelesen (sofern `-p` nicht gesetzt ist). Apps ohne MPRIS wie Audacity liefern keine Song-Infos; deren Ton landet in der Datei des gerade laufenden Songs bzw. ohne Song-Infos in „BT_Datum_Uhrzeit“.
- Lässt sich nicht mit `-d` oder `--monitor-stream` kombinieren.

## Zielordner

Der Zielordner wird in dieser Reihenfolge bestimmt:

1. Option `-o ORDNER`
2. Umgebungsvariable `BTRECORDER_OUTDIR`
3. `BtRecorder` im Musikordner (`xdg-user-dir MUSIC`, sonst `~/Musik` bzw. `~/Music`)

```bash
export BTRECORDER_OUTDIR=~/Aufnahmen/Musik   # z. B. in ~/.bashrc oder ~/.profile
python3 btrecorder.py
```

Alternativ liest das Programm eine Datei `.env` im aktuellen Ordner oder neben `btrecorder.py`:

```
BTRECORDER_OUTDIR="/media/stephan/Data/Music"
```

Eine in der Shell gesetzte Variable hat Vorrang vor der `.env`. Beim Start zeigt das Programm den verwendeten Zielordner an. Linux unterscheidet Groß- und Kleinschreibung: Externe Laufwerke liegen meist unter `/media/<benutzer>/…`, nicht unter `/Media/…`.

## Bluetooth
- **Rechner spielt auf Bluetooth-Kopfhörer/-Lautsprecher:** funktioniert ohne weiteres, aufgenommen wird der Monitor der aktiven Ausgabe.
- **Handy streamt per Bluetooth auf den Rechner (A2DP-Empfänger):** der Ton läuft über die normale Ausgabe und wird ebenso aufgenommen. Damit auch die Song-Infos des Handys ankommen, `mpris-proxy` (gehört zu BlueZ) starten; dann erscheint das Handy als MPRIS-Player für `playerctl`.

## Einschränkungen
- Der Titelwechsel wird über D-Bus gemeldet und kommt einige zehn bis hundert Millisekunden versetzt an; beim Aufteilen können Anfang oder Ende eines Songs daher minimal in der Nachbardatei landen.
- Die Längenprüfung braucht einen Player, der `mpris:length` meldet (Spotify, VLC, Rhythmbox u. a.; manche Browser-Player nicht). Ohne Songlänge wird nicht geprüft. Spulen innerhalb eines Songs verfälscht die Prüfung, die Datei wird dann als unvollständig gemeldet.
- Verfolgt `playerctl` mehrere Player gleichzeitig, wird der zuerst gefundene verwendet. Mit `-p` lässt sich das festlegen.
- Ohne `--app` oder `--monitor-stream` landen auch Benachrichtigungs- und Systemtöne in der Aufnahme.
