package dev.kopiboard.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.core.content.FileProvider
import dev.kopiboard.core.Crypto
import dev.kopiboard.core.SecretGuard
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList

/** A way to reach other devices: the relay, or a direct nearby connection. */
interface Transport {
    fun isReady(): Boolean
    fun send(envelope: String): Boolean
}

data class Clip(
    val id: String,
    val kind: String,          // "text" | "image" | "file"
    val text: String,          // file: its name
    val imagePath: String?,    // image: local path; file: content URI
    val source: String,        // device name
    val ts: Long,              // epoch millis
    val outgoing: Boolean,
)

data class SyncStatus(
    val running: Boolean = false,
    val relay: String = "off",            // off | connecting | connected | reconnecting
    val nearby: List<String> = emptyList(),
    val lastEvent: String? = null,
)

sealed class SendResult(val message: String) {
    object NotPaired : SendResult("Not paired yet. Open kopiboard to pair.")
    object Empty : SendResult("Clipboard is empty")
    object Secret : SendResult("Looks like a password or key. Not sent.")
    object Duplicate : SendResult("That came from your computer already")
    object Sent : SendResult("Sent to your computer")
    object Queued : SendResult("Will send when your computer is reachable")
}

/**
 * Same pipeline as kopiboard/engine.py:
 *   outgoing: secret guard -> seal (XSalsa20-Poly1305) -> every ready transport (or queue)
 *   incoming: open + verify -> drop own echo / duplicates -> secret guard -> clipboard (if fresh)
 */
class Engine(private val ctx: Context) {
    val prefs = Prefs(ctx)
    private val main = Handler(Looper.getMainLooper())
    private val transports = CopyOnWriteArrayList<Transport>()
    private val seen = object : LinkedHashMap<String, Boolean>(256) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Boolean>?) = size > 5000
    }
    private val pending = ArrayDeque<Pair<Long, String>>() // (createdAtMillis, envelope)
    @Volatile private var lastReceivedHash: String? = null

    private val _recent = MutableStateFlow(prefs.loadRecent())
    val recent: StateFlow<List<Clip>> = _recent.asStateFlow()
    private val _status = MutableStateFlow(SyncStatus())
    val status: StateFlow<SyncStatus> = _status.asStateFlow()

    val deviceName: String by lazy {
        Settings.Global.getString(ctx.contentResolver, Settings.Global.DEVICE_NAME)?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER} ${Build.MODEL}"
    }

    fun key(): ByteArray? = prefs.groupKey
    val isPaired: Boolean get() = key() != null

    /** Set by SyncService while the nearby connection is up; file sharing uses it directly. */
    @Volatile var nearby: NearbyClient? = null
    val files: FileShare by lazy { FileShare(ctx, this) }

    fun register(t: Transport) = transports.add(t)
    fun unregister(t: Transport) = transports.remove(t)
    fun updateStatus(f: (SyncStatus) -> SyncStatus) = _status.update(f)

    @Synchronized
    private fun markSeen(id: String): Boolean {
        if (seen.containsKey(id)) return true
        seen[id] = true
        return false
    }

    // --------------------------------------------------------------- outgoing
    fun sendText(text: String?): SendResult {
        val key = key() ?: return SendResult.NotPaired
        if (text.isNullOrBlank()) return SendResult.Empty
        if (SecretGuard.containsSecret(text)) return SendResult.Secret
        if (sha(text.toByteArray()) == lastReceivedHash) return SendResult.Duplicate
        val id = Crypto.tokenHex(8)
        val payload = JSONObject().put("type", "clip").put("id", id).put("kind", "text").put("text", text)
        addRecent(Clip(id, "text", text, null, deviceName, System.currentTimeMillis(), true))
        return dispatch(key, payload)
    }

    fun sendImage(png: ByteArray): SendResult {
        val key = key() ?: return SendResult.NotPaired
        if (png.isEmpty()) return SendResult.Empty
        val id = Crypto.tokenHex(8)
        val file = saveImage(id, png)
        val payload = JSONObject().put("type", "clip").put("id", id).put("kind", "image")
            .put("mime", "image/png").put("image_b64", Base64.getEncoder().encodeToString(png))
        addRecent(Clip(id, "image", "", file.absolutePath, deviceName, System.currentTimeMillis(), true))
        return dispatch(key, payload)
    }

    private fun dispatch(key: ByteArray, payload: JSONObject): SendResult {
        payload.put("ts", System.currentTimeMillis() / 1000.0)
            .put("device", deviceName)
            .put("device_id", prefs.deviceId)
        val id = payload.getString("id")
        markSeen(id)
        val envelope = JSONObject().put("t", "msg").put("id", id)
            .put("data", Crypto.sealToB64(key, payload.toString())).toString()
        if (deliver(envelope)) return SendResult.Sent
        synchronized(pending) {
            pending.addLast(System.currentTimeMillis() to envelope)
            while (pending.size > 20) pending.removeFirst()
        }
        return SendResult.Queued
    }

    private fun deliver(envelope: String): Boolean {
        var sent = false
        for (t in transports) if (t.isReady() && t.send(envelope)) sent = true
        return sent
    }

    /** Transports call this when they (re)connect. Old clips expire with the handoff window. */
    fun flushPending() {
        val now = System.currentTimeMillis()
        val items = synchronized(pending) {
            val fresh = pending.filter { now - it.first < prefs.applyWindowSeconds * 1000L }
            pending.clear()
            fresh
        }
        for (item in items) if (!deliver(item.second)) synchronized(pending) { pending.addLast(item) }
    }

    fun pendingCount(): Int = synchronized(pending) { pending.size }

    // --------------------------------------------------------------- incoming
    fun onEnvelope(envelope: JSONObject) {
        val key = key() ?: return
        val msg = try {
            JSONObject(Crypto.openFromB64(key, envelope.optString("data")))
        } catch (e: Exception) {
            return // wrong group or tampered: drop silently
        }
        if (msg.optString("device_id") == prefs.deviceId) return
        if (msg.optString("type") == "file") { files.onChunk(msg); return } // chunks dedupe themselves
        if (msg.optString("type") != "clip") return
        val id = msg.optString("id")
        if (id.isEmpty() || markSeen(id)) return // same clip via relay and nearby: apply once

        val ts = msg.optDouble("ts", 0.0)
        val fresh = ts <= 0 || System.currentTimeMillis() / 1000.0 - ts <= prefs.applyWindowSeconds
        val source = msg.optString("device", "computer")
        val tsMillis = if (ts > 0) (ts * 1000).toLong() else System.currentTimeMillis()

        when (msg.optString("kind")) {
            "text" -> {
                val text = msg.optString("text")
                if (text.isEmpty() || SecretGuard.containsSecret(text)) return
                addRecent(Clip(id, "text", text, null, source, tsMillis, false))
                if (fresh && prefs.autoCopy) {
                    lastReceivedHash = sha(text.toByteArray())
                    main.post { clipboard().setPrimaryClip(ClipData.newPlainText("kopiboard", text)) }
                }
                updateStatus { it.copy(lastEvent = "From $source: ${text.take(60)}") }
            }
            "image" -> {
                val png = try { Base64.getDecoder().decode(msg.optString("image_b64")) } catch (e: Exception) { return }
                if (png.size < 8 || png.size > MAX_IMAGE || !isPng(png)) return
                val file = saveImage(id, png)
                addRecent(Clip(id, "image", "", file.absolutePath, source, tsMillis, false))
                if (fresh && prefs.autoCopy) main.post { copyImage(file) }
                updateStatus { it.copy(lastEvent = "Image from $source") }
            }
        }
    }

    // ------------------------------------------------------------------ local
    fun copyToClipboard(clip: Clip) {
        if (clip.kind == "image" && clip.imagePath != null) {
            copyImage(File(clip.imagePath))
        } else {
            lastReceivedHash = sha(clip.text.toByteArray())
            clipboard().setPrimaryClip(ClipData.newPlainText("kopiboard", clip.text))
        }
    }

    private fun copyImage(file: File) {
        if (!file.exists()) return
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", file)
        clipboard().setPrimaryClip(ClipData.newUri(ctx.contentResolver, "Image", uri))
    }

    fun unpair() {
        prefs.unpair()
        _recent.value = emptyList()
        File(ctx.filesDir, "clips").deleteRecursively()
    }

    private fun clipboard() = ctx.getSystemService(ClipboardManager::class.java)

    private fun saveImage(id: String, png: ByteArray): File {
        val dir = File(ctx.filesDir, "clips").apply { mkdirs() }
        return File(dir, "$id.png").apply { writeBytes(png) }
    }

    fun addFileClip(id: String, name: String, uri: String, source: String, outgoing: Boolean) {
        addRecent(Clip(id, "file", name, uri, source, System.currentTimeMillis(), outgoing))
        updateStatus { it.copy(lastEvent = if (outgoing) "Sent $name" else "File from $source: $name") }
    }

    private fun addRecent(clip: Clip) {
        _recent.update { list ->
            val next = (listOf(clip) + list.filter { it.id != clip.id }).take(Prefs.MAX_RECENT)
            // drop image files that fell off the list (received files stay in Downloads)
            list.filter { old -> old.kind == "image" && next.none { it.id == old.id } }
                .forEach { old -> old.imagePath?.let { File(it).delete() } }
            next
        }
        prefs.saveRecent(_recent.value)
    }

    companion object {
        const val MAX_IMAGE = 8 * 1024 * 1024
        private fun isPng(b: ByteArray) =
            b[0] == 0x89.toByte() && b[1] == 'P'.code.toByte() && b[2] == 'N'.code.toByte() && b[3] == 'G'.code.toByte()

        fun sha(b: ByteArray): String = Crypto.hex(MessageDigest.getInstance("SHA-256").digest(b))
    }
}
