package dev.kopiboard.app

import android.content.BroadcastReceiver
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.core.content.IntentCompat
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream

/**
 * Invisible activity behind the Quick Settings tile and the notification's "Send clipboard"
 * button. Android 10+ only lets the app that has window focus read the clipboard, so this
 * activity takes focus for a moment, reads the clip, sends it and closes.
 */
class SendClipboardActivity : ComponentActivity() {
    private var handled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        SyncService.start(this)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        val clip = getSystemService(ClipboardManager::class.java).primaryClip
        val item = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)
        val uri = item?.uri
        val isImage = uri != null &&
            (clip?.description?.hasMimeType("image/*") == true || contentResolver.getType(uri)?.startsWith("image/") == true)
        val text = if (isImage) null else item?.coerceToText(this)?.toString()

        lifecycleScope.launch {
            val engine = (application as KopiboardApp).engine
            val result = withContext(Dispatchers.IO) {
                when {
                    item == null -> SendResult.Empty
                    isImage -> ImageUtil.toPng(this@SendClipboardActivity, uri!!)?.let { engine.sendImage(it) } ?: SendResult.Empty
                    else -> engine.sendText(text)
                }
            }
            finishWith(engine, result)
        }
    }
}

/** "Share → Copy to computer" from any app: text or an image, onto the computer's clipboard. */
class ShareActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        SyncService.start(this)
        val engine = (application as KopiboardApp).engine
        val type = intent.type.orEmpty()
        lifecycleScope.launch {
            val result = withContext(Dispatchers.IO) {
                when {
                    intent.action != Intent.ACTION_SEND -> SendResult.Empty
                    type.startsWith("text/") -> engine.sendText(intent.getStringExtra(Intent.EXTRA_TEXT))
                    type.startsWith("image/") -> {
                        val uri = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java)
                        uri?.let { ImageUtil.toPng(this@ShareActivity, it) }?.let { engine.sendImage(it) } ?: SendResult.Empty
                    }
                    else -> SendResult.Empty
                }
            }
            finishWith(engine, result)
        }
    }
}

/** "Send file to computer" in the share sheet: any file type, one or many. */
class FileShareActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val engine = (application as KopiboardApp).engine
        val uris = when (intent.action) {
            Intent.ACTION_SEND -> listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
            Intent.ACTION_SEND_MULTIPLE ->
                IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
            else -> emptyList()
        }
        val msg = when {
            !engine.isPaired -> SendResult.NotPaired.message
            uris.isEmpty() -> "Nothing to send"
            else -> {
                SyncService.sendFiles(this, uris)
                if (uris.size == 1) "Sending to your computer…" else "Sending ${uris.size} files to your computer…"
            }
        }
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
        finish()
    }
}

/** If the clip was queued because the service was just starting, give it a moment to connect. */
private suspend fun ComponentActivity.finishWith(engine: Engine, result: SendResult) {
    var shown = result
    if (result == SendResult.Queued) {
        for (i in 0 until 20) {
            delay(200)
            if (engine.pendingCount() == 0) {
                shown = SendResult.Sent
                break
            }
        }
    }
    Toast.makeText(this, shown.message, Toast.LENGTH_SHORT).show()
    finish()
}

object ImageUtil {
    /** Decode any image the user copied or shared and re-encode as PNG (what the desktop expects). */
    fun toPng(ctx: Context, uri: Uri, maxBytes: Int = 7_500_000): ByteArray? = try {
        var bmp = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ctx.contentResolver, uri)) { decoder, _, _ ->
            decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        }
        var out: ByteArray
        while (true) {
            val bos = ByteArrayOutputStream()
            bmp.compress(Bitmap.CompressFormat.PNG, 100, bos)
            out = bos.toByteArray()
            if (out.size <= maxBytes || bmp.width < 400) break
            bmp = Bitmap.createScaledBitmap(bmp, (bmp.width * 0.7).toInt(), (bmp.height * 0.7).toInt(), true)
        }
        out
    } catch (e: Exception) {
        null
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val engine = (context.applicationContext as KopiboardApp).engine
        if (engine.isPaired && engine.prefs.syncEnabled) SyncService.start(context)
    }
}
