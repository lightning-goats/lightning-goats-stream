package org.lightninggoats.shield

import android.app.Activity
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.graphics.Color
import android.graphics.Typeface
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
    private lateinit var screen: SurfaceView
    private lateinit var status: TextView
    private lateinit var panel: LinearLayout
    private lateinit var settings: TextView
    private lateinit var start: Button
    private lateinit var stop: Button
    private lateinit var preview: Button
    private lateinit var sound: Button
    private val handler = Handler(Looper.getMainLooper())
    private var program: Program? = null
    private var lastStats = Stats()
    private var control: Control? = null
    private var managed = false
    private var supervisedUpload = false
    private var attached = true
    private var ending = false
    private val tick = object : Runnable {
        override fun run() {
            if (program != null) status.text = lastStats.label()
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
        val root = FrameLayout(this).apply { setBackgroundColor(Color.rgb(8, 24, 29)) }
        screen = SurfaceView(this)
        // Lighter TV buffer only. The shared program and encoder stay at 1080p.
        screen.holder.setFixedSize(1280, 720)
        screen.holder.addCallback(this)
        root.addView(screen, FrameLayout.LayoutParams(-1, -1, Gravity.CENTER))
        // This signature is in the Android window only. The receiver scans every frame for it.
        val signature = LinearLayout(this)
        repeat(4) { n ->
            val block = View(this)
            block.setBackgroundColor(if (n % 2 == 0) Color.MAGENTA else Color.CYAN)
            signature.addView(block, LinearLayout.LayoutParams(dp(32), dp(32)))
        }
        signature.addView(textView("  G1  •  TV ONLY  ", 15f).apply {
            setBackgroundColor(Color.rgb(8, 24, 29))
            gravity = Gravity.CENTER
        }, LinearLayout.LayoutParams(-2, dp(32)))
        root.addView(signature, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.START))
        panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(36), dp(12), dp(36), dp(22))
            setBackgroundColor(Color.argb(242, 8, 24, 29))
        }
        panel.addView(textView("Lightning Goats   /   Private lab", 22f, Color.rgb(255, 197, 78)).apply {
            typeface = Typeface.DEFAULT_BOLD
        })
        status = textView("Idle   •   Fixture preview   •   Publishing off", 15f)
        panel.addView(status)
        settings = textView("Program   1080p30  ·  AVC 3 Mbps  ·  AAC stereo 44.1 kHz\nLocal audio and preview controls affect this TV only.", 16f)
        settings.visibility = View.GONE
        panel.addView(settings)
        val buttons = LinearLayout(this)
        fun button(label: String, onClick: () -> Unit): Button {
            val widget = Button(this).apply {
                text = label
                textSize = 14f
                isAllCaps = false
                setOnClickListener { onClick() }
            }
            buttons.addView(widget, LinearLayout.LayoutParams(0, dp(58), 1f))
            return widget
        }
        start = button("Start preview") { begin(LabConfig(JSONObject()), false) }
        stop = button("Stop") { end() }
        preview = button("Detach preview") { setPreview(!attached) }
        sound = button("Unmute TV") { setMute(program?.muted?.get() != true) }
        button("Settings") { showSettings(settings.visibility != View.VISIBLE) }
        panel.addView(buttons)
        root.addView(panel, FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM))
        setContentView(root)
        start.requestFocus()
        handler.post(tick)
        if (applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0) {
            control = Control(::command) { if (managed) end() }.also { it.start() }
        }
    }

    private fun begin(config: LabConfig, byHost: Boolean): Boolean {
        if (program != null || ending) return false
        managed = byHost
        supervisedUpload = byHost && config.fixture && config.publish && !config.preview && config.maxSeconds <= 700
        val engine = Program(config, noBackupFilesDir) { finished ->
            runOnUiThread {
                if (finished === program) {
                    if (supervisedUpload) stopService(Intent(this, FixtureTransfer::class.java))
                    supervisedUpload = false
                    program = null
                    managed = false
                    ending = false
                    start.isEnabled = true
                    screen.keepScreenOn = false
                    panel.visibility = View.VISIBLE
                    status.text = lastStats.label(stopped = true)
                    start.requestFocus()
                }
            }
        }
        program = engine
        lastStats = engine.stats
        setPreview(config.preview)
        setMute(true)
        start.isEnabled = false
        stop.requestFocus()
        settings.visibility = View.GONE
        panel.visibility = if (attached) View.GONE else View.VISIBLE
        if (supervisedUpload) {
            try {
                FixtureTransfer.launch(this, engine)
            } catch (_: Exception) {
                supervisedUpload = false
                program = null
                managed = false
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
    }

    private fun command(request: JSONObject): JSONObject {
        val ok = JSONObject().put("ok", true)
        return when (request.getString("cmd")) {
            "probe" -> Capabilities.report(this).put("ok", true)
            "start" -> ok.put("ok", begin(LabConfig(request), true))
            "status" -> lastStats.sample().apply {
                put("ok", true)
                put("running", program != null)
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
        }
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (panel.visibility != View.VISIBLE && keyCode in listOf(KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER)) {
            panel.visibility = View.VISIBLE
            stop.requestFocus()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && program != null) {
            if (settings.visibility == View.VISIBLE) showSettings(false)
            else if (attached) panel.visibility = View.GONE
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun surfaceCreated(holder: SurfaceHolder) { if (attached) program?.attach(holder.surface) }
    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        if (attached) program?.attach(holder.surface)
    }
    override fun surfaceDestroyed(holder: SurfaceHolder) { program?.attach(null) }
    override fun onStop() {
        program?.stats?.increment("activityStops")
        if (!supervisedUpload) end()
        super.onStop()
    }
    override fun onDestroy() {
        end()
        handler.removeCallbacks(tick)
        control?.close()
        super.onDestroy()
    }
}
