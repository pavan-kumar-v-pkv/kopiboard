package dev.kopiboard.app

import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import androidx.core.app.NotificationCompat
import dev.kopiboard.core.Crypto
import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.ceil

/**
 * File sharing, same protocol as kopiboard/files.py: a file travels as 512 KB chunks, each one a
 * sealed message carrying the file's metadata, over the nearby connection only. The receiver
 * writes chunks at their offset, checks the SHA-256, then saves to Downloads/kopiboard.
 */
class FileShare(private val ctx: Context, private val engine: Engine) {

    private class Partial(
        val id: String, val name: String, val size: Long, val mime: String, val sha256: String,
        val chunks: Int, val source: String, val part: File,
        val received: MutableSet<Int> = HashSet(), var updated: Long = System.currentTimeMillis(),
    )

    private val partials = ConcurrentHashMap<String, Partial>()
    private val finished = object : LinkedHashMap<String, Boolean>() {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Boolean>?) = size > 200
    }
    private val notifications = ctx.getSystemService(NotificationManager::class.java)

    // ------------------------------------------------------------------ sending

    sealed class SendOutcome(val message: String) {
        class Sent(name: String, to: String) : SendOutcome("Sent $name to $to")
        class Failed(why: String) : SendOutcome(why)
    }

    /** Blocking: call from a background thread. */
    fun send(uri: Uri): SendOutcome {
        val key = engine.key() ?: return SendOutcome.Failed("Not paired yet. Open kopiboard to pair.")
        val nearby = engine.nearby
        val devices = nearby?.devices().orEmpty()
        if (nearby == null || devices.isEmpty()) {
            return SendOutcome.Failed("No computer nearby. File sharing works on the same Wi-Fi.")
        }
        val (rawName, size) = describe(uri) ?: return SendOutcome.Failed("Couldn't read that file")
        val name = safeName(rawName)
        if (size > MAX_FILE) return SendOutcome.Failed("Files over 4 GB aren't supported")
        val mime = ctx.contentResolver.getType(uri) ?: "application/octet-stream"
        val id = Crypto.tokenHex(16)
        val to = devices.joinToString { it.second }
        val notifId = id.hashCode()
        return try {
            val sha = sha256(uri)
            val n = chunkCount(size)
            ctx.contentResolver.openInputStream(uri)!!.use { input ->
                val buf = ByteArray(CHUNK)
                for (i in 0 until n) {
                    val len = readFully(input, buf, if (i < n - 1) CHUNK else (size - CHUNK.toLong() * (n - 1)).toInt())
                    val payload = JSONObject()
                        .put("type", "file").put("id", id).put("name", name).put("size", size).put("mime", mime)
                        .put("sha256", sha).put("chunks", n).put("chunk", i)
                        .put("data_b64", Base64.getEncoder().encodeToString(buf.copyOf(len)))
                        .put("ts", System.currentTimeMillis() / 1000.0)
                        .put("device", engine.deviceName).put("device_id", engine.prefs.deviceId)
                    val envelope = JSONObject().put("t", "msg").put("id", "$id.$i")
                        .put("data", Crypto.sealToB64(key, payload.toString())).toString()
                    if (nearby.sendBlocking(envelope) == 0) throw IllegalStateException("The computer disconnected")
                    if (i % 4 == 0 || i == n - 1) progress(notifId, "Sending $name", i + 1, n)
                }
            }
            nearby.awaitDrained()
            notifications.cancel(notifId)
            engine.addFileClip(id, name, uri.toString(), engine.deviceName, outgoing = true)
            SendOutcome.Sent(name, to)
        } catch (e: Exception) {
            notifications.cancel(notifId)
            SendOutcome.Failed("Couldn't send $name: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun describe(uri: Uri): Pair<String, Long>? = try {
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)
            ?.use { c ->
                if (!c.moveToFirst()) null
                else {
                    val name = c.getString(c.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME)) ?: "file"
                    val sizeIdx = c.getColumnIndex(OpenableColumns.SIZE)
                    val size = if (sizeIdx >= 0 && !c.isNull(sizeIdx)) c.getLong(sizeIdx) else countBytes(uri)
                    name to size
                }
            }
    } catch (e: Exception) {
        null
    }

    private fun countBytes(uri: Uri): Long {
        var total = 0L
        ctx.contentResolver.openInputStream(uri)?.use { input ->
            val buf = ByteArray(1 shl 16)
            while (true) {
                val r = input.read(buf); if (r < 0) break; total += r
            }
        }
        return total
    }

    private fun sha256(uri: Uri): String {
        val md = MessageDigest.getInstance("SHA-256")
        ctx.contentResolver.openInputStream(uri)!!.use { input ->
            val buf = ByteArray(1 shl 16)
            while (true) {
                val r = input.read(buf); if (r < 0) break; md.update(buf, 0, r)
            }
        }
        return Crypto.hex(md.digest())
    }

    private fun readFully(input: java.io.InputStream, buf: ByteArray, want: Int): Int {
        var off = 0
        while (off < want) {
            val r = input.read(buf, off, want - off)
            if (r < 0) throw IllegalStateException("The file changed while sending")
            off += r
        }
        return off
    }

    // ------------------------------------------------------------------ receiving

    /** Called by the engine for each decrypted file chunk (on the connection's thread). */
    fun onChunk(msg: JSONObject) {
        val id = msg.optString("id")
        val size = msg.optLong("size", -1)
        val chunks = msg.optInt("chunks", -1)
        val i = msg.optInt("chunk", -1)
        val sha = msg.optString("sha256").lowercase()
        if (!ID.matches(id) || !SHA.matches(sha)) return
        if (size < 0 || size > MAX_FILE || chunks != chunkCount(size) || i !in 0 until chunks) return
        val data = try { Base64.getDecoder().decode(msg.optString("data_b64")) } catch (e: Exception) { return }
        val expected = if (i < chunks - 1) CHUNK.toLong() else size - CHUNK.toLong() * (chunks - 1)
        if (data.size.toLong() != expected) return

        val done: Partial?
        synchronized(this) {
            if (finished.containsKey(id)) return
            expireStalled()
            val p = partials.getOrPut(id) {
                val dir = File(ctx.cacheDir, "incoming").apply { mkdirs() }
                val part = File(dir, "$id.part")
                RandomAccessFile(part, "rw").use { it.setLength(size) }
                Partial(id, safeName(msg.optString("name")), size, msg.optString("mime").ifEmpty { "application/octet-stream" },
                    sha, chunks, msg.optString("device", "your computer"), part)
            }
            if (!p.received.add(i)) return
            RandomAccessFile(p.part, "rw").use { f -> f.seek(i.toLong() * CHUNK); f.write(data) }
            p.updated = System.currentTimeMillis()
            if (p.received.size == p.chunks) {
                partials.remove(id)
                finished[id] = true
                done = p
            } else {
                done = null
                if (p.received.size % 4 == 1) progress(id.hashCode(), "Receiving ${p.name}", p.received.size, p.chunks)
            }
        }
        done?.let { finish(it) }
    }

    private fun finish(p: Partial) {
        val notifId = p.id.hashCode()
        try {
            if (sha256(Uri.fromFile(p.part)) != p.sha256) throw IllegalStateException("arrived damaged")
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, p.name)
                put(MediaStore.Downloads.MIME_TYPE, p.mime)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/kopiboard")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = ctx.contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("couldn't create the file in Downloads")
            resolver.openOutputStream(uri)!!.use { out -> p.part.inputStream().use { it.copyTo(out) } }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            engine.addFileClip(p.id, p.name, uri.toString(), p.source, outgoing = false)
            notifyReceived(notifId, p.name, p.source, uri, p.mime)
        } catch (e: Exception) {
            notifications.cancel(notifId)
            notify(notifId, "Couldn't receive ${p.name}", e.message ?: "error", null)
        } finally {
            p.part.delete()
        }
    }

    private fun expireStalled() {
        val now = System.currentTimeMillis()
        partials.values.filter { now - it.updated > STALL_MS }.forEach {
            partials.remove(it.id)
            it.part.delete()
            notifications.cancel(it.id.hashCode())
        }
    }

    // ------------------------------------------------------------------ notifications

    private fun progress(id: Int, title: String, done: Int, total: Int) {
        val n = NotificationCompat.Builder(ctx, KopiboardApp.CHANNEL_FILES)
            .setSmallIcon(R.drawable.ic_stat_clip)
            .setContentTitle(title)
            .setProgress(total, done, false)
            .setOnlyAlertOnce(true)
            .setOngoing(true)
            .setSilent(true)
            .build()
        runCatching { notifications.notify(id, n) }
    }

    private fun notifyReceived(id: Int, name: String, source: String, uri: Uri, mime: String) {
        val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        notify(id, "Received $name", "From $source · saved to Downloads/kopiboard", view)
    }

    private fun notify(id: Int, title: String, text: String, tap: Intent?) {
        val b = NotificationCompat.Builder(ctx, KopiboardApp.CHANNEL_FILES)
            .setSmallIcon(R.drawable.ic_stat_clip)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
        if (tap != null) {
            b.setContentIntent(PendingIntent.getActivity(ctx, id, tap, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        }
        runCatching { notifications.notify(id, b.build()) }
    }

    companion object {
        const val CHUNK = 512 * 1024
        const val MAX_FILE = 4L * 1024 * 1024 * 1024
        private const val STALL_MS = 10 * 60 * 1000L
        private val ID = Regex("[0-9a-f]{8,64}")
        private val SHA = Regex("[0-9a-f]{64}")
        private val UNSAFE = Regex("[\\x00-\\x1f\\x7f<>:\"/\\\\|?*]")

        fun chunkCount(size: Long): Int = maxOf(1, ceil(size / CHUNK.toDouble()).toInt())

        fun safeName(raw: String?): String {
            var n = (raw ?: "").replace('\\', '/').substringAfterLast('/')
            n = UNSAFE.replace(n, "_").trim().trim('.').trim()
            if (n.isEmpty()) n = "file"
            if (n.length > 180) {
                val dot = n.lastIndexOf('.')
                val ext = if (dot > 0) n.substring(dot).take(20) else ""
                n = n.take(180 - ext.length) + ext
            }
            return n
        }

        fun open(ctx: Context, clip: Clip) {
            val uri = clip.imagePath?.let(Uri::parse) ?: return
            val mime = ctx.contentResolver.getType(uri) ?: "*/*"
            val intent = Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { ctx.startActivity(Intent.createChooser(intent, clip.text).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        }
    }
}
