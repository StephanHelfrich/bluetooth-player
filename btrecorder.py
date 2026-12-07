#!/usr/bin/env python3
"""
BT Recorder für Linux.

Schneidet die Audiowiedergabe des Rechners über die Monitor-Quelle von
PulseAudio/PipeWire mit, liest Titel, Interpret, Album und Cover des
laufenden Players über MPRIS (playerctl) und speichert die Aufnahme als
WAV, FLAC oder MP3 mit passenden Tags. Optional wird bei jedem
Titelwechsel eine neue Datei begonnen.

Benötigt: parec (pulseaudio-utils, läuft auch mit pipewire-pulse),
playerctl (für Song-Infos), ffmpeg (nur für FLAC/MP3).
Optional: tkinter (Oberfläche), Pillow (Cover in der Oberfläche).
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import queue
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

RATE = 44_100
CHANNELS = 2
SAMPWIDTH = 2  # 16 bit
BYTES_PER_SEC = RATE * CHANNELS * SAMPWIDTH
CHUNK = 4096   # ca. 23 ms, Vielfaches der Framegröße (4 Byte)
SEP = "\x1f"   # Feldtrenner in der playerctl-Ausgabe
OUTDIR_ENV = "BTRECORDER_OUTDIR"  # Umgebungsvariable für den Zielordner
POLL = 0.5     # Sekunden zwischen zwei Abfragen der Abspielposition

Log = Callable[[str], None]


# ---- Song-Infos (MPRIS) -----------------------------------------------------

@dataclass(frozen=True)
class Track:
    player: str
    status: str
    artist: Optional[str]
    title: Optional[str]
    album: Optional[str]
    art_url: Optional[str]
    length: Optional[float] = None  # Songlänge in Sekunden (mpris:length)

    @property
    def playing(self) -> bool:
        return self.status == "Playing"

    @property
    def label(self) -> Optional[str]:
        """"Interpret - Titel" (oder was davon vorhanden ist)."""
        return " - ".join(x for x in (self.artist, self.title) if x) or None

    @property
    def key(self) -> tuple:
        """Identifiziert den Song; der Wiedergabestatus gehört nicht dazu."""
        return (self.player, self.artist, self.title, self.album)


class NowPlaying:
    """Verfolgt den aktuellen Song über `playerctl --follow`."""

    FIELDS = ("playerName", "status", "artist", "title", "album", "mpris:artUrl", "mpris:length")

    def __init__(self, player: Optional[str], log: Log):
        self.player = player
        self.log = log
        self.current: Optional[Track] = None
        self.listeners: list[Callable[[Optional[Track]], None]] = []
        self._proc: Optional[subprocess.Popen] = None

    @property
    def available(self) -> bool:
        return shutil.which("playerctl") is not None

    def start(self) -> None:
        if not self.available:
            self.log("playerctl nicht gefunden – Aufnahme ohne Song-Infos.")
            return
        fmt = SEP.join("{{%s}}" % f for f in self.FIELDS)
        cmd = ["playerctl"]
        if self.player:
            cmd += ["--player", self.player]
        cmd += ["--follow", "metadata", "--format", fmt]
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def position(self, player: str) -> Optional[tuple[float, Optional[str], Optional[str]]]:
        """Aktuelle Abspielposition (s) zusammen mit Interpret und Titel, aus einem Aufruf."""
        fmt = SEP.join(("{{position}}", "{{artist}}", "{{title}}"))
        try:
            out = subprocess.run(["playerctl", "--player", player, "metadata", "--format", fmt],
                                 capture_output=True, text=True, timeout=2).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        parts = out.rstrip("\n").split(SEP)
        if len(parts) != 3 or not parts[0].isdigit():
            return None
        return int(parts[0]) / 1e6, parts[1].strip() or None, parts[2].strip() or None

    def _loop(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            parts = line.rstrip("\n").split(SEP)
            if len(parts) != len(self.FIELDS) or not any(parts[2:5]):
                track = None  # kein Player aktiv oder keine Metadaten
            else:
                player, status, artist, title, album, art, length = (p.strip() or None for p in parts)
                track = Track(player or "?", status or "", artist, title, album, art,
                              int(length) / 1e6 if length and length.isdigit() and int(length) > 0 else None)
            if track != self.current:
                self.current = track
                for cb in list(self.listeners):
                    try:
                        cb(track)
                    except Exception as e:  # ein fehlerhafter Listener darf den Loop nicht beenden
                        self.log(f"Fehler bei Titelwechsel: {e}")


# ---- Nur bestimmte Apps aufnehmen (PipeWire) --------------------------------

def pw_objects() -> list[dict]:
    """Aktueller PipeWire-Graph als Liste von Objekten (pw-dump)."""
    out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5, check=True).stdout
    return json.loads(out or "[]")


def stream_names(props: dict) -> list[str]:
    """Namen, unter denen ein Wiedergabestrom gefunden werden kann."""
    keys = ("application.name", "application.process.binary", "node.name", "application.id")
    return [str(props[k]) for k in keys if props.get(k)]


def output_streams(objs: list[dict]) -> list[tuple[int, dict]]:
    return [(o["id"], o.get("info", {}).get("props", {})) for o in objs
            if o.get("type") == "PipeWire:Interface:Node"
            and o.get("info", {}).get("props", {}).get("media.class") == "Stream/Output/Audio"]


def list_apps() -> int:
    """Gibt aus, welche Apps gerade einen Wiedergabestrom haben (für --app)."""
    for tool in ("pw-dump",):
        if not shutil.which(tool):
            print(f"{tool} nicht gefunden – PipeWire wird benötigt.", file=sys.stderr)
            return 1
    streams = output_streams(pw_objects())
    if not streams:
        print("Gerade gibt keine App Ton aus. Starte die Wiedergabe und versuche es erneut.")
        return 0
    for _, props in streams:
        app = props.get("application.name", "?")
        binary = props.get("application.process.binary", "")
        media = props.get("media.name", "")
        print(f"{app:30} Programm: {binary:20} {media}")
    print("\nFür --app genügt ein Teil eines dieser Namen, z. B. --app spotify.")
    return 0


class AppCapture:
    """
    Nimmt nur den Ton bestimmter Apps auf.

    Legt ein virtuelles Ausgabegerät an und verbindet die Wiedergabeströme
    der gewählten Apps per pw-link *zusätzlich* damit. Die normale Ausgabe
    (Lautsprecher, Bluetooth) bleibt unverändert; aufgenommen wird der
    Monitor des virtuellen Geräts.
    """

    SINK = "btrecorder_capture"

    def __init__(self, apps: list[str], log: Log):
        self.apps = [a.lower() for a in apps]
        self.log = log
        self.monitor = f"{self.SINK}.monitor"
        self._module: Optional[str] = None
        self._running = False
        self._linked_nodes: set[int] = set()
        self._thread: Optional[threading.Thread] = None

    def matches(self, props: dict) -> bool:
        names = [n.lower() for n in stream_names(props)]
        return any(a in n for a in self.apps for n in names)

    def start(self) -> None:
        if self._running:
            return
        missing = [t for t in ("pactl", "pw-dump", "pw-link") if not shutil.which(t)]
        if missing:
            raise RuntimeError(f"Für --app wird PipeWire benötigt ({', '.join(missing)} nicht gefunden).")
        self._unload_leftovers()
        default = self._pactl("get-default-sink").strip()
        self._module = self._pactl(
            "load-module", "module-null-sink", f"sink_name={self.SINK}",
            "sink_properties=device.description=BtRecorder").strip()
        # Das virtuelle Gerät darf nicht zur Standardausgabe werden.
        if default and self._pactl("get-default-sink").strip() != default:
            self._pactl("set-default-sink", default)
        atexit.register(self.stop)
        self._running = True
        self._linked_nodes.clear()
        self._sync()
        if not self._linked_nodes:
            self.log(f"Warte auf Ton von: {', '.join(self.apps)}")
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._module:
            try:
                self._pactl("unload-module", self._module)  # entfernt auch alle Verbindungen
            except Exception:
                pass
            self._module = None

    def _pactl(self, *args: str) -> str:
        return subprocess.run(["pactl", *args], capture_output=True, text=True,
                              timeout=5, check=True).stdout

    def _unload_leftovers(self) -> None:
        """Entfernt ein virtuelles Gerät, das ein abgestürzter Lauf hinterlassen hat."""
        try:
            for line in self._pactl("list", "short", "modules").splitlines():
                parts = line.split("\t")
                if len(parts) >= 3 and parts[1] == "module-null-sink" and f"sink_name={self.SINK}" in parts[2]:
                    self._pactl("unload-module", parts[0])
        except Exception:
            pass

    def _loop(self) -> None:
        while self._running:
            time.sleep(1)
            try:
                self._sync()
            except Exception as e:
                self.log(f"App-Auswahl: {e}")

    def _sync(self) -> None:
        """Verbindet neu aufgetauchte Ströme der gewählten Apps mit dem virtuellen Gerät."""
        objs = pw_objects()
        ports = [o for o in objs if o.get("type") == "PipeWire:Interface:Port"]
        links = {(o.get("info", {}).get("output-port-id"), o.get("info", {}).get("input-port-id"))
                 for o in objs if o.get("type") == "PipeWire:Interface:Link"}
        sink_id = next((o["id"] for o in objs if o.get("type") == "PipeWire:Interface:Node"
                        and o.get("info", {}).get("props", {}).get("node.name") == self.SINK), None)
        if sink_id is None:
            return

        def node_ports(nid: int, direction: str) -> dict[str, int]:
            res = {}
            for o in ports:
                info = o.get("info", {})
                props = info.get("props", {})
                if str(props.get("node.id")) == str(nid) and info.get("direction") == direction \
                        and not props.get("port.monitor"):
                    res[str(props.get("audio.channel", "")).upper()] = o["id"]
            return res

        sink_in = node_ports(sink_id, "input")
        if not sink_in:
            return
        alive = set()
        for nid, props in output_streams(objs):
            if not self.matches(props):
                continue
            alive.add(nid)
            for ch, port in node_ports(nid, "output").items():
                for target in self._targets(ch, sink_in):
                    if (port, target) not in links:
                        subprocess.run(["pw-link", str(port), str(target)],
                                       capture_output=True, timeout=5)
            if nid not in self._linked_nodes:
                self._linked_nodes.add(nid)
                self.log(f"Aufnahme von: {props.get('application.name') or props.get('node.name')}")
        self._linked_nodes &= alive

    @staticmethod
    def _targets(ch: str, sink_in: dict[str, int]) -> list[int]:
        """Ordnet einen App-Kanal den Stereo-Eingängen des virtuellen Geräts zu."""
        if ch in sink_in:
            return [sink_in[ch]]
        left, right = sink_in.get("FL"), sink_in.get("FR")
        if ch.endswith("L") and left is not None:
            return [left]
        if ch.endswith("R") and right is not None:
            return [right]
        return [p for p in (left, right) if p is not None]  # Mono, Mitte, unbekannt


# ---- Aufnahme ---------------------------------------------------------------

class Segment:
    """Eine einzelne Aufnahmedatei (temporär als WAV)."""

    def __init__(self, tmpdir: Path, track: Optional[Track]):
        self.track = track
        self.started = datetime.now()
        fd, name = tempfile.mkstemp(suffix=".wav", dir=tmpdir)
        os.close(fd)
        self.path = Path(name)
        self._w = wave.open(str(self.path), "wb")
        self._w.setnchannels(CHANNELS)
        self._w.setsampwidth(SAMPWIDTH)
        self._w.setframerate(RATE)
        self.bytes = 0
        # Für die Längenprüfung:
        self.start_pos: Optional[float] = None  # Songposition beim Aufnahmebeginn
        self.last_pos: Optional[float] = None   # zuletzt gemessene Songposition
        self.paused = 0.0                        # Summe der Pausen (s)
        self.pause_since = time.monotonic() if track and not track.playing else None
        self.mixed = False                       # enthält mehrere Songs (--no-split)

    def write(self, data: bytes) -> None:
        self._w.writeframesraw(data)
        self.bytes += len(data)

    def close(self) -> None:
        self._w.close()

    @property
    def seconds(self) -> float:
        return self.bytes / BYTES_PER_SEC

    def paused_total(self) -> float:
        extra = time.monotonic() - self.pause_since if self.pause_since is not None else 0.0
        return self.paused + extra

    def set_playing(self, playing: bool) -> None:
        if not playing and self.pause_since is None:
            self.pause_since = time.monotonic()
        elif playing and self.pause_since is not None:
            self.paused += time.monotonic() - self.pause_since
            self.pause_since = None


class Recorder:
    def __init__(self, outdir: Path, fmt: str, split: bool, only_playing: bool,
                 min_seconds: float, device: str, monitor_stream: Optional[int],
                 now_playing: NowPlaying, log: Log,
                 incomplete: str = "keep", tolerance: float = 2.0,
                 capture: Optional[AppCapture] = None):
        self.outdir = outdir
        self.capture = capture
        self.incomplete = incomplete
        self.tolerance = tolerance
        self.fmt = fmt
        self.split = split
        self.only_playing = only_playing
        self.min_seconds = min_seconds
        self.device = device
        self.monitor_stream = monitor_stream
        self.np = now_playing
        self.log = log
        self.tmpdir = outdir / ".btrecorder-tmp"
        self.running = False
        self._proc: Optional[subprocess.Popen] = None
        self._seg: Optional[Segment] = None
        self._lock = threading.Lock()
        self._pump_thread: Optional[threading.Thread] = None
        self._finalizers: list[threading.Thread] = []
        now_playing.listeners.append(self._on_track)

    # -- Steuerung --

    def start(self) -> None:
        if self.running:
            return
        if not shutil.which("parec"):
            raise RuntimeError("parec nicht gefunden (Paket pulseaudio-utils installieren).")
        if self.fmt != "wav" and not shutil.which("ffmpeg"):
            raise RuntimeError(f"Für {self.fmt.upper()} wird ffmpeg benötigt.")
        try:
            self.outdir.mkdir(parents=True, exist_ok=True)
            self.tmpdir.mkdir(exist_ok=True)
        except OSError as e:
            raise RuntimeError(f"Zielordner {self.outdir} kann nicht angelegt werden: {e.strerror}. "
                               "Pfad prüfen (Groß-/Kleinschreibung, Laufwerk eingehängt?).") from e
        device = self.device
        if self.capture:
            try:
                self.capture.start()
            except subprocess.CalledProcessError as e:
                raise RuntimeError(f"Virtuelles Gerät konnte nicht angelegt werden: "
                                   f"{(e.stderr or '').strip() or e}") from e
            device = self.capture.monitor

        cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}",
               f"--channels={CHANNELS}", "--latency-msec=50"]
        if self.monitor_stream is not None:
            cmd.append(f"--monitor-stream={self.monitor_stream}")
        else:
            cmd += ["-d", device]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        with self._lock:
            self._seg = Segment(self.tmpdir, self.np.current)
            self.running = True
        self._pump_thread = threading.Thread(target=self._pump, daemon=True)
        self._pump_thread.start()
        if self.np.available:
            threading.Thread(target=self._watch, daemon=True).start()
        label = self.np.current.label if self.np.current else None
        self.log(f"Aufnahme läuft: {label}" if label else "Aufnahme läuft …")

    def stop(self) -> None:
        if not self.running:
            return
        self.running = False
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        if self._pump_thread:
            self._pump_thread.join(2)
        if self.capture:
            self.capture.stop()
        with self._lock:
            seg, self._seg = self._seg, None
        if seg:
            self._finalize(seg)  # synchron, damit beim Beenden nichts verloren geht
        for t in self._finalizers:
            t.join()
        self._finalizers.clear()
        try:
            self.tmpdir.rmdir()
        except OSError:
            pass

    # -- intern --

    def _pump(self) -> None:
        assert self._proc and self._proc.stdout
        while True:
            data = self._proc.stdout.read(CHUNK)
            if not data:
                break
            t = self.np.current
            if self.only_playing and t is not None and not t.playing:
                continue  # Pause nicht als Stille mitschneiden
            with self._lock:
                if self._seg:
                    self._seg.write(data)
        if self.running:  # parec ist von selbst beendet worden
            err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            self.log(f"Audioquelle beendet{': ' + err if err else ''}")
            threading.Thread(target=self.stop, daemon=True).start()

    def _music_seconds(self, seg: Segment) -> float:
        """Aufgenommene Dauer ohne mitgeschnittene Pausen."""
        return seg.seconds - (0.0 if self.only_playing else seg.paused_total())

    def _watch(self) -> None:
        """Fragt regelmäßig die Abspielposition ab (für die Längenprüfung)."""
        while self.running:
            time.sleep(POLL)
            seg = self._seg
            t = seg.track if seg else None
            if not t or not t.playing:
                continue
            q = self.np.position(t.player)
            if not q or (q[1], q[2]) != (t.artist, t.title):
                continue  # Titel hat inzwischen gewechselt
            with self._lock:
                if self._seg is not seg:
                    continue
                if seg.start_pos is None:
                    seg.start_pos = max(0.0, q[0] - self._music_seconds(seg))
                seg.last_pos = q[0]

    def check(self, seg: Segment) -> tuple[Optional[bool], str]:
        """Vergleicht die aufgenommene Dauer mit der Songlänge."""
        t = seg.track
        if seg.mixed or t is None:
            return None, ""
        if not t.length:
            return None, "Songlänge unbekannt, keine Prüfung"
        music = self._music_seconds(seg)
        diff = music - t.length
        if abs(diff) <= self.tolerance:
            return True, f"vollständig ({mmss(music)} von {mmss(t.length)})"
        reasons = []
        if seg.start_pos is not None and seg.start_pos > self.tolerance:
            reasons.append(f"Anfang fehlt, Aufnahme ab {mmss(seg.start_pos)}")
        if seg.last_pos is not None and seg.last_pos < t.length - self.tolerance - POLL:
            reasons.append(f"Ende fehlt, zuletzt bei {mmss(seg.last_pos)}")
        if diff > 0:
            reasons.append("länger als der Song (gespult oder Werbung?)")
        if not reasons:
            reasons.append("Länge weicht ab (gespult oder Aussetzer?)")
        return False, f"unvollständig, {mmss(music)} von {mmss(t.length)}: " + "; ".join(reasons)

    def _on_track(self, t: Optional[Track]) -> None:
        old = None
        with self._lock:
            if not self.running or not self._seg:
                return
            seg = self._seg
            if seg.track is None and t is not None and t.label:
                seg.track = t  # Aufnahme lief zunächst ohne Infos – nachträglich übernehmen
            elif t is not None and t.label and seg.track is not None and t.key != seg.track.key:
                if self.split:
                    old, self._seg = seg, Segment(self.tmpdir, t)
                else:
                    seg.mixed = True
            elif seg.track is not None and t is not None and t.key == seg.track.key:
                seg.set_playing(t.playing)
                seg.track = t  # z. B. Status, Länge oder Cover-URL nachgereicht
        if old:
            self.log(f"Neuer Titel: {t.label}")
            th = threading.Thread(target=self._finalize, args=(old,), daemon=True)
            self._finalizers.append(th)
            th.start()

    def _finalize(self, seg: Segment) -> None:
        seg.close()
        if seg.seconds < self.min_seconds:
            seg.path.unlink(missing_ok=True)
            if seg.seconds > 0:
                self.log(f"Verworfen (nur {seg.seconds:.1f} s).")
            return
        ok, verdict = self.check(seg)
        if ok is False and self.incomplete == "delete":
            self.log(f"Verworfen: {seg.track.label}, {verdict}")
            seg.path.unlink(missing_ok=True)
            return
        target = self.outdir / "Unvollständig" if ok is False and self.incomplete == "move" else self.outdir
        try:
            target.mkdir(parents=True, exist_ok=True)
            # Eine vorhandene Datei gleichen Namens wird nur durch eine vollständige
            # Aufnahme ersetzt; sonst wird eine Nummer angehängt.
            out, replaced = save(seg, target, self.fmt, overwrite=ok is True)
            mark = {True: "✓", False: "⚠"}.get(ok, "")
            self.log(f"{'Ersetzt' if replaced else 'Gespeichert'}: {out}"
                     + (f"\n  {mark} {verdict}" if verdict else ""))
        except Exception as e:
            self.log(f"Speichern fehlgeschlagen: {e}")
        finally:
            seg.path.unlink(missing_ok=True)


# ---- Speichern --------------------------------------------------------------

def mmss(sec: float) -> str:
    sec = max(0, round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def safe_name(s: str, max_bytes: int = 200) -> str:
    """Entfernt unzulässige Zeichen und kürzt auf max_bytes (UTF-8), Dateisysteme erlauben 255."""
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip(" .")
    return s.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .")


def file_label(t: Optional[Track]) -> Optional[str]:
    """Dateiname ohne Endung: "Interpret - Album - Titel" (fehlende Teile entfallen)."""
    if t is None or not (t.artist or t.title):
        return None
    return safe_name(" - ".join(x for x in (t.artist, t.album, t.title) if x)) or None


def unique(path: Path) -> Path:
    n, p = 2, path
    while p.exists():
        p = path.with_name(f"{path.stem} {n}{path.suffix}")
        n += 1
    return p


def save(seg: Segment, outdir: Path, fmt: str, overwrite: bool = False) -> tuple[Path, bool]:
    """
    Speichert die Aufnahme. Mit overwrite=True wird eine vorhandene Datei gleichen
    Namens ersetzt, sonst eine Nummer angehängt. Rückgabe: (Pfad, ersetzt?).
    Die Datei wird erst unter einem temporären Namen geschrieben und dann in einem
    Schritt umbenannt, damit eine vorhandene Datei bei einem Fehler erhalten bleibt.
    """
    t = seg.track
    stamp = seg.started.strftime("%Y%m%d_%H%M%S")
    name = file_label(t) or f"BT_{stamp}"
    out = outdir / f"{name}.{fmt}"
    if not overwrite:
        out = unique(out)
    replaced = out.exists()
    part = outdir / f".{name}.part.{fmt}"
    tags = {"title": t.title, "artist": t.artist, "album": t.album} if t else {}
    tags = {k: v for k, v in tags.items() if v}

    try:
        if fmt == "wav":
            append_info_chunk(seg.path, tags)
            shutil.move(seg.path, part)
            umask = os.umask(0); os.umask(umask)
            os.chmod(part, 0o666 & ~umask)  # mkstemp legt Dateien mit 0600 an
        else:
            cover = fetch_cover(t.art_url) if t else None
            try:
                try:
                    run_ffmpeg(seg.path, part, fmt, tags, cover)
                except subprocess.CalledProcessError:
                    if not cover:
                        raise
                    run_ffmpeg(seg.path, part, fmt, tags, None)  # Cover-Format nicht unterstützt
            finally:
                if cover:
                    cover.unlink(missing_ok=True)
        os.replace(part, out)
    finally:
        part.unlink(missing_ok=True)
    return out, replaced


def run_ffmpeg(src: Path, out: Path, fmt: str, tags: dict, cover: Optional[Path]) -> None:
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if cover:
        cmd += ["-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:v", "copy",
                "-disposition:v", "attached_pic", "-metadata:s:v", "comment=Cover (front)"]
    cmd += ["-c:a", "flac"] if fmt == "flac" else ["-c:a", "libmp3lame", "-q:a", "2", "-id3v2_version", "3"]
    for k, v in tags.items():
        cmd += ["-metadata", f"{k}={v}"]
    cmd.append(str(out))
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)


def append_info_chunk(path: Path, tags: dict) -> None:
    """Hängt einen RIFF-"LIST/INFO"-Block an und korrigiert die RIFF-Größe."""
    fields = [("INAM", tags.get("title")), ("IART", tags.get("artist")), ("IPRD", tags.get("album"))]
    body = b"INFO"
    for cid, value in fields:
        if not value:
            continue
        data = value.encode("utf-8") + b"\0"
        body += cid.encode() + struct.pack("<I", len(data)) + data
        if len(data) % 2:
            body += b"\0"
    if body == b"INFO":
        return
    with open(path, "r+b") as f:
        f.seek(0, 2)
        if f.tell() % 2:
            f.write(b"\0")
        f.write(b"LIST" + struct.pack("<I", len(body)) + body)
        size = f.tell()
        f.seek(4)
        f.write(struct.pack("<I", size - 8))


def fetch_cover_bytes(url: Optional[str]) -> Optional[bytes]:
    if not url:
        return None
    try:
        if url.startswith("file://"):
            return Path(urllib.request.url2pathname(url[7:])).read_bytes()
        if url.startswith(("http://", "https://")):
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.read(5_000_000)
    except Exception:
        pass
    return None


def fetch_cover(url: Optional[str]) -> Optional[Path]:
    data = fetch_cover_bytes(url)
    if not data:
        return None
    fd, name = tempfile.mkstemp(suffix=".img")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return Path(name)


# ---- Oberfläche (tkinter) ---------------------------------------------------

def run_gui(rec: Recorder, np: NowPlaying, events: "queue.Queue") -> None:
    import io
    import tkinter as tk
    try:
        from PIL import Image, ImageTk
    except ImportError:
        Image = ImageTk = None

    root = tk.Tk()
    root.title("BT Recorder")
    root.resizable(False, False)
    frame = tk.Frame(root, padx=24, pady=24)
    frame.pack()

    placeholder = tk.PhotoImage(width=200, height=200)
    cover = tk.Label(frame, image=placeholder, bg="#e0e0e0")
    cover.pack()
    title = tk.Label(frame, font=("TkDefaultFont", 15, "bold"), wraplength=320)
    artist = tk.Label(frame, font=("TkDefaultFont", 12), wraplength=320)
    album = tk.Label(frame, fg="#666", wraplength=320)
    source = tk.Label(frame, fg="#888")
    for w in (title, artist, album, source):
        w.pack()

    split_var = tk.BooleanVar(value=rec.split)
    tk.Checkbutton(frame, text="Pro Song eine Datei", variable=split_var,
                   command=lambda: setattr(rec, "split", split_var.get())).pack(pady=(16, 0))
    status = tk.Label(frame, wraplength=320, pady=8)
    status.pack()
    button = tk.Button(frame, width=20)
    button.pack()
    tk.Label(frame, text=f"Ziel: {rec.outdir}", fg="#888").pack(pady=(8, 0))
    if rec.capture:
        tk.Label(frame, text=f"Nur: {', '.join(rec.capture.apps)}", fg="#888").pack()

    state = {"art_url": None, "img": None}

    def update_button():
        button.config(text="Stopp & speichern" if rec.running else "Aufnahme starten")

    def on_button():
        if rec.running:
            threading.Thread(target=rec.stop, daemon=True).start()
        else:
            try:
                rec.start()
            except Exception as e:
                status.config(text=str(e))
        root.after(200, update_button)

    button.config(command=on_button)

    def show_cover(data: Optional[bytes]):
        img = None
        if data and Image:
            try:
                im = Image.open(io.BytesIO(data)).convert("RGB")
                im.thumbnail((200, 200))
                img = ImageTk.PhotoImage(im)
            except Exception:
                img = None
        elif data:
            try:
                img = tk.PhotoImage(data=data)  # ohne Pillow nur PNG/GIF
            except Exception:
                img = None
        state["img"] = img
        cover.config(image=img or placeholder)

    def show_track(t: Optional[Track]):
        if not np.available:
            title.config(text="Keine Song-Infos")
            artist.config(text="playerctl ist nicht installiert.")
            album.config(text=""); source.config(text="")
        elif t is None:
            title.config(text="Es läuft gerade nichts")
            artist.config(text=""); album.config(text=""); source.config(text="")
        else:
            title.config(text=t.title or "Unbekannter Titel")
            artist.config(text=t.artist or "")
            album.config(text=t.album or "")
            source.config(text=("▶ " if t.playing else "⏸ ") + t.player)
        url = t.art_url if t else None
        if url != state["art_url"]:
            state["art_url"] = url
            if url is None:
                show_cover(None)
            else:
                def load(u=url):
                    events.put(("cover", (u, fetch_cover_bytes(u))))
                threading.Thread(target=load, daemon=True).start()

    def poll():
        while True:
            try:
                kind, payload = events.get_nowait()
            except queue.Empty:
                break
            if kind == "track":
                show_track(payload)
            elif kind == "log":
                status.config(text=payload)
                update_button()
            elif kind == "cover" and payload[0] == state["art_url"]:
                show_cover(payload[1])
        root.after(100, poll)

    def on_close():
        status.config(text="Speichere …")
        root.update_idletasks()
        rec.stop()
        np.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    show_track(np.current)
    update_button()
    poll()
    root.mainloop()


# ---- Einstieg ---------------------------------------------------------------

def load_dotenv() -> list[Path]:
    """
    Liest KEY=VALUE-Zeilen aus .env im aktuellen Ordner und neben diesem Skript.
    Bereits gesetzte Umgebungsvariablen haben Vorrang. Erlaubt sind Kommentare (#),
    ein vorangestelltes "export", Leerzeichen um "=" und Anführungszeichen.
    """
    loaded = []
    candidates = [Path.cwd() / ".env", Path(__file__).resolve().parent / ".env"]
    for path in dict.fromkeys(c.resolve() for c in candidates):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().removeprefix("export ").strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            else:
                value = value.split(" #", 1)[0].strip()  # Kommentar am Zeilenende
            if key and key not in os.environ:
                os.environ[key] = value
        loaded.append(path)
    return loaded


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Systemsound mit Song-Infos mitschneiden.")
    ap.add_argument("-o", "--outdir", type=Path, default=default_outdir(),
                    help=f"Zielordner (Standard: ${OUTDIR_ENV}, sonst ~/Musik/BtRecorder "
                         "bzw. ~/Music/BtRecorder)")
    ap.add_argument("-f", "--format", choices=("wav", "flac", "mp3"), default="flac",
                    help="Dateiformat (Standard: flac; flac/mp3 brauchen ffmpeg)")
    ap.add_argument("--split", action=argparse.BooleanOptionalAction, default=True,
                    help="bei jedem Titelwechsel speichern und eine neue Datei beginnen "
                         "(Standard: an; --no-split nimmt alles in eine Datei auf)")
    ap.add_argument("--only-playing", action="store_true",
                    help="nichts aufnehmen, solange der Player pausiert ist")
    ap.add_argument("--incomplete", choices=("keep", "move", "delete"), default="delete",
                    help="Songs, deren Länge nicht passt: behalten, in den "
                         "Unterordner Unvollständig verschieben oder verwerfen (Standard)")
    ap.add_argument("--tolerance", type=float, default=2.0,
                    help="erlaubte Abweichung von der Songlänge in Sekunden (Standard: 2)")
    ap.add_argument("--min-seconds", type=float, default=3.0,
                    help="kürzere Dateien verwerfen (Standard: 3)")
    ap.add_argument("-p", "--player",
                    help="nur diesen MPRIS-Player verfolgen, z. B. spotify (siehe playerctl -l)")
    ap.add_argument("-d", "--device", default="@DEFAULT_MONITOR@",
                    help="Pulse/PipeWire-Quelle (Standard: Monitor der Standardausgabe)")
    ap.add_argument("--monitor-stream", type=int, metavar="INDEX",
                    help="nur einen einzelnen Wiedergabestrom aufnehmen (pactl list short sink-inputs)")
    ap.add_argument("-a", "--app", action="append", metavar="NAME",
                    help="nur den Ton dieser App aufnehmen, mehrfach angebbar, z. B. "
                         "--app spotify --app audacity (braucht PipeWire)")
    ap.add_argument("--list-apps", action="store_true",
                    help="Apps anzeigen, die gerade Ton ausgeben, und beenden")
    ap.add_argument("--cli", action="store_true", help="ohne Oberfläche, sofort aufnehmen")
    args = ap.parse_args()

    if args.list_apps:
        return list_apps()
    if args.app and (args.monitor_stream is not None or args.device != ap.get_default("device")):
        ap.error("--app lässt sich nicht mit --device oder --monitor-stream kombinieren")
    if args.app and not args.player:
        # Song-Infos nur von den gewählten Apps (Apps ohne MPRIS werden ignoriert)
        args.player = ",".join(a.lower() for a in args.app)

    events: "queue.Queue" = queue.Queue()
    use_gui = not args.cli and has_gui()
    log: Log = (lambda m: events.put(("log", m))) if use_gui else (lambda m: print(m, flush=True))

    np = NowPlaying(args.player, log)
    capture = AppCapture(args.app, log) if args.app else None
    rec = Recorder(args.outdir.expanduser(), args.format, args.split, args.only_playing,
                   args.min_seconds, args.device, args.monitor_stream, np, log,
                   args.incomplete, args.tolerance, capture)

    if use_gui:
        np.listeners.append(lambda t: events.put(("track", t)))
        np.start()
        run_gui(rec, np, events)
        return 0

    np.listeners.append(lambda t: print(
        f"{'▶' if t.playing else '⏸'} {t.label or '?'}  [{t.player}]" if t else "– kein Player aktiv –",
        flush=True))
    np.start()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        rec.start()
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Zielordner: {rec.outdir}", flush=True)
    print("Strg+C beendet die Aufnahme und speichert.", flush=True)
    while not stop.wait(0.5):
        if not rec.running:
            break
    rec.stop()
    np.stop()
    return 0


def default_outdir() -> Path:
    env = os.environ.get(OUTDIR_ENV, "").strip()
    if env:
        return Path(os.path.expandvars(env)).expanduser()
    try:
        music = subprocess.run(["xdg-user-dir", "MUSIC"], capture_output=True, text=True,
                               timeout=2).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        music = ""
    if not music or music == str(Path.home()):
        music = str(Path.home() / ("Musik" if (Path.home() / "Musik").is_dir() else "Music"))
    return Path(music) / "BtRecorder"


def has_gui() -> bool:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        import tkinter  # noqa: F401
        return True
    except ImportError:
        return False


if __name__ == "__main__":
    sys.exit(main())
