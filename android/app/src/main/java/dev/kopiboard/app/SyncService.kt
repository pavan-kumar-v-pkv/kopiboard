package dev.kopiboard.app

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.IBinder
import android.widget.Toast
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

/**
 * Keeps the relay and nearby connections open so clips from your computer land on the phone's
 * clipboard automatically (computer -> phone). Android doesn't allow background clipboard reads,
 * so phone -> computer goes through the Quick Settings tile, the notification button, or Share.
 */
class SyncService : Service() {
    private lateinit var engine: Engine
    private var relay: RelayClient? = null
    private var nearby: NearbyClient? = null
    private var netCallback: ConnectivityManager.NetworkCallback? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val http by lazy {
        OkHttpClient.Builder()
            .pingInterval(20, TimeUnit.SECONDS)
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        engine = (application as KopiboardApp).engine
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            engine.prefs.syncEnabled = false
            stopSelf()
            return START_NOT_STICKY
        }
        startForeground(NOTIFICATION_ID, buildNotification(engine.status.value), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        if (!engine.isPaired) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (relay == null && nearby == null) startTransports()
        if (intent?.action == ACTION_SEND_FILES) sendFiles(intent)
        return START_STICKY
    }

    /** Files shared to kopiboard. The read permission for the URIs came with the intent's ClipData. */
    private fun sendFiles(intent: Intent) {
        val clip = intent.clipData ?: return
        val uris = (0 until clip.itemCount).mapNotNull { clip.getItemAt(it).uri }
        scope.launch(Dispatchers.IO) {
            // a fresh start: give the nearby connection a few seconds to come up
            for (i in 0 until 40) {
                if (engine.nearby?.devices()?.isNotEmpty() == true) break
                delay(250)
            }
            for (uri in uris) {
                val outcome = engine.files.send(uri)
                withContext(Dispatchers.Main) {
                    Toast.makeText(this@SyncService, outcome.message, Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun startTransports() {
        engine.updateStatus { it.copy(running = true) }
        if (!engine.prefs.relayUrl.isNullOrBlank() && !engine.prefs.nearbyOnly) {
            relay = RelayClient(engine, http).also { engine.register(it); it.start() }
        }
        nearby = NearbyClient(this, engine, http).also { engine.register(it); engine.nearby = it; it.start() }

        scope.launch {
            engine.status.collect { s ->
                getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification(s))
            }
        }

        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                scope.launch { relay?.kick(); nearby?.kick() }
            }
        }
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(cb)
        netCallback = cb
    }

    override fun onDestroy() {
        netCallback?.let { runCatching { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } }
        relay?.let { it.stop(); engine.unregister(it) }
        nearby?.let { it.stop(); engine.unregister(it) }
        engine.nearby = null
        relay = null
        nearby = null
        engine.updateStatus { SyncStatus() }
        scope.cancel()
        super.onDestroy()
    }

    private fun buildNotification(s: SyncStatus): Notification {
        val where = when {
            s.nearby.isNotEmpty() -> "Nearby: ${s.nearby.joinToString()}"
            s.relay == "connected" -> "Connected via relay"
            !s.running -> "Starting…"
            else -> "Looking for your computer…"
        }
        val immutable = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), immutable)
        val sendIntent = Intent(this, SendClipboardActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val send = PendingIntent.getActivity(this, 1, sendIntent, immutable)
        val stop = PendingIntent.getService(this, 2, Intent(this, SyncService::class.java).setAction(ACTION_STOP), immutable)
        return NotificationCompat.Builder(this, KopiboardApp.CHANNEL_SYNC)
            .setSmallIcon(R.drawable.ic_stat_clip)
            .setContentTitle(where)
            .setContentText(s.lastEvent ?: "Copies on your computer appear here automatically")
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(open)
            .addAction(0, "Send clipboard", send)
            .addAction(0, "Stop", stop)
            .build()
    }

    companion object {
        private const val NOTIFICATION_ID = 1
        private const val ACTION_STOP = "dev.kopiboard.app.STOP"
        const val ACTION_SEND_FILES = "dev.kopiboard.app.SEND_FILES"

        fun sendFiles(ctx: Context, uris: List<android.net.Uri>) {
            if (uris.isEmpty()) return
            val data = android.content.ClipData.newRawUri("files", uris[0])
            uris.drop(1).forEach { data.addItem(android.content.ClipData.Item(it)) }
            val i = Intent(ctx, SyncService::class.java).setAction(ACTION_SEND_FILES)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            i.clipData = data
            (ctx.applicationContext as KopiboardApp).engine.prefs.syncEnabled = true
            ContextCompat.startForegroundService(ctx, i)
        }

        fun start(ctx: Context) {
            val engine = (ctx.applicationContext as KopiboardApp).engine
            if (!engine.isPaired) return
            engine.prefs.syncEnabled = true
            try {
                ContextCompat.startForegroundService(ctx, Intent(ctx, SyncService::class.java))
            } catch (e: Exception) {
                // Android blocks starting a foreground service from the background; it will start
                // next time the app, the tile, or Share is used.
            }
        }

        fun stop(ctx: Context) {
            (ctx.applicationContext as KopiboardApp).engine.prefs.syncEnabled = false
            ctx.stopService(Intent(ctx, SyncService::class.java))
        }

        fun restart(ctx: Context) {
            ctx.stopService(Intent(ctx, SyncService::class.java))
            start(ctx)
        }
    }
}
