package dev.kopiboard.app

import android.content.Context
import android.content.SharedPreferences
import android.util.Base64
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import dev.kopiboard.core.Crypto
import org.json.JSONArray
import org.json.JSONObject

/** Settings and the group key, stored with Keystore-backed encryption. */
class Prefs(context: Context) {
    private val sp: SharedPreferences = open(context)

    private fun open(ctx: Context): SharedPreferences {
        fun create(): SharedPreferences {
            val master = MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build()
            return EncryptedSharedPreferences.create(
                ctx, FILE, master,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        }
        return try {
            create()
        } catch (e: Exception) {
            // Keystore key lost (e.g. data restored onto another device): start clean, re-pair.
            ctx.deleteSharedPreferences(FILE)
            create()
        }
    }

    val deviceId: String
        get() = sp.getString("device_id", null) ?: Crypto.tokenHex(6).also { sp.edit().putString("device_id", it).apply() }

    var groupKey: ByteArray?
        get() = sp.getString("group_key", null)?.let { Base64.decode(it, Base64.NO_WRAP) }
        set(v) = sp.edit().putString("group_key", v?.let { Base64.encodeToString(it, Base64.NO_WRAP) }).apply()

    var relayUrl: String?
        get() = sp.getString("relay_url", null)?.takeIf { it.isNotBlank() }
        set(v) = sp.edit().putString("relay_url", v).apply()

    var nearbyOnly: Boolean
        get() = sp.getBoolean("nearby_only", false)
        set(v) = sp.edit().putBoolean("nearby_only", v).apply()

    var syncEnabled: Boolean
        get() = sp.getBoolean("sync_enabled", true)
        set(v) = sp.edit().putBoolean("sync_enabled", v).apply()

    var autoCopy: Boolean
        get() = sp.getBoolean("auto_copy", true)
        set(v) = sp.edit().putBoolean("auto_copy", v).apply()

    var applyWindowSeconds: Int
        get() = sp.getInt("apply_window", 120)
        set(v) = sp.edit().putInt("apply_window", v).apply()

    var staticPeers: Set<String>
        get() = sp.getStringSet("static_peers", emptySet()) ?: emptySet()
        set(v) = sp.edit().putStringSet("static_peers", v).apply()

    /** Addresses learned automatically (from the pairing QR or past successful connections). */
    var hintPeers: Set<String>
        get() = sp.getStringSet("hint_peers", emptySet()) ?: emptySet()
        set(v) = sp.edit().putStringSet("hint_peers", v).apply()

    fun rememberPeer(addr: String) {
        val cur = hintPeers
        if (addr in cur) return
        hintPeers = (listOf(addr) + cur).take(8).toSet()
    }

    var lastSeq: Long
        get() = sp.getLong("last_seq", 0)
        set(v) = sp.edit().putLong("last_seq", v).apply()

    fun pair(relay: String, key: ByteArray, hosts: List<String> = emptyList()) {
        sp.edit()
            .putStringSet("hint_peers", hosts.take(8).toSet())
            .putString("group_key", Base64.encodeToString(key, Base64.NO_WRAP))
            .putString("relay_url", relay)
            .putLong("last_seq", 0)
            .putBoolean("sync_enabled", true)
            .apply()
    }

    fun unpair() {
        sp.edit().remove("group_key").remove("relay_url").remove("hint_peers").remove("last_seq").remove("recent").apply()
    }

    fun loadRecent(): List<Clip> = try {
        val arr = JSONArray(sp.getString("recent", "[]"))
        (0 until arr.length()).map { i ->
            val o = arr.getJSONObject(i)
            Clip(o.getString("id"), o.getString("kind"), o.optString("text"), o.optString("image").ifEmpty { null },
                o.optString("source"), o.optLong("ts"), o.optBoolean("out"))
        }
    } catch (e: Exception) {
        emptyList()
    }

    fun saveRecent(items: List<Clip>) {
        val arr = JSONArray()
        items.take(MAX_RECENT).forEach {
            arr.put(JSONObject().put("id", it.id).put("kind", it.kind).put("text", it.text.take(4000))
                .put("image", it.imagePath ?: "").put("source", it.source).put("ts", it.ts).put("out", it.outgoing))
        }
        sp.edit().putString("recent", arr.toString()).apply()
    }

    companion object {
        private const val FILE = "kopiboard_secure"
        const val MAX_RECENT = 50
    }
}
