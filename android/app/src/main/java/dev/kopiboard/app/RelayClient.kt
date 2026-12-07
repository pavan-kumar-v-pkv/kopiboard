package dev.kopiboard.app

import android.os.Handler
import android.os.Looper
import dev.kopiboard.core.Crypto
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject

/** Relay transport (relay/server.py protocol): works when the phone and computer are on different networks. */
class RelayClient(private val engine: Engine, private val http: OkHttpClient) : Transport {
    @Volatile private var ws: WebSocket? = null
    @Volatile private var ready = false
    @Volatile private var stopped = true
    private var backoffMs = 1_000L
    private val handler = Handler(Looper.getMainLooper())

    override fun isReady() = ready
    override fun send(envelope: String) = ready && ws?.send(envelope) == true

    fun start() {
        stopped = false
        connect()
    }

    fun stop() {
        stopped = true
        ready = false
        handler.removeCallbacksAndMessages(null)
        ws?.close(1000, null)
        ws = null
        engine.updateStatus { it.copy(relay = "off") }
    }

    /** Called when the network comes back: reconnect now instead of waiting out the backoff. */
    fun kick() {
        if (stopped || ready) return
        handler.removeCallbacksAndMessages(null)
        backoffMs = 1_000L
        connect()
    }

    private fun connect() {
        val url = engine.prefs.relayUrl ?: return
        val key = engine.key() ?: return
        engine.updateStatus { it.copy(relay = "connecting") }
        val request = try {
            Request.Builder().url(url.trimEnd('/') + "/ws").build()
        } catch (e: IllegalArgumentException) {
            engine.updateStatus { it.copy(relay = "bad relay URL") }
            return
        }
        ws = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(
                    JSONObject().put("t", "auth").put("token", Crypto.relayToken(key))
                        .put("since", engine.prefs.lastSeq).toString()
                )
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (webSocket !== ws) return
                val m = try { JSONObject(text) } catch (e: Exception) { return }
                when (m.optString("t")) {
                    "ok" -> {
                        ready = true
                        backoffMs = 1_000L
                        engine.updateStatus { it.copy(relay = "connected") }
                        engine.flushPending()
                    }
                    "msg" -> {
                        engine.onEnvelope(m)
                        saveSeq(m.optLong("seq"))
                    }
                    "ack" -> saveSeq(m.optLong("seq"))
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = dropped(webSocket)
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = dropped(webSocket)
        })
    }

    private fun saveSeq(seq: Long) {
        if (seq > engine.prefs.lastSeq) engine.prefs.lastSeq = seq
    }

    private fun dropped(webSocket: WebSocket) {
        if (webSocket !== ws) return
        ready = false
        if (stopped) return
        engine.updateStatus { it.copy(relay = "reconnecting") }
        handler.postDelayed({ if (!stopped) connect() }, backoffMs)
        backoffMs = (backoffMs * 2).coerceAtMost(60_000L)
    }
}
