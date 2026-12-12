package dev.kopiboard.app

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager

class KopiboardApp : Application() {
    val engine: Engine by lazy { Engine(this) }

    override fun onCreate() {
        super.onCreate()
        val channel = NotificationChannel(CHANNEL_SYNC, "Clipboard sync", NotificationManager.IMPORTANCE_LOW).apply {
            description = "Shows that kopiboard is connected to your computer"
            setShowBadge(false)
        }
        val files = NotificationChannel(CHANNEL_FILES, "Files", NotificationManager.IMPORTANCE_DEFAULT).apply {
            description = "Files sent and received between your devices"
        }
        getSystemService(NotificationManager::class.java).createNotificationChannels(listOf(channel, files))
    }

    companion object {
        const val CHANNEL_SYNC = "sync"
        const val CHANNEL_FILES = "files"
    }
}
