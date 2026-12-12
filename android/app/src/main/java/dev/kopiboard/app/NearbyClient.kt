package dev.kopiboard.app

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.Handler
import android.os.Looper
import dev.kopiboard.core.Crypto
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.net.Inet4Address
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap

/**
 * Universal-clipboard style direct sync (kopiboard/lan.py protocol).
 *
 * The phone finds your computer with Bonjour/NSD (`_kopiboard._tcp`, TXT g=<group tag>) and dials
 * it directly. It never advertises or listens itself, which keeps it simple and battery-friendly;
 * the desktop accepts the connection. Before any clip flows, both sides prove they hold the group
 * key with a challenge-response MAC, so a stranger on the same Wi-Fi can't connect.
 */
class NearbyClient(
    context: Context,
    private val engine: Engine,
    private val http: OkHttpClient,
) : Transport {
    private data class Peer(val ws: WebSocket, val name: String)

    private val nsd = context.getSystemService(NsdManager::class.java)
    private val handler = Handler(Looper.getMainLooper())
    private val peers = ConcurrentHashMap<String, Peer>()          // device id -> live connection
    private val knownAddrs = ConcurrentHashMap<String, String>()   // "ip:port" -> device id ("" = unknown yet)
    private val dialing = ConcurrentHashMap.newKeySet<String>()
    private val resolveQueue = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private var discovering = false
    @Volatile private var running = false

    override fun isReady() = peers.isNotEmpty()

    override fun send(envelope: String): Boolean {
        var ok = false
        for (p in peers.values) if (p.ws.send(envelope)) ok = true
        return ok
    }

    fun devices(): List<Pair<String, String>> = peers.map { it.key to it.value.name }

    /**
     * File chunks: wait while a peer's outgoing queue is over 4 MB (OkHttp refuses to queue more
     * than 16 MB), so a big file never piles up in memory. Returns how many peers it went to.
     */
    fun sendBlocking(envelope: String): Int {
        var reached = 0
        for (p in peers.values) {
            var waited = 0
            while (p.ws.queueSize() > 4L * 1024 * 1024 && waited < 60_000 && running) {
                Thread.sleep(20); waited += 20
            }
            if (p.ws.send(envelope)) reached++
        }
        return reached
    }

    /** Wait until queued data has been handed to the network (end of a file transfer). */
    fun awaitDrained(timeoutMs: Long = 60_000) {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end && peers.values.any { it.ws.queueSize() > 0 }) Thread.sleep(50)
    }

    fun start() {
        running = true
        startDiscovery()
        handler.post(redial)
    }

    fun stop() {
        running = false
        handler.removeCallbacks(redial)
        stopDiscovery()
        peers.values.forEach { it.ws.close(1000, null) }
        peers.clear()
        publish()
    }

    /** Network changed (e.g. joined home Wi-Fi): rediscover and redial right away. */
    fun kick() {
        if (!running) return
        stopDiscovery()
        startDiscovery()
        handler.removeCallbacks(redial)
        handler.post(redial)
    }

    // ------------------------------------------------------------------ redial
    private val redial = object : Runnable {
        override fun run() {
            if (!running) return
            val targets = engine.prefs.staticPeers.map { if (':' in it) it else "$it:8766" } +
                engine.prefs.hintPeers + knownAddrs.keys
            for (addr in targets.distinct()) {
                val id = knownAddrs[addr]
                if (!id.isNullOrEmpty() && peers.containsKey(id)) continue
                dial(addr)
            }
            handler.postDelayed(this, 15_000)
        }
    }

    // --------------------------------------------------------------- discovery
    private val discoveryListener = object : NsdManager.DiscoveryListener {
        override fun onDiscoveryStarted(serviceType: String) {}
        override fun onDiscoveryStopped(serviceType: String) {}
        override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
            handler.post { discovering = false }
        }
        override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {}
        override fun onServiceFound(info: NsdServiceInfo) {
            handler.post { enqueueResolve(info) }
        }
        override fun onServiceLost(info: NsdServiceInfo) {}
    }

    private fun startDiscovery() {
        if (discovering) return
        try {
            nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discoveryListener)
            discovering = true
        } catch (e: Exception) {
            discovering = false
        }
    }

    private fun stopDiscovery() {
        if (!discovering) return
        try {
            nsd.stopServiceDiscovery(discoveryListener)
        } catch (_: Exception) {
        }
        discovering = false
    }

    private fun enqueueResolve(info: NsdServiceInfo) {
        if (!running) return
        resolveQueue.addLast(info)
        pumpResolve()
    }

    // NsdManager resolves one service at a time; queue the rest.
    @Suppress("DEPRECATION")
    private fun pumpResolve() {
        if (resolving || resolveQueue.isEmpty()) return
        resolving = true
        val info = resolveQueue.removeFirst()
        try {
            nsd.resolveService(info, object : NsdManager.ResolveListener {
                override fun onResolveFailed(si: NsdServiceInfo, errorCode: Int) {
                    handler.post {
                        resolving = false
                        if (errorCode == NsdManager.FAILURE_ALREADY_ACTIVE) {
                            handler.postDelayed({ enqueueResolve(si) }, 500)
                        }
                        pumpResolve()
                    }
                }

                override fun onServiceResolved(si: NsdServiceInfo) {
                    handler.post {
                        resolving = false
                        onResolved(si)
                        pumpResolve()
                    }
                }
            })
        } catch (e: Exception) {
            resolving = false
        }
    }

    private fun onResolved(si: NsdServiceInfo) {
        val key = engine.key() ?: return
        val attrs = si.attributes
        val tag = attrs["g"]?.let { String(it) }
        val peerId = attrs["d"]?.let { String(it) }
        if (tag != Crypto.groupTag(key) || peerId.isNullOrEmpty() || peerId == engine.prefs.deviceId) return
        val host = ipv4Of(si) ?: return
        val addr = "$host:${si.port}"
        knownAddrs[addr] = peerId
        if (!peers.containsKey(peerId)) dial(addr)
    }

    @Suppress("DEPRECATION")
    private fun ipv4Of(si: NsdServiceInfo): String? {
        val addrs: List<InetAddress> = if (Build.VERSION.SDK_INT >= 34) si.hostAddresses else listOfNotNull(si.host)
        return addrs.firstOrNull { it is Inet4Address }?.hostAddress
    }

    // --------------------------------------------------------------- handshake
    private fun dial(addr: String) {
        val key = engine.key() ?: return
        if (!running || !dialing.add(addr)) return
        val authKey = Crypto.lanAuthKey(key)
        val me = engine.prefs.deviceId
        val request = try {
            Request.Builder().url("ws://$addr").build()
        } catch (e: IllegalArgumentException) {
            dialing.remove(addr)
            return
        }

        http.newWebSocket(request, object : WebSocketListener() {
            var state = 0 // 0 = waiting for challenge, 1 = waiting for ok, 2 = authenticated
            var nonceS = ""
            var nonceC = ""
            var serverId = ""

            override fun onMessage(webSocket: WebSocket, text: String) {
                val m = try { JSONObject(text) } catch (e: Exception) {
                    webSocket.close(1002, null); return
                }
                when (state) {
                    0 -> {
                        nonceS = m.optString("nonce")
                        serverId = m.optString("device_id")
                        if (m.optString("t") != "challenge" || serverId.isEmpty() || serverId == me || nonceS.length < 16) {
                            webSocket.close(1000, null); return
                        }
                        nonceC = Crypto.tokenHex(16)
                        webSocket.send(
                            JSONObject().put("t", "auth").put("nonce", nonceC).put("device_id", me)
                                .put("name", engine.deviceName)
                                .put("mac", Crypto.lanMac(authKey, "client", nonceS, nonceC, me)).toString()
                        )
                        state = 1
                    }
                    1 -> {
                        val expected = Crypto.lanMac(authKey, "server", nonceC, nonceS, serverId)
                        val ok = m.optString("t") == "ok" && m.optString("device_id") == serverId &&
                            Crypto.constantTimeEquals(m.optString("mac"), expected)
                        if (!ok) {
                            webSocket.close(4401, "bad proof"); return
                        }
                        state = 2
                        dialing.remove(addr)
                        knownAddrs[addr] = serverId
                        engine.prefs.rememberPeer(addr)  // next time: dial straight away, no discovery needed
                        peers.put(serverId, Peer(webSocket, m.optString("name", "computer")))?.ws?.close(1000, "replaced")
                        publish()
                        engine.flushPending()
                    }
                    else -> when (m.optString("t")) {
                        "msg" -> engine.onEnvelope(m)
                        "ping" -> webSocket.send("{\"t\":\"pong\"}")
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = gone(webSocket)
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = gone(webSocket)

            fun gone(webSocket: WebSocket) {
                dialing.remove(addr)
                if (serverId.isNotEmpty() && peers[serverId]?.ws === webSocket) {
                    peers.remove(serverId)
                    publish()
                }
            }
        })
    }

    private fun publish() {
        engine.updateStatus { it.copy(nearby = peers.values.map { p -> p.name }.sorted()) }
    }

    companion object {
        const val SERVICE_TYPE = "_kopiboard._tcp"
    }
}
