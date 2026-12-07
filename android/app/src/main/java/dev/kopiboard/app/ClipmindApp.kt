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
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }

    companion object {
        const val CHANNEL_SYNC = "sync"
    }
}
