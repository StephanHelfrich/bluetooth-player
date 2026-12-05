# BT Recorder

Schneidet die Audiowiedergabe des Geräts mit (auch während sie über Bluetooth läuft) und speichert sie als WAV (44,1 kHz, Stereo, 16 bit) unter **Musik/BtRecorder**.

Eine Python-Version für Linux liegt in [`linux/`](linux/README.md).

## Song-Infos
Die App zeigt Cover, Titel, Interpret, Album und Quelle des gerade laufenden Songs (Spotify und jeder andere Player). Dafür beim ersten Start auf „Song-Infos erlauben“ tippen und BT Recorder den *Benachrichtigungszugriff* geben – nur darüber gibt Android die Mediensitzungen anderer Apps frei.
Der Song, der beim Start der Aufnahme läuft, bestimmt den Dateinamen („Interpret - Titel (Datum).wav“) und wird als Titel/Interpret/Album in die WAV-Datei geschrieben.

## Bauen
1. Ordner in Android Studio öffnen (File → Open), Gradle-Sync abwarten.
2. Handy per USB anschließen (USB-Debugging an) → Run.

Voraussetzung: Android 10 oder neuer.

## Bedienung
"Aufnahme starten" → Berechtigungen erlauben → System-Dialog zur Bildschirm-/Audiofreigabe bestätigen (bei Android 14+ "Gesamten Bildschirm" wählen). Musik abspielen. Stoppen über den Button oder die Benachrichtigung.

## Einschränkungen (vom System vorgegeben)
- Nur Medien-, Spiel- und unbekannte Audiotypen; Anrufe und Systemtöne nicht.
- Apps können das Mitschneiden verbieten (z. B. viele Streaming-Apps mit DRM) – dann ist die Aufnahme still.
- Die Freigabe muss bei jeder Aufnahme neu bestätigt werden.
