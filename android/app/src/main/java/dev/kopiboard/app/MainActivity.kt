package dev.kopiboard.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.StatusBarManager
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.Icon
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.format.DateUtils
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import dev.kopiboard.core.PairingCode

class MainActivity : ComponentActivity() {
    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    private val engine get() = (application as KopiboardApp).engine

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        setContent { KopiboardTheme { MainScreen(engine) } }
    }

    override fun onResume() {
        super.onResume()
        if (engine.isPaired && engine.prefs.syncEnabled) SyncService.start(this)
    }
}

@Composable
private fun KopiboardTheme(content: @Composable () -> Unit) {
    val ctx = LocalContext.current
    val dark = isSystemInDarkTheme()
    val scheme = when {
        Build.VERSION.SDK_INT >= 31 && dark -> dynamicDarkColorScheme(ctx)
        Build.VERSION.SDK_INT >= 31 -> dynamicLightColorScheme(ctx)
        dark -> darkColorScheme()
        else -> lightColorScheme()
    }
    MaterialTheme(colorScheme = scheme, content = content)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MainScreen(engine: Engine) {
    val ctx = LocalContext.current
    var paired by remember { mutableStateOf(engine.isPaired) }
    val status by engine.status.collectAsState()
    val recent by engine.recent.collectAsState()

    Scaffold(topBar = { TopAppBar(title = { Text("kopiboard") }) }) { padding ->
        LazyColumn(
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = padding.calculateTopPadding() + 8.dp, bottom = 32.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (!paired) {
                item {
                    PairCard { code ->
                        engine.prefs.pair(code.relayUrl, code.key, code.hosts)
                        paired = true
                        SyncService.start(ctx)
                    }
                }
            } else {
                item { StatusCard(engine, status) }
                item { HowToCard() }
                item { Text("Recent", style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp)) }
                if (recent.isEmpty()) {
                    item { Text("Nothing yet. Copy something on your computer.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
                items(recent, key = { it.id }) { clip ->
                    ClipRow(clip) {
                        if (clip.kind == "file") {
                            FileShare.open(ctx, clip)
                        } else {
                            engine.copyToClipboard(clip)
                            Toast.makeText(ctx, "Copied", Toast.LENGTH_SHORT).show()
                        }
                    }
                }
                item { SettingsCard(engine) { engine.unpair(); SyncService.stop(ctx); paired = false } }
            }
        }
    }
}

@Composable
private fun PairCard(onPaired: (PairingCode) -> Unit) {
    val ctx = LocalContext.current
    var code by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }

    fun tryPair(raw: String?) {
        try {
            onPaired(PairingCode.decode(raw ?: ""))
        } catch (e: IllegalArgumentException) {
            error = e.message
        }
    }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Pair with your computer", style = MaterialTheme.typography.titleLarge)
            Text("On your Mac or PC, open the kopiboard window (kopiboard app) → Devices → Show QR code.")
            Text("Then scan it here, or paste the code below. (Terminal: kopiboard pair-code)",
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Button(onClick = {
                val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
                GmsBarcodeScanning.getClient(ctx, options).startScan()
                    .addOnSuccessListener { tryPair(it.rawValue) }
                    .addOnFailureListener { error = "Scanner unavailable: ${it.message}. Paste the code instead." }
            }, modifier = Modifier.fillMaxWidth()) { Text("Scan QR code") }
            OutlinedTextField(
                value = code, onValueChange = { code = it; error = null },
                label = { Text("kopiboard1:…") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    val clip = ctx.getSystemService(ClipboardManager::class.java).primaryClip
                    code = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(ctx)?.toString()?.trim().orEmpty()
                }) { Text("Paste") }
                Button(onClick = { tryPair(code) }, enabled = code.isNotBlank()) { Text("Pair") }
            }
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            Text(
                "The code contains your group's encryption key. It never goes through the relay.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun StatusCard(engine: Engine, s: SyncStatus) {
    val ctx = LocalContext.current
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        when {
                            s.nearby.isNotEmpty() -> "Connected to ${s.nearby.joinToString()}"
                            s.relay == "connected" -> "Connected via relay"
                            s.running -> "Looking for your computer…"
                            else -> "Sync is off"
                        },
                        style = MaterialTheme.typography.titleMedium,
                    )
                    val relayLine = if (engine.prefs.relayUrl == null || engine.prefs.nearbyOnly) "Relay: not used" else "Relay: ${s.relay}"
                    Text("Nearby: ${if (s.nearby.isEmpty()) "none on this Wi-Fi" else "direct"} · $relayLine",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Switch(checked = s.running, onCheckedChange = { on -> if (on) SyncService.start(ctx) else SyncService.stop(ctx) })
            }
            Button(onClick = {
                ctx.startActivity(Intent(ctx, SendClipboardActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }, modifier = Modifier.fillMaxWidth()) { Text("Send my clipboard to computer") }
            if (s.running && s.nearby.isEmpty() && s.relay != "connected") {
                var msg by remember { mutableStateOf<String?>(null) }
                var pasted by remember { mutableStateOf("") }
                // Same group: just learn the computer's current address. Different group: join it.
                fun applyCode(raw: String): String = try {
                    val code = PairingCode.decode(raw.trim())
                    if (engine.prefs.groupKey?.contentEquals(code.key) == true) {
                        engine.prefs.hintPeers = (code.hosts + engine.prefs.hintPeers).take(8).toSet()
                        "Updated the computer's address. Connecting…"
                    } else {
                        engine.prefs.pair(code.relayUrl, code.key, code.hosts)
                        "Joined the new group. Connecting…"
                    }.also { SyncService.restart(ctx) }
                } catch (e: IllegalArgumentException) {
                    e.message ?: "That isn't a kopiboard code"
                }
                Text("Can't find it? Your computer's address may have changed. Open its kopiboard window → Devices → Show QR code, and scan it again.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedButton(onClick = {
                    val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
                    GmsBarcodeScanning.getClient(ctx, options).startScan()
                        .addOnSuccessListener { res -> msg = applyCode(res.rawValue ?: "") }
                        .addOnFailureListener {
                            msg = "The scanner didn't open (${it.message}). Update Google Play services, or paste the code below."
                            Toast.makeText(ctx, "Scanner unavailable: paste the code instead", Toast.LENGTH_LONG).show()
                        }
                }, modifier = Modifier.fillMaxWidth()) { Text("Scan QR again") }
                Text("Or paste the code (Devices → Show QR code → Copy code on the computer):",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(pasted, { pasted = it }, label = { Text("kopiboard1:…") }, singleLine = true,
                        modifier = Modifier.weight(1f))
                    TextButton(onClick = { msg = applyCode(pasted); if (msg?.endsWith("Connecting…") == true) pasted = "" },
                        enabled = pasted.isNotBlank()) { Text("Use") }
                }
                msg?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
            }
        }
    }
}

@Composable
private fun HowToCard() {
    val ctx = LocalContext.current
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("How it works", style = MaterialTheme.typography.titleMedium)
            Text("• Computer → phone: automatic. Copy on your Mac, paste here.")
            Text("• Phone → computer: tap the \"Send clip\" Quick Settings tile, the notification button, or Share → Copy to computer.")
            Text("• Files, either way: Share → Send file to computer from any app. On the computer, drop files on the kopiboard window. Same Wi-Fi only.")
            Text(
                "Android doesn't let any app read your clipboard in the background, so this direction needs one tap.",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (Build.VERSION.SDK_INT >= 33) {
                TextButton(onClick = { requestTile(ctx) }) { Text("Add the Quick Settings tile") }
            }
        }
    }
}

@SuppressLint("NewApi")
private fun requestTile(ctx: Context) {
    val sbm = ctx.getSystemService(StatusBarManager::class.java)
    sbm.requestAddTileService(
        ComponentName(ctx, ClipTileService::class.java),
        ctx.getString(R.string.tile_label),
        Icon.createWithResource(ctx, R.drawable.ic_stat_clip),
        ctx.mainExecutor,
    ) { }
}

@Composable
private fun ClipRow(clip: Clip, onClick: () -> Unit) {
    Column(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(vertical = 6.dp)) {
        Row {
            Text(
                (if (clip.outgoing) "↑ " else "↓ ") + clip.source,
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary,
            )
            Spacer(Modifier.width(8.dp))
            Text(
                DateUtils.getRelativeTimeSpanString(clip.ts).toString(),
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            when (clip.kind) {
                "image" -> "Image"
                "file" -> "📄 ${clip.text}" + if (clip.outgoing) "" else "  ·  in Downloads/kopiboard"
                else -> clip.text
            },
            maxLines = 3, overflow = TextOverflow.Ellipsis, fontFamily = if (clip.kind == "text") FontFamily.Monospace else null,
        )
        HorizontalDivider(Modifier.padding(top = 6.dp))
    }
}

@Composable
private fun SettingsCard(engine: Engine, onUnpair: () -> Unit) {
    val ctx = LocalContext.current
    var nearbyOnly by remember { mutableStateOf(engine.prefs.nearbyOnly) }
    var autoCopy by remember { mutableStateOf(engine.prefs.autoCopy) }
    var peer by remember { mutableStateOf("") }
    var peers by remember { mutableStateOf(engine.prefs.staticPeers) }
    val pm = ctx.getSystemService(PowerManager::class.java)
    var unrestricted by remember { mutableStateOf(pm.isIgnoringBatteryOptimizations(ctx.packageName)) }

    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Settings", style = MaterialTheme.typography.titleMedium)
            SettingSwitch("Copy incoming clips automatically", autoCopy) { autoCopy = it; engine.prefs.autoCopy = it }
            if (engine.prefs.relayUrl != null) {
                SettingSwitch("Nearby only (don't use the relay)", nearbyOnly) {
                    nearbyOnly = it; engine.prefs.nearbyOnly = it; SyncService.restart(ctx)
                }
            }
            Text("Computer not found automatically? (office Wi-Fi, VPN, Tailscale)", style = MaterialTheme.typography.bodySmall)
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(peer, { peer = it }, label = { Text("IP, e.g. 192.168.1.20") }, singleLine = true, modifier = Modifier.weight(1f))
                TextButton(onClick = {
                    if (peer.isNotBlank()) {
                        peers = peers + peer.trim(); engine.prefs.staticPeers = peers; peer = ""; SyncService.restart(ctx)
                    }
                }) { Text("Add") }
            }
            peers.forEach { p ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(p, Modifier.weight(1f), fontFamily = FontFamily.Monospace)
                    TextButton(onClick = { peers = peers - p; engine.prefs.staticPeers = peers }) { Text("Remove") }
                }
            }
            if (!unrestricted) {
                OutlinedButton(onClick = {
                    @SuppressLint("BatteryLife")
                    val i = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${ctx.packageName}"))
                    ctx.startActivity(i)
                    unrestricted = true
                }, modifier = Modifier.fillMaxWidth()) { Text("Keep syncing in the background (battery)") }
                Text(
                    "Samsung phones close background apps aggressively. Also set Settings → Apps → kopiboard → Battery → Unrestricted.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            TextButton(onClick = onUnpair) { Text("Unpair this phone", color = MaterialTheme.colorScheme.error) }
        }
    }
}

@Composable
private fun SettingSwitch(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onChange)
    }
}
