package de.example.btrecorder

import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.Handler
import android.os.Looper
import android.service.notification.NotificationListenerService
import androidx.core.app.NotificationManagerCompat

/**
 * Leerer NotificationListenerService. Er wird nur benötigt, weil Android den
 * Zugriff auf fremde Mediensitzungen (Spotify, YouTube Music, …) an die
 * Berechtigung "Benachrichtigungszugriff" knüpft.
 */
class MediaListenerService : NotificationListenerService()

/** Liest Titel, Interpret, Album und Cover des aktuell spielenden Players. */
object NowPlaying {

    data class Track(
        val title: String?,
        val artist: String?,
        val album: String?,
        val art: Bitmap?,
        val packageName: String,
        val playing: Boolean,
    ) {
        val appName: String
            get() = when (packageName) {
                "com.spotify.music" -> "Spotify"
                "com.google.android.apps.youtube.music" -> "YouTube Music"
                "com.amazon.mp3" -> "Amazon Music"
                "com.aspiro.tidal" -> "TIDAL"
                "deezer.android.app" -> "Deezer"
                else -> packageName
            }

        /** "Interpret - Titel" (oder was davon vorhanden ist). */
        val label: String?
            get() = listOfNotNull(artist, title).joinToString(" - ").ifBlank { null }
    }

    @Volatile var current: Track? = null
        private set

    /** Wird im Main-Thread aufgerufen, sobald sich etwas ändert. */
    var listener: ((Track?) -> Unit)? = null

    private val main = Handler(Looper.getMainLooper())
    private var manager: MediaSessionManager? = null
    private val callbacks = mutableMapOf<MediaController, MediaController.Callback>()

    fun hasPermission(ctx: Context): Boolean =
        NotificationManagerCompat.getEnabledListenerPackages(ctx).contains(ctx.packageName)

    /** Mehrfacher Aufruf ist unschädlich. */
    fun start(ctx: Context) {
        if (manager != null || !hasPermission(ctx)) return
        val app = ctx.applicationContext
        val msm = app.getSystemService(MediaSessionManager::class.java)
        val cn = ComponentName(app, MediaListenerService::class.java)
        try {
            msm.addOnActiveSessionsChangedListener({ list -> setControllers(list.orEmpty()) }, cn, main)
            setControllers(msm.getActiveSessions(cn))
            manager = msm
        } catch (_: SecurityException) {
            // Berechtigung (noch) nicht aktiv – später erneut versuchen.
        }
    }

    private fun setControllers(list: List<MediaController>) {
        callbacks.forEach { (c, cb) -> c.unregisterCallback(cb) }
        callbacks.clear()
        for (c in list) {
            val cb = object : MediaController.Callback() {
                override fun onMetadataChanged(metadata: MediaMetadata?) = update()
                override fun onPlaybackStateChanged(state: PlaybackState?) = update()
            }
            c.registerCallback(cb, main)
            callbacks[c] = cb
        }
        update()
    }

    private fun update() {
        val cs = callbacks.keys
        val c = cs.firstOrNull { it.playbackState?.state == PlaybackState.STATE_PLAYING }
            ?: cs.firstOrNull()
        val md = c?.metadata
        current = if (c == null || md == null) null else Track(
            title = md.getString(MediaMetadata.METADATA_KEY_TITLE),
            artist = md.getString(MediaMetadata.METADATA_KEY_ARTIST)
                ?: md.getString(MediaMetadata.METADATA_KEY_ALBUM_ARTIST),
            album = md.getString(MediaMetadata.METADATA_KEY_ALBUM),
            art = md.getBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART)
                ?: md.getBitmap(MediaMetadata.METADATA_KEY_ART),
            packageName = c.packageName,
            playing = c.playbackState?.state == PlaybackState.STATE_PLAYING,
        )
        listener?.invoke(current)
    }
}
