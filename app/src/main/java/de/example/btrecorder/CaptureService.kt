package de.example.btrecorder

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ContentValues
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Environment
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.MediaStore
import androidx.core.app.ServiceCompat
import java.io.File
import java.io.FileOutputStream
import java.io.RandomAccessFile
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Foreground-Service, der per AudioPlaybackCapture alles mitschneidet,
 * was auf dem Gerät abgespielt wird (unabhängig vom Ausgabegerät, also
 * auch während die Wiedergabe über Bluetooth läuft), und es als WAV in
 * Musik/BtRecorder speichert.
 */
class CaptureService : Service() {

    companion object {
        const val ACTION_START = "start"
        const val ACTION_STOP = "stop"
        const val EXTRA_RESULT_CODE = "resultCode"
        const val EXTRA_DATA = "data"

        private const val CHANNEL_ID = "capture"
        private const val NOTIFICATION_ID = 1
        private const val SAMPLE_RATE = 44_100
        private const val CHANNELS = 2
        private const val BITS = 16

        @Volatile var isRecording = false
            private set

        /** Wird im Main-Thread aufgerufen: (läuft?, Statusmeldung). */
        var listener: ((Boolean, String) -> Unit)? = null
    }

    private val main = Handler(Looper.getMainLooper())
    private var projection: MediaProjection? = null
    private var record: AudioRecord? = null
    private var worker: Thread? = null
    private var tempFile: File? = null
    @Volatile private var dataBytes = 0L
    private var track: NowPlaying.Track? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopRecording()
                return START_NOT_STICKY
            }
            ACTION_START -> {
                if (isRecording) return START_NOT_STICKY
                // Muss VOR getMediaProjection() laufen (Pflicht ab Android 14).
                ServiceCompat.startForeground(
                    this, NOTIFICATION_ID, buildNotification(),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
                )
                val code = intent.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
                @Suppress("DEPRECATION")
                val data: Intent? = intent.getParcelableExtra(EXTRA_DATA)
                if (code != Activity.RESULT_OK || data == null) {
                    finish("Keine Aufnahme-Freigabe erhalten.")
                    return START_NOT_STICKY
                }
                try {
                    startRecording(code, data)
                } catch (e: Exception) {
                    finish("Start fehlgeschlagen: ${e.message}")
                }
            }
        }
        return START_NOT_STICKY
    }

    @Suppress("MissingPermission") // RECORD_AUDIO wird in MainActivity geprüft
    private fun startRecording(code: Int, data: Intent) {
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val mp = mpm.getMediaProjection(code, data)
            ?: throw IllegalStateException("MediaProjection nicht verfügbar")
        projection = mp
        // Ab Android 14 muss ein Callback registriert sein; beendet der Nutzer
        // die Freigabe über das System, speichern wir sauber.
        mp.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() { stopRecording() }
        }, main)

        val config = AudioPlaybackCaptureConfiguration.Builder(mp)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()

        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setSampleRate(SAMPLE_RATE)
            .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
            .build()

        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE, AudioFormat.CHANNEL_IN_STEREO, AudioFormat.ENCODING_PCM_16BIT
        )
        val ar = AudioRecord.Builder()
            .setAudioFormat(format)
            .setBufferSizeInBytes(minBuf * 4)
            .setAudioPlaybackCaptureConfig(config)
            .build()
        if (ar.state != AudioRecord.STATE_INITIALIZED) {
            ar.release()
            throw IllegalStateException("AudioRecord konnte nicht initialisiert werden")
        }
        record = ar

        val tmp = File(cacheDir, "capture.wav").also { it.delete() }
        tempFile = tmp
        dataBytes = 0L
        NowPlaying.start(this)
        track = NowPlaying.current
        isRecording = true
        ar.startRecording()

        worker = Thread {
            val buf = ByteArray(minBuf)
            FileOutputStream(tmp).use { out ->
                out.write(ByteArray(44)) // Platzhalter für WAV-Header
                while (isRecording) {
                    val n = ar.read(buf, 0, buf.size)
                    if (n > 0) { out.write(buf, 0, n); dataBytes += n }
                }
            }
        }.also { it.start() }

        notifyListener(true, track?.label?.let { "Aufnahme läuft: $it" } ?: "Aufnahme läuft …")
    }

    private fun stopRecording() {
        if (!isRecording) { stopSelf(); return }
        isRecording = false
        try { record?.stop() } catch (_: Exception) {}
        worker?.join(2000)
        record?.release(); record = null
        projection?.stop(); projection = null

        val msg = try {
            val tmp = tempFile!!
            appendInfoChunk(tmp, track)
            writeWavHeader(tmp, dataBytes)
            "Gespeichert: ${saveToMusic(tmp, track)}"
        } catch (e: Exception) {
            "Speichern fehlgeschlagen: ${e.message}"
        } finally {
            tempFile?.delete()
        }
        finish(msg)
    }

    private fun finish(msg: String) {
        isRecording = false
        notifyListener(false, msg)
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        if (isRecording) stopRecording()
        super.onDestroy()
    }

    // ---- WAV ---------------------------------------------------------------

    /**
     * Hängt einen RIFF-"LIST/INFO"-Block mit Titel, Interpret und Album an,
     * damit Musik-Apps die Aufnahme richtig beschriften.
     */
    private fun appendInfoChunk(file: File, t: NowPlaying.Track?) {
        if (t == null) return
        val fields = listOf("INAM" to t.title, "IART" to t.artist, "IPRD" to t.album)
            .filter { !it.second.isNullOrBlank() }
        if (fields.isEmpty()) return
        val body = java.io.ByteArrayOutputStream()
        body.write("INFO".toByteArray())
        for ((id, value) in fields) {
            val bytes = value!!.toByteArray(Charsets.UTF_8) + 0.toByte()   // null-terminiert
            body.write(id.toByteArray())
            body.write(le32(bytes.size))
            body.write(bytes)
            if (bytes.size % 2 == 1) body.write(0)                  // auf gerade Länge auffüllen
        }
        // Falls die PCM-Daten eine ungerade Länge haben, braucht der data-Chunk ein Füllbyte.
        val pad = if (dataBytes % 2 == 1L) byteArrayOf(0) else byteArrayOf()
        file.appendBytes(pad + "LIST".toByteArray() + le32(body.size()) + body.toByteArray())
    }

    private fun le32(v: Int) = byteArrayOf(
        (v and 0xff).toByte(), (v shr 8 and 0xff).toByte(),
        (v shr 16 and 0xff).toByte(), (v shr 24 and 0xff).toByte()
    )

    private fun writeWavHeader(file: File, dataLen: Long) {
        val byteRate = SAMPLE_RATE * CHANNELS * BITS / 8
        RandomAccessFile(file, "rw").use { f ->
            f.seek(0)
            f.writeBytes("RIFF"); f.writeIntLE((file.length() - 8).toInt())
            f.writeBytes("WAVE")
            f.writeBytes("fmt "); f.writeIntLE(16)
            f.writeShortLE(1)                       // PCM
            f.writeShortLE(CHANNELS)
            f.writeIntLE(SAMPLE_RATE)
            f.writeIntLE(byteRate)
            f.writeShortLE(CHANNELS * BITS / 8)     // Block align
            f.writeShortLE(BITS)
            f.writeBytes("data"); f.writeIntLE(dataLen.toInt())
        }
    }

    private fun RandomAccessFile.writeIntLE(v: Int) {
        write(v and 0xff); write(v shr 8 and 0xff); write(v shr 16 and 0xff); write(v shr 24 and 0xff)
    }

    private fun RandomAccessFile.writeShortLE(v: Int) {
        write(v and 0xff); write(v shr 8 and 0xff)
    }

    /** Kopiert die Datei nach Musik/BtRecorder (MediaStore, keine Speicher-Berechtigung nötig). */
    private fun saveToMusic(file: File, t: NowPlaying.Track?): String {
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        val song = t?.label
            ?.replace(Regex("[\\\\/:*?\"<>|]"), "_")   // im Dateinamen unzulässige Zeichen
            ?.take(80)
        val name = if (song != null) "$song ($stamp).wav" else "BT_$stamp.wav"
        val values = ContentValues().apply {
            put(MediaStore.Audio.Media.DISPLAY_NAME, name)
            put(MediaStore.Audio.Media.MIME_TYPE, "audio/wav")
            put(MediaStore.Audio.Media.RELATIVE_PATH, Environment.DIRECTORY_MUSIC + "/BtRecorder")
            put(MediaStore.Audio.Media.IS_PENDING, 1)
        }
        val uri = contentResolver.insert(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, values)
            ?: throw IllegalStateException("MediaStore-Eintrag fehlgeschlagen")
        contentResolver.openOutputStream(uri)!!.use { out -> file.inputStream().use { it.copyTo(out) } }
        values.clear(); values.put(MediaStore.Audio.Media.IS_PENDING, 0)
        contentResolver.update(uri, values, null, null)
        return "Musik/BtRecorder/$name"
    }

    // ---- Notification ------------------------------------------------------

    private fun buildNotification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Aufnahme", NotificationManager.IMPORTANCE_LOW)
        )
        val stop = PendingIntent.getService(
            this, 0,
            Intent(this, CaptureService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE
        )
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("Audio-Aufnahme läuft")
            .setContentText("Wiedergabe wird mitgeschnitten")
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Stopp & speichern", stop).build())
            .setOngoing(true)
            .build()
    }

    private fun notifyListener(running: Boolean, msg: String) {
        main.post { listener?.invoke(running, msg) }
    }
}
