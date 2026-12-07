package dev.kopiboard.app

import android.app.PendingIntent
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService

/** Quick Settings tile: one tap sends whatever is on the phone's clipboard to your computer. */
class ClipTileService : TileService() {
    override fun onStartListening() {
        super.onStartListening()
        val engine = (application as KopiboardApp).engine
        qsTile?.apply {
            state = if (engine.isPaired) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
            label = getString(R.string.tile_label)
            if (Build.VERSION.SDK_INT >= 29) {
                val s = engine.status.value
                subtitle = when {
                    !engine.isPaired -> "Not paired"
                    s.nearby.isNotEmpty() -> s.nearby.first()
                    s.relay == "connected" -> "via relay"
                    else -> "tap to send"
                }
            }
            updateTile()
        }
    }

    override fun onClick() {
        super.onClick()
        val intent = Intent(this, SendClipboardActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (Build.VERSION.SDK_INT >= 34) {
            val pi = PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            startActivityAndCollapse(pi)
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(intent)
        }
    }
}
