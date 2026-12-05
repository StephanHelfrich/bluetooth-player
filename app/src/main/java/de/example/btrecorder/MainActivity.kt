package de.example.btrecorder

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat

class MainActivity : ComponentActivity() {

    private lateinit var btStatus: TextView
    private lateinit var status: TextView
    private lateinit var button: Button

    // "Läuft gerade"-Bereich
    private lateinit var cover: ImageView
    private lateinit var songTitle: TextView
    private lateinit var songArtist: TextView
    private lateinit var songAlbum: TextView
    private lateinit var songSource: TextView
    private lateinit var grantButton: Button

    private val permissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
            if (result[Manifest.permission.RECORD_AUDIO] == true) requestProjection()
            else status.text = "Ohne Mikrofon-/Audio-Berechtigung ist keine Aufnahme möglich."
        }

    private val projectionLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
            if (res.resultCode != Activity.RESULT_OK || res.data == null) {
                status.text = "Freigabe abgelehnt."
                return@registerForActivityResult
            }
            val i = Intent(this, CaptureService::class.java)
                .setAction(CaptureService.ACTION_START)
                .putExtra(CaptureService.EXTRA_RESULT_CODE, res.resultCode)
                .putExtra(CaptureService.EXTRA_DATA, res.data)
            ContextCompat.startForegroundService(this, i)
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val dp = resources.displayMetrics.density
        val pad = (24 * dp).toInt()

        cover = ImageView(this).apply {
            layoutParams = LinearLayout.LayoutParams((200 * dp).toInt(), (200 * dp).toInt())
            scaleType = ImageView.ScaleType.CENTER_CROP
            setBackgroundColor(0xFFE0E0E0.toInt())
        }
        songTitle = TextView(this).apply {
            textSize = 20f; setTypeface(typeface, Typeface.BOLD); gravity = Gravity.CENTER
            setPadding(0, (12 * dp).toInt(), 0, 0)
        }
        songArtist = TextView(this).apply { textSize = 16f; gravity = Gravity.CENTER }
        songAlbum = TextView(this).apply { textSize = 14f; gravity = Gravity.CENTER; alpha = 0.7f }
        songSource = TextView(this).apply { textSize = 12f; gravity = Gravity.CENTER; alpha = 0.6f }
        grantButton = Button(this).apply {
            text = "Song-Infos erlauben"
            setOnClickListener {
                startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
            }
        }

        btStatus = TextView(this).apply { textSize = 14f; setPadding(0, pad, 0, 0) }
        status = TextView(this).apply { textSize = 16f; setPadding(0, pad / 2, 0, pad / 2) }
        button = Button(this).apply { setOnClickListener { onButton() } }

        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(pad, pad, pad, pad)
            listOf(cover, songTitle, songArtist, songAlbum, songSource, grantButton,
                btStatus, status, button).forEach(::addView)
        })
    }

    override fun onResume() {
        super.onResume()
        CaptureService.listener = { running, msg -> status.text = msg; updateButton(running) }
        updateButton(CaptureService.isRecording)
        btStatus.text = if (bluetoothOutputConnected())
            "🎧 Bluetooth-Audiogerät verbunden"
        else
            "⚠️ Kein Bluetooth-Audiogerät verbunden – aufgenommen wird trotzdem die Gerätewiedergabe."

        // Nach Rückkehr aus den Einstellungen ggf. jetzt erst starten
        NowPlaying.start(this)
        NowPlaying.listener = ::showTrack
        showTrack(NowPlaying.current)
    }

    override fun onPause() {
        CaptureService.listener = null
        NowPlaying.listener = null
        super.onPause()
    }

    private fun showTrack(t: NowPlaying.Track?) {
        val allowed = NowPlaying.hasPermission(this)
        grantButton.visibility = if (allowed) View.GONE else View.VISIBLE
        when {
            !allowed -> {
                cover.setImageDrawable(null)
                songTitle.text = "Keine Song-Infos"
                songArtist.text = "Erlaube BT Recorder den Benachrichtigungszugriff,"
                songAlbum.text = "damit Titel und Interpret angezeigt werden."
                songSource.text = ""
            }
            t == null -> {
                cover.setImageDrawable(null)
                songTitle.text = "Es läuft gerade nichts"
                songArtist.text = ""; songAlbum.text = ""; songSource.text = ""
            }
            else -> {
                cover.setImageBitmap(t.art)
                songTitle.text = t.title ?: "Unbekannter Titel"
                songArtist.text = t.artist ?: ""
                songAlbum.text = t.album ?: ""
                songSource.text = (if (t.playing) "▶ " else "⏸ ") + t.appName
            }
        }
    }

    private fun updateButton(running: Boolean) {
        button.text = if (running) "Stopp & speichern" else "Aufnahme starten"
    }

    private fun onButton() {
        if (CaptureService.isRecording) {
            startService(Intent(this, CaptureService::class.java).setAction(CaptureService.ACTION_STOP))
            return
        }
        val needed = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) needed += Manifest.permission.POST_NOTIFICATIONS
        val missing = needed.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) requestProjection() else permissionLauncher.launch(missing.toTypedArray())
    }

    private fun requestProjection() {
        val mpm = getSystemService(MediaProjectionManager::class.java)
        projectionLauncher.launch(mpm.createScreenCaptureIntent())
    }

    private fun bluetoothOutputConnected(): Boolean {
        val am = getSystemService(AudioManager::class.java)
        val btTypes = buildSet {
            add(AudioDeviceInfo.TYPE_BLUETOOTH_A2DP)
            if (Build.VERSION.SDK_INT >= 31) {
                add(AudioDeviceInfo.TYPE_BLE_HEADSET)
                add(AudioDeviceInfo.TYPE_BLE_SPEAKER)
            }
            if (Build.VERSION.SDK_INT >= 33) add(AudioDeviceInfo.TYPE_BLE_BROADCAST)
        }
        return am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any { it.type in btTypes }
    }
}
