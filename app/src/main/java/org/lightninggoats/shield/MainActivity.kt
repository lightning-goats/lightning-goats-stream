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
    private lateinit var standby: LinearLayout
    private lateinit var badge: TextView
    private lateinit var exit: Button
    private lateinit var options: Button
    private val design by lazy { TvDesign(this) }
    private lateinit var start: Button
    private lateinit var stop: Button
    private lateinit var preview: Button
    private lateinit var sound: Button
    private lateinit var profileAction: Button
    private lateinit var live: Button
    private lateinit var routeButton: Button
    private lateinit var bitrate: Button
    private lateinit var updateBreak: Button
    private lateinit var hold: Button
    private lateinit var unlink: Button
    private lateinit var extra: LinearLayout
    private lateinit var relay: RelayPanel
    private lateinit var vault: ProfileVault
    private var foreground = false
    private var broadcasting = false
    private var exiting = false
    private var exitDialog: AlertDialog? = null
    private var lastPause = false
    private var cameraInUse: LabConfig? = null
    private val handler = Handler(Looper.getMainLooper())
    private var program: Program? = null
    private var lastStats = Stats()
    private var control: Control? = null
    private var managed = false
    private var fixtureControl = false
    private var transfer: BroadcastTransfer.Session? = null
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
    private var displayOff = false
    private var attached = true
    private var ending = false
    private val tick = object : Runnable {
        override fun run() {
            val current = program
            if (current != null && current.paused != lastPause && !ending) {
                if (current.paused) {
                    releaseTransfer()
                    if (!foreground) end()
                }
                syncStreamControls()
                if (current.paused) panel.visibility = View.VISIBLE
                focusAction()
            }
            if (current != null && foreground) {
                val off = screen.display?.state == android.view.Display.STATE_OFF ||
                    !getSystemService(PowerManager::class.java).isInteractive
                if (off != displayOff) {
                    displayOff = off
                    refreshSurface()
                    if (off && attached) current.stats.increment("headlessTransitions")
                }
            }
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
        relay = RelayPanel(this, { foreground && program == null && !ending && !exiting && !fixtureControl },
            ::canReview, { message ->
            refreshProfile()
            if (message != null) status.text = message
            if (!relay.busy && panel.isShown) focusAction()
        }, ::startConfirmed)
        val root = FrameLayout(this).apply { setBackgroundColor(design.ink) }
        screen = SurfaceView(this)
        // A fixed 1080p surface avoids allocating a 4K TV framebuffer.
        screen.holder.setFixedSize(WIDTH, HEIGHT)
        screen.holder.addCallback(this)
        root.addView(screen, FrameLayout.LayoutParams(-1, -1, Gravity.CENTER))
        // This signature is in the Android window only. The receiver scans every frame for it.
        browserHost = BrowserHost(this)
        root.addView(browserHost, FrameLayout.LayoutParams(WIDTH, HEIGHT))
        standby = design.standby()
        root.addView(standby, FrameLayout.LayoutParams(-1, -1))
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
            setPadding(dp(34), dp(14), dp(34), dp(22))
            setBackgroundColor(Color.argb(248, 15, 21, 32))
        }
        val heading = LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(5), 0, dp(5), 0)
        }
        heading.addView(design.logo(), dp(33), dp(34))
        badge = textView("", 14f, design.orange).apply {
            typeface = Typeface.DEFAULT_BOLD
            letterSpacing = .08f
            setPadding(dp(11), 0, dp(16), 0)
        }
        heading.addView(badge)
        status = textView("", 14f, design.white).apply { gravity = Gravity.END }
        heading.addView(status, LinearLayout.LayoutParams(0, -2, 1f))
        panel.addView(heading)
        settings = textView("", 14f, design.soft).apply { setPadding(dp(5), dp(8), dp(5), dp(4)) }
        settings.visibility = View.GONE
        panel.addView(settings)
        val buttons = LinearLayout(this)
        fun button(label: String, row: LinearLayout = buttons, onClick: () -> Unit) =
            design.action(label, row, onClick)
        start = button("Start preview") { manualPreview() }
        live = button("Go live…") { streamAction() }
        stop = button("Stop") { end() }
        preview = button("Detach preview") { setPreview(!attached) }
        sound = button("Unmute TV") { setMute(program?.muted?.get() != true) }
        options = button("Settings") { showSettings(settings.visibility != View.VISIBLE) }
        exit = button("Exit") { requestExit() }
        panel.addView(buttons)
        extra = LinearLayout(this).apply { visibility = View.GONE }
        routeButton = button("Use direct", extra) { relay.chooseRoute() }
        bitrate = button("Bitrate", extra) { relay.chooseRate() }
        updateBreak = button("Update break", extra) { confirmBreak() }
        hold = button("Hold broadcasts", extra) { toggleHold() }
        profileAction = button("Save camera", extra) { confirmProfile() }
        unlink = button("Forget relay", extra) { relay.forget() }
        button("Close settings", extra) { showSettings(false); focusAction() }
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
        val paused = program?.paused == true
        val lab = program?.testGrant != null
        val transmitting = broadcasting || lab && program?.streaming == true
        standby.visibility = if (idle) View.VISIBLE else View.GONE
        start.visibility = if (idle) View.VISIBLE else View.GONE
        badge.setText(when {
            ending -> R.string.stopping
            paused -> R.string.stream_paused
            lab -> R.string.test_output
            broadcasting -> R.string.broadcast
            relay.held -> R.string.stream_hold
            !idle -> R.string.preview_only
            else -> R.string.off_air
        })
        badge.setTextColor(if (broadcasting) Color.rgb(255, 116, 99) else design.orange)
        start.isEnabled = idle && !relay.busy
        stop.isEnabled = !idle && !ending
        preview.visibility = if (!idle) View.VISIBLE else View.GONE
        sound.visibility = if (!idle) View.VISIBLE else View.GONE
        stop.visibility = if (!idle) View.VISIBLE else View.GONE
        stop.text = if (transmitting) "Stop broadcast" else "Stop preview"
        live.text = when {
            transmitting -> "Pause streaming"
            paused -> "Resume…"
            lab -> "Start test…"
            else -> "Go live…"
        }
        val canBroadcast = saved && relay.paired && !managed && (idle || cameraInUse != null)
        live.visibility = if (canBroadcast || lab) View.VISIBLE else View.GONE
        live.isEnabled = (lab || !relay.held) && !relay.busy && !ending
        routeButton.visibility = if (idle && relay.hasDirect && !fixtureControl) View.VISIBLE else View.GONE
        routeButton.isEnabled = !relay.busy && transfer == null && (!relay.held || relay.direct)
        routeButton.setText(if (relay.direct) R.string.use_home else R.string.use_direct)
        bitrate.text = getString(R.string.video_bitrate, relay.videoRate.label)
        bitrate.isEnabled = idle && !relay.busy && !fixtureControl && transfer == null
        hold.text = if (relay.held) "Release hold" else "Hold broadcasts"
        hold.isEnabled = !fixtureControl && !managed
        unlink.visibility = if (idle && relay.paired && !fixtureControl) View.VISIBLE else View.GONE
        unlink.isEnabled = !relay.busy
        val canSave = cameraInUse != null && managed && !ending && !lab
        profileAction.visibility = if (canSave || (saved && program == null)) View.VISIBLE else View.GONE
        profileAction.isEnabled = !relay.busy
        profileAction.text = when {
            !canSave -> "Forget camera"
            saved -> "Update camera"
            else -> "Save camera"
        }
        if (program == null) {
            signature.visibility = View.GONE
            val mode = if (relay.held) "On hold" else if (relay.paired) relay.pathLabel else "Relay unpaired"
            status.text = if (saved) "Camera ready   •   1080p + HTML   •   ${relay.videoRate.label}   •   " + mode + "   •   Off air"
                          else "No camera saved   •   Private test   •   Off air"
        }
        if (settings.isShown || !idle) presentStatus()
    }

    private fun presentStatus() {
        updateBreak.visibility = if (broadcasting && !ending && program?.canBreak == true)
            View.VISIBLE else View.GONE
        if (program != null) {
            val soundLabel = if (program?.muted?.get() == false) "Mute TV" else "Unmute TV"
            val summary = if (ending) "Stopping…" else lastStats.label() +
                if (broadcasting) "\n" + lastStats.routeLabel() else ""
            if (!soundLabel.contentEquals(sound.text)) sound.text = soundLabel
            if (!summary.contentEquals(status.text)) status.text = summary
        }
        if (settings.visibility == View.VISIBLE) {
            val pairing = if (relay.paired) relay.pathLabel else "On the laptop, run tools/shield-poc pair-relay"
            val mode = if (relay.held) "Broadcasts held" else "Manual start only"
            settings.text = getString(R.string.operator_settings,
                if (program != null) lastStats.diagnostics() else pairing + "   •   " + mode, relay.videoRate.label)
        }
    }

    private fun toggleHold() {
        if (fixtureControl || managed) return
        val value = !relay.held
        val saved = relay.setHold(value)
        if (value && broadcasting) pauseStream()
        refreshProfile()
        if (!saved) status.setText(R.string.hold_failed)
    }

    private fun savedPreview(): LabConfig {
        val plain = vault.read()
        return try { StationProfile.preview(plain, relay.videoRate) } finally { plain.fill(0) }
    }

    private fun startConfirmed(plan: RelayPlan) {
        if (!canReview(plan.lab) || transfer != null) return
        lateinit var session: BroadcastTransfer.Session
        session = BroadcastTransfer.Session(plan.lab, {
            check(transfer === session && plan.current && canReview(plan.lab))
            startUpload(plan)
        }, {
            if (transfer === session) {
                val active = session.active
                releaseTransfer()
                if (active) end()
                status.setText(R.string.broadcast_unavailable)
            }
        })
        transfer = session
        try {
            session.launch(this)
        } catch (_: RuntimeException) {
            releaseTransfer()
            status.setText(R.string.broadcast_unavailable)
        }
    }

    private fun releaseTransfer() {
        transfer?.release(this)
        transfer = null
    }

    private fun startUpload(plan: RelayPlan) {
        try {
            val current = program
            if (current != null) {
                current.resume(plan)
                syncStreamControls()
                focusAction()
            } else {
                check(!plan.lab && begin(LabConfig.confirmed(savedPreview(), plan), false))
            }
        } catch (_: Exception) {
            releaseTransfer()
            status.setText(R.string.broadcast_unavailable)
        }
    }

    private fun canReview(lab: Boolean): Boolean {
        if (!foreground || ending || exiting || fixtureControl || exitDialog != null) return false
        val current = program
        if (lab) return managed && current?.testGrant != null && !current.streaming && current.hasSound
        if (managed || relay.held || !vault.exists || !relay.paired) return false
        return current == null || (cameraInUse != null && !current.streaming && current.hasSound)
    }

    private fun syncStreamControls() {
        broadcasting = program?.broadcast == true
        lastPause = program?.paused == true
        refreshProfile()
    }

    private fun focusAction() {
        when {
            program == null -> start
            (program?.streaming == true || program?.paused == true) && live.isEnabled -> live
            else -> stop
        }.requestFocus()
    }

    private fun confirmBreak() {
        val current = program ?: return
        if (!broadcasting || !current.canBreak || exitDialog != null) return
        val box = AlertDialog.Builder(this)
            .setTitle("Keep the broadcast open for an update?")
            .setMessage("Viewers will see a reconnecting screen for up to 60 seconds. " +
                "Resume or start broadcasting again before it expires. Closing the app during the break leaves the screen on air until timeout. Provider charges may continue.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Start update break") { _, _ ->
                if (program === current && !ending && broadcasting) pauseStream(update = true)
            }
            .setOnDismissListener { exitDialog = null }
            .create()
        exitDialog = box
        box.show()
        box.getButton(AlertDialog.BUTTON_NEGATIVE).requestFocus()
    }

    private fun pauseStream(update: Boolean = false) {
        if (program?.pause(update) != true) return
        releaseTransfer()
        if (!attached) setPreview(true)
        showSettings(false)
        syncStreamControls()
        focusAction()
    }

    private fun streamAction() {
        if (ending || exiting || relay.busy) return
        if (program?.streaming == true) pauseStream() else relay.review(program?.testGrant, program?.paused == true)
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
        if (program != null || ending || exiting || relay.busy || !foreground) return false
        if (config.broadcast && (byHost || relay.held || fixtureControl)) return false
        releaseWifiHint()
        if (wifiHint != null || watchingWifi) return false
        managed = byHost
        broadcasting = config.broadcast
        lastPause = false
        supervisedUpload = byHost && config.fixture && config.publish && !config.preview && config.maxSeconds <= 700
        val engine = Program(config, noBackupFilesDir, browserHost,
            interactive = !byHost && !config.fixture && config.overlay != null) { finished ->
            runOnUiThread {
                if (finished === program) {
                    releaseTransfer()
                    releaseWifiHint()
                    if (supervisedUpload) stopService(Intent(this, FixtureTransfer::class.java))
                    supervisedUpload = false
                    preview.isEnabled = true
                    sound.isEnabled = true
                    program = null
                    cameraInUse = null
                    managed = false
                    broadcasting = false
                    lastPause = false
                    ending = false
                    start.isEnabled = true
                    screen.keepScreenOn = false
                    sourceLabel.text = idleLabel
                    signature.visibility = View.VISIBLE
                    panel.visibility = View.VISIBLE
                    settings.visibility = View.GONE
                    extra.visibility = View.GONE
                    relay.cancel()
                    refreshProfile()
                    if (lastStats.hasError()) status.text = lastStats.label(stopped = true)
                    start.requestFocus()
                    if (exiting && !isFinishing && !isDestroyed) finishAndRemoveTask()
                }
            }
        }
        program = engine
        cameraInUse = config.takeIf { !it.fixture && it.overlay != null }
        lastStats = engine.stats
        refreshProfile()
        requestWifiHint(config)
        signature.visibility = if (config.overlay == null) View.VISIBLE else View.GONE
        sourceLabel.text = if (config.fixture) "  G1  •  TV ONLY  •  Test pattern  "
                           else "  G1  •  TV ONLY  •  Camera  "
        setPreview(config.preview)
        setMute(true)
        start.isEnabled = false
        showSettings(false)
        presentStatus()
        focusAction()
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
        releaseTransfer()
        val current = program ?: return
        ending = true
        relay.cancel()
        current.stop()
        refreshProfile()
    }

    private fun leave() {
        if (exiting) return
        exiting = true
        relay.cancel()
        if (program == null) finishAndRemoveTask() else {
            panel.visibility = View.VISIBLE
            end()
        }
    }

    private fun requestExit() {
        if (exitDialog != null || exiting) return
        if (program?.streaming != true && !broadcasting) {
            leave()
            return
        }
        val box = AlertDialog.Builder(this)
            .setTitle("Stop streaming and exit?")
            .setMessage("This closes the stream and the camera. Choose Pause streaming to keep watching on this TV.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Stop and exit") { _, _ -> leave() }
            .setOnDismissListener { exitDialog = null }
            .create()
        exitDialog = box
        box.show()
        box.getButton(AlertDialog.BUTTON_NEGATIVE).requestFocus()
    }

    private fun setPreview(enabled: Boolean) {
        if (enabled && supervisedUpload) return
        attached = enabled
        screen.keepScreenOn = enabled && program != null
        screen.visibility = if (enabled) View.VISIBLE else View.INVISIBLE
        refreshSurface()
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

    // Shell diagnostics remain read-only on release builds. Never dump the view tree.
    override fun dump(prefix: String, fd: java.io.FileDescriptor?, writer: java.io.PrintWriter,
                      args: Array<out String>?) {
        writer.println("${prefix}LG running=${program != null} streaming=${program?.streaming == true} " +
            "paused=${program?.paused == true} paired=${relay.paired} cameraSaved=${vault.exists} " +
            "preview=${previewWanted(foreground, attached, displayOff) && screen.holder.surface.isValid}")
        writer.println("${prefix}LG " + lastStats.mediaCounters())
    }

    private fun command(request: JSONObject): JSONObject {
        val ok = JSONObject().put("ok", true)
        return try { when (request.getString("cmd")) {
            "probe" -> Capabilities.report(this).put("ok", true)
            "launcher" -> design.launcher()
            "testControls" -> {
                if (program != null || relay.busy) return ok.put("ok", false)
                fixtureControl = true
                refreshProfile()
                start.requestFocus()
                ok
            }
            "uploadCheck" -> {
                check(hasWindowFocus() && transfer == null)
                relay.uploadCheck(request.getBoolean("direct"), request.getInt("kbps"), request.getBoolean("paced"))
                ok
            }
            "pairRelay" -> ok.put("ok", relay.pair(request, false))
            "pairTest" -> ok.put("ok", relay.pair(request, true))
            "testPreflight" -> ok.put("ok", relay.testPreflight())
            "start" -> ok.put("ok", begin(relay.diagnostic(request), true))
            "status" -> lastStats.sample().apply {
                put("ok", true)
                put("transferActive", transfer?.active == true)
                put("foreground", foreground)
                put("running", program != null)
                put("cameraSaved", vault.exists)
                put("broadcasting", broadcasting)
                put("streaming", program?.streaming == true)
                put("paused", program?.paused == true)
                put("exiting", exiting)
                put("exitVisible", exitDialog?.isShowing == true)
                put("panelVisible", panel.isShown)
                put("focus", when (currentFocus) {
                    start -> "preview"
                    stop -> "stop"
                    live -> "stream"
                    preview -> "surface"
                    sound -> "sound"
                    options -> "settings"
                    bitrate -> "bitrate"
                    routeButton -> "route"
                    hold -> "hold"
                    exit -> "exit"
                    else -> "other"
                })
                put("managed", managed)
                relay.status(this)
                put("preview", previewWanted(foreground, attached, displayOff) && screen.holder.surface.isValid)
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
        if (keyCode in listOf(KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_MEDIA_PAUSE,
                KeyEvent.KEYCODE_MEDIA_PLAY) && program != null) {
            if (event.repeatCount == 0) {
                if (program?.streaming == true && keyCode != KeyEvent.KEYCODE_MEDIA_PLAY) pauseStream()
                else if (program?.paused == true && keyCode != KeyEvent.KEYCODE_MEDIA_PAUSE) {
                    showSettings(false)
                    streamAction()
                }
            }
            return true
        }
        if (panel.visibility != View.VISIBLE && keyCode in listOf(KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER)) {
            presentStatus()
            panel.visibility = View.VISIBLE
            focusAction()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            if (event.repeatCount == 0) when {
                relay.busy -> relay.cancel()
                settings.visibility == View.VISIBLE -> { showSettings(false); focusAction() }
                program != null && panel.isShown && attached -> panel.visibility = View.GONE
                else -> requestExit()
            }
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    private fun refreshSurface() {
        val available = previewWanted(foreground, attached, displayOff) && screen.holder.surface.isValid
        program?.attach(if (available) screen.holder.surface else null)
    }

    override fun surfaceCreated(holder: SurfaceHolder) = refreshSurface()
    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = refreshSurface()
    override fun surfaceDestroyed(holder: SurfaceHolder) { program?.attach(null) }
    override fun onStart() {
        super.onStart()
        foreground = true
        displayOff = screen.display?.state == android.view.Display.STATE_OFF
        refreshSurface()
    }
    override fun onStop() {
        foreground = false
        exitDialog?.dismiss()
        relay.cancel()
        relay.disconnect()
        program?.stats?.increment("activityStops")
        // Home, switching apps, and unconfirmed previews retain stop-on-leave.
        // A sleeping display can detach the preview without ending the upload.
        val sleeping = !getSystemService(PowerManager::class.java).isInteractive
        if (sleeping && transfer?.active == true && program?.streaming == true && !ending) {
            program?.attach(null)
            setMute(true)
            program?.stats?.increment("displaySleeps")
        } else {
            releaseWifiHint()
            if (!supervisedUpload) end()
        }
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
