package org.lightninggoats.shield

import android.app.Activity
import android.app.AlertDialog
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.graphics.Color
import android.graphics.Typeface
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.view.Gravity
import android.view.KeyEvent
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject

class MainActivity : Activity(), SurfaceHolder.Callback {
    private val idleLabel = "  G1  •  TV ONLY  "
    private lateinit var screen: SurfaceView
    private lateinit var browserHost: BrowserHost
    private lateinit var signature: LinearLayout
    private lateinit var sourceLabel: TextView
    private lateinit var status: TextView
    private lateinit var panel: LinearLayout
    private lateinit var settings: TextView
    private lateinit var start: Button
    private lateinit var stop: Button
    private lateinit var preview: Button
    private lateinit var sound: Button
    private lateinit var profileAction: Button
    private lateinit var live: Button
    private lateinit var hold: Button
    private lateinit var unlink: Button
    private lateinit var extra: LinearLayout
    private lateinit var relay: RelayPanel
    private lateinit var vault: ProfileVault
    private var foreground = false
    private var broadcasting = false
    private var cameraInUse: LabConfig? = null
    private val handler = Handler(Looper.getMainLooper())
    private var program: Program? = null
    private var lastStats = Stats()
    private var control: Control? = null
    private var managed = false
    private var fixtureControl = false
    private var supervisedUpload = false
    private var wifiHint: WifiManager.WifiLock? = null
    private var watchingWifi = false
    private val wifiObserver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            // Timing only. Never request scans, fetch results or inspect networks.
            if (watchingWifi && intent.action == WifiManager.SCAN_RESULTS_AVAILABLE_ACTION) {
                lastStats.put("wifiScanSignalNs", System.nanoTime())
                lastStats.increment("wifiScanSignals")
            }
        }
    }
    private var attached = true
    private var ending = false
    private val tick = object : Runnable {
        override fun run() {
            if (program != null && panel.isShown) presentStatus()
            handler.postDelayed(this, 1000)
        }
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()

    private fun textView(value: String, size: Float, color: Int = Color.WHITE) = TextView(this).apply {
        text = value
        textSize = size
        setTextColor(color)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        vault = ProfileVault(noBackupFilesDir, "camera")
        relay = RelayPanel(this, { foreground && program == null && !ending && !fixtureControl }, { message ->
            refreshProfile()
            if (message != null) status.text = message
        }, ::startConfirmed)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.rgb(8, 24, 29)) }
        screen = SurfaceView(this)
        // A fixed 1080p surface avoids allocating a 4K TV framebuffer.
        screen.holder.setFixedSize(WIDTH, HEIGHT)
        screen.holder.addCallback(this)
        root.addView(screen, FrameLayout.LayoutParams(-1, -1, Gravity.CENTER))
        // This signature is in the Android window only. The receiver scans every frame for it.
        browserHost = BrowserHost(this)
        root.addView(browserHost, FrameLayout.LayoutParams(WIDTH, HEIGHT))
        signature = LinearLayout(this)
        repeat(4) { n ->
            val block = View(this)
            block.setBackgroundColor(if (n % 2 == 0) Color.MAGENTA else Color.CYAN)
            signature.addView(block, LinearLayout.LayoutParams(dp(32), dp(32)))
        }
        sourceLabel = textView(idleLabel, 15f).apply {
            setBackgroundColor(Color.rgb(8, 24, 29))
            gravity = Gravity.CENTER
        }
        signature.addView(sourceLabel, LinearLayout.LayoutParams(-2, dp(32)))
        root.addView(signature, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.START))
        panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(36), dp(12), dp(36), dp(22))
            setBackgroundColor(Color.argb(242, 8, 24, 29))
        }
        panel.addView(textView("Lightning Goats   /   Studio", 22f, Color.rgb(255, 197, 78)).apply {
            typeface = Typeface.DEFAULT_BOLD
        })
        status = textView("Idle   •   Fixture preview   •   Publishing off", 15f)
        panel.addView(status)
        settings = textView("Program   1080p30  ·  AVC 3 Mbps  ·  AAC stereo 44.1 kHz\nLocal audio and preview controls affect this TV only.", 16f)
        settings.visibility = View.GONE
        panel.addView(settings)
        val buttons = LinearLayout(this)
        fun button(label: String, row: LinearLayout = buttons, onClick: () -> Unit): Button {
            val widget = Button(this).apply {
                text = label
                textSize = 14f
                isAllCaps = false
                setOnClickListener { onClick() }
            }
            row.addView(widget, LinearLayout.LayoutParams(0, dp(58), 1f))
            return widget
        }
        start = button("Start preview") { manualPreview() }
        live = button("Go live…") { if (vault.exists) relay.review() }
        stop = button("Stop") { end() }
        preview = button("Detach preview") { setPreview(!attached) }
        sound = button("Unmute TV") { setMute(program?.muted?.get() != true) }
        button("Settings") { showSettings(settings.visibility != View.VISIBLE) }
        profileAction = button("Save camera") { confirmProfile() }
        panel.addView(buttons)
        extra = LinearLayout(this).apply { visibility = View.GONE }
        hold = button("Hold broadcasts", extra) { toggleHold() }
        unlink = button("Forget relay", extra) { relay.forget() }
        button("Close settings", extra) { showSettings(false); if (program == null) start.requestFocus() else stop.requestFocus() }
        panel.addView(extra)
        root.addView(panel, FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM))
        setContentView(root)
        refreshProfile()
        start.requestFocus()
        handler.post(tick)
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) {
            control = Control(::command) {
                relay.disconnect()
                if (managed) end()
                if (fixtureControl) {
                    fixtureControl = false
                    refreshProfile()
                }
            }.also { it.start() }
        }
    }

    private fun refreshProfile() {
        val saved = vault.exists && !fixtureControl
        start.text = if (saved) "Camera preview" else "Test preview"
        val idle = program == null
        start.isEnabled = idle && !relay.busy
        stop.isEnabled = !idle
        preview.visibility = if (!idle) View.VISIBLE else View.GONE
        sound.visibility = if (!idle) View.VISIBLE else View.GONE
        stop.visibility = if (!idle) View.VISIBLE else View.GONE
        stop.text = if (broadcasting) "Stop broadcast" else "Stop"
        live.visibility = if (saved && relay.paired && idle) View.VISIBLE else View.GONE
        live.isEnabled = !relay.held && !relay.busy
        hold.text = if (relay.held) "Release hold" else "Hold broadcasts"
        hold.isEnabled = !fixtureControl && !managed
        unlink.visibility = if (idle && relay.paired && !fixtureControl) View.VISIBLE else View.GONE
        unlink.isEnabled = !relay.busy
        val canSave = cameraInUse != null && managed && !ending
        profileAction.visibility = if (canSave || (saved && program == null)) View.VISIBLE else View.GONE
        profileAction.isEnabled = !relay.busy
        profileAction.text = when {
            !canSave -> "Forget camera"
            saved -> "Update camera"
            else -> "Save camera"
        }
        if (program == null) {
            signature.visibility = if (saved) View.GONE else View.VISIBLE
            val mode = if (relay.held) "On hold" else if (relay.paired) "Relay paired" else "Relay unpaired"
            status.text = if (saved) "Camera ready   •   1080p + HTML   •   " + mode + "   •   Off air"
                          else "No camera saved   •   Private test   •   Off air"
        }
        if (settings.isShown) presentStatus()
    }

    private fun presentStatus() {
        if (program != null) {
            sound.text = if (program?.muted?.get() == false) "Mute TV" else "Unmute TV"
            status.text = if (ending) "Stopping…" else lastStats.label() +
                if (broadcasting) "\n" + lastStats.routeLabel() else ""
        }
        if (settings.visibility == View.VISIBLE) {
            val pairing = if (relay.paired) "Relay paired" else "Pair relay from the laptop"
            val mode = if (relay.held) "Broadcasts held" else "Manual start only"
            settings.text = getString(R.string.operator_settings,
                if (program != null) lastStats.diagnostics() else pairing + "   •   " + mode)
        }
    }

    private fun toggleHold() {
        if (fixtureControl || managed) return
        val value = !relay.held
        val saved = relay.setHold(value)
        if (value && broadcasting) end()
        refreshProfile()
        if (!saved) status.setText(R.string.hold_failed)
    }

    private fun savedPreview(): LabConfig {
        val plain = vault.read()
        return try { StationProfile.preview(plain) } finally { plain.fill(0) }
    }

    private fun startConfirmed(plan: RelayPlan) {
        if (!foreground || program != null || relay.held || fixtureControl) return
        try {
            check(begin(LabConfig.confirmed(savedPreview(), plan), false))
        } catch (_: Exception) {
            status.setText(R.string.broadcast_unavailable)
        }
    }

    private fun manualPreview() {
        if (program != null || relay.busy) return
        if (fixtureControl || !vault.exists) {
            begin(LabConfig(JSONObject()), false)
            return
        }
        try {
            begin(savedPreview(), false)
        } catch (_: Exception) {
            status.setText(R.string.camera_unavailable)
        }
    }

    private fun confirmProfile() {
        val current = cameraInUse
        if (current != null && !managed || current == null && (program != null || !vault.exists)) return
        val dialog = AlertDialog.Builder(this).apply {
            if (current != null) {
                setTitle("Remember this camera on the Shield?")
                setMessage("Save the camera login and overlay address in encrypted, app-only storage. " +
                    "The remote can then start a private camera preview without the laptop. Publishing stays off.")
            } else {
                setTitle("Forget the camera on this Shield?")
                setMessage("Remove the saved camera login and overlay address from this app. " +
                    "The laptop profile and camera are unchanged.")
            }
            setNegativeButton("Cancel", null)
            setPositiveButton(if (current != null) "Save on this TV" else "Forget") { _, _ ->
                if (cameraInUse === current) {
                    try {
                        if (current != null) {
                            val plain = StationProfile.serialize(current)
                            try { vault.write(plain) } finally { plain.fill(0) }
                        } else vault.clear()
                        refreshProfile()
                        android.widget.Toast.makeText(this@MainActivity,
                            if (current != null) "Camera saved" else "Camera forgotten",
                            android.widget.Toast.LENGTH_SHORT).show()
                    } catch (_: Exception) {
                        android.widget.Toast.makeText(this@MainActivity, "Could not update encrypted profile",
                            android.widget.Toast.LENGTH_LONG).show()
                    }
                }
            }
        }.create()
        dialog.show()
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE).requestFocus()
    }

    private fun requestWifiHint(config: LabConfig) {
        if (config.camera.isLoopbackAddress && config.sink.isLoopbackAddress) return
        try {
            val network = getSystemService(ConnectivityManager::class.java)
            val active = network.getNetworkCapabilities(network.activeNetwork)
            if (active?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) != true) return
            watchingWifi = runCatching {
                registerReceiver(wifiObserver, IntentFilter(WifiManager.SCAN_RESULTS_AVAILABLE_ACTION))
            }.isSuccess
            lastStats.put("wifiObserver", watchingWifi)
            val manager = applicationContext.getSystemService(WifiManager::class.java)
            val lock = manager.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "LightningGoats:G1")
            lock.setReferenceCounted(false)
            lock.acquire()
            wifiHint = lock
            // isHeld confirms the request. The radio may not support the hint.
            lastStats.put("wifiHintHeld", lock.isHeld)
        } catch (_: RuntimeException) {
            lastStats.put("wifiHintHeld", false)
        }
    }

    private fun releaseWifiHint() {
        if (watchingWifi) {
            val removed = runCatching { unregisterReceiver(wifiObserver) }.isSuccess
            watchingWifi = !removed
            lastStats.put("wifiObserverRemoved", removed)
        }
        val lock = wifiHint ?: return
        val released = runCatching {
            if (lock.isHeld) lock.release()
            !lock.isHeld
        }.getOrDefault(false)
        if (released) wifiHint = null
        lastStats.put("wifiHintReleased", released)
    }

    private fun begin(config: LabConfig, byHost: Boolean): Boolean {
        if (program != null || ending || relay.busy || !foreground) return false
        if (config.broadcast && (byHost || relay.held || fixtureControl)) return false
        releaseWifiHint()
        if (wifiHint != null || watchingWifi) return false
        managed = byHost
        broadcasting = config.broadcast
        supervisedUpload = byHost && config.fixture && config.publish && !config.preview && config.maxSeconds <= 700
        val engine = Program(config, noBackupFilesDir, browserHost) { finished ->
            runOnUiThread {
                if (finished === program) {
                    releaseWifiHint()
                    if (supervisedUpload) stopService(Intent(this, FixtureTransfer::class.java))
                    supervisedUpload = false
                    preview.isEnabled = true
                    sound.isEnabled = true
                    program = null
                    cameraInUse = null
                    managed = false
                    broadcasting = false
                    ending = false
                    start.isEnabled = true
                    screen.keepScreenOn = false
                    sourceLabel.text = idleLabel
                    signature.visibility = View.VISIBLE
                    panel.visibility = View.VISIBLE
                    refreshProfile()
                    if (lastStats.hasError()) status.text = lastStats.label(stopped = true)
                    start.requestFocus()
                }
            }
        }
        program = engine
        cameraInUse = config.takeIf { !it.fixture && it.overlay != null }
        refreshProfile()
        lastStats = engine.stats
        requestWifiHint(config)
        signature.visibility = if (config.overlay == null) View.VISIBLE else View.GONE
        sourceLabel.text = if (config.fixture) "  G1  •  TV ONLY  •  Test pattern  "
                           else "  G1  •  TV ONLY  •  Camera  "
        setPreview(config.preview)
        setMute(true)
        start.isEnabled = false
        showSettings(false)
        presentStatus()
        stop.requestFocus()
        panel.visibility = if (attached && !broadcasting) View.GONE else View.VISIBLE
        if (supervisedUpload) {
            try {
                FixtureTransfer.launch(this, engine)
                // Protect the matched encode-only measurement when the TV
                // wakes. The operator can still stop the test at any point.
                preview.isEnabled = false
                sound.isEnabled = false
            } catch (_: Exception) {
                releaseWifiHint()
                supervisedUpload = false
                program = null
                managed = false
                broadcasting = false
                refreshProfile()
                sourceLabel.text = idleLabel
                start.isEnabled = true
                return false
            }
        } else engine.start()
        return true
    }

    private fun end() {
        val current = program ?: return
        ending = true
        current.stop()
    }

    private fun setPreview(enabled: Boolean) {
        if (enabled && supervisedUpload) return
        attached = enabled
        screen.keepScreenOn = enabled && program != null
        if (!enabled) program?.attach(null)
        screen.visibility = if (enabled) View.VISIBLE else View.INVISIBLE
        if (enabled && screen.holder.surface.isValid) program?.attach(screen.holder.surface)
        preview.text = if (enabled) "Detach preview" else "Attach preview"
        if (!enabled) panel.visibility = View.VISIBLE
    }

    private fun setMute(mute: Boolean) {
        program?.muted?.set(mute)
        sound.text = if (mute) "Unmute TV" else "Mute TV"
    }

    private fun showSettings(visible: Boolean) {
        panel.visibility = View.VISIBLE
        settings.visibility = if (visible) View.VISIBLE else View.GONE
        extra.visibility = settings.visibility
        presentStatus()
    }

    private fun command(request: JSONObject): JSONObject {
        val ok = JSONObject().put("ok", true)
        return try { when (request.getString("cmd")) {
            "probe" -> Capabilities.report(this).put("ok", true)
            "testControls" -> {
                if (program != null || relay.busy) return ok.put("ok", false)
                fixtureControl = true
                refreshProfile()
                start.requestFocus()
                ok
            }
            "pairRelay" -> ok.put("ok", relay.pair(request, false))
            "pairTest" -> ok.put("ok", relay.pair(request, true))
            "testPreflight" -> ok.put("ok", relay.testPreflight())
            "start" -> ok.put("ok", begin(relay.diagnostic(request), true))
            "status" -> lastStats.sample().apply {
                put("ok", true)
                put("running", program != null)
                put("cameraSaved", vault.exists)
                put("broadcasting", broadcasting)
                put("managed", managed)
                relay.status(this)
                put("preview", attached && screen.holder.surface.isValid)
                put("muted", program?.muted?.get() ?: true)
                put("settingsVisible", panel.isShown && settings.isShown)
                put("thermal", runCatching { getSystemService(PowerManager::class.java)!!.currentThermalStatus }
                    .getOrNull() ?: JSONObject.NULL)
            }
            "stop" -> ok.also { if (managed) end() }
            "discardFixture" -> {
                val file = java.io.File(noBackupFilesDir, "smoke.mp4")
                ok.put("ok", program == null && (!file.exists() || file.delete()))
            }
            "preview" -> ok.also { if (managed) setPreview(request.getBoolean("enabled")) }
            "mute" -> ok.also { if (managed) setMute(request.getBoolean("enabled")) }
            "settings" -> ok.also { if (managed) showSettings(request.getBoolean("enabled")) }
            "slow" -> ok.also { if (managed) program?.slow(request.getLong("ms")) }
            "dismiss" -> ok.also { if (managed && attached) panel.visibility = View.GONE }
            else -> ok.put("ok", false)
        } } catch (error: Exception) {
            // Report only our error class and source location for the debug
            // harness. Never return a request, exception message or stack.
            lastStats.put("controlError", error.javaClass.simpleName)
            val location = error.stackTrace.firstOrNull { it.className.startsWith("org.lightninggoats.shield.") }
            if (location != null) lastStats.put("controlLocation", location.fileName + ":" + location.lineNumber)
            ok.put("ok", false)
        }
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (panel.visibility != View.VISIBLE && keyCode in listOf(KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER)) {
            presentStatus()
            panel.visibility = View.VISIBLE
            stop.requestFocus()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && settings.visibility == View.VISIBLE) {
            showSettings(false)
            if (program == null) start.requestFocus() else stop.requestFocus()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && program != null) {
            if (attached) panel.visibility = View.GONE
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun surfaceCreated(holder: SurfaceHolder) { if (attached) program?.attach(holder.surface) }
    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        if (attached) program?.attach(holder.surface)
    }
    override fun surfaceDestroyed(holder: SurfaceHolder) { program?.attach(null) }
    override fun onStart() {
        super.onStart()
        foreground = true
    }
    override fun onStop() {
        foreground = false
        relay.cancel()
        relay.disconnect()
        releaseWifiHint()
        program?.stats?.increment("activityStops")
        if (!supervisedUpload) end()
        super.onStop()
    }
    override fun onDestroy() {
        releaseWifiHint()
        end()
        handler.removeCallbacks(tick)
        control?.close()
        super.onDestroy()
    }
}
