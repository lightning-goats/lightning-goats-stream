package org.lightninggoats.shield

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.PorterDuff
import android.graphics.SurfaceTexture
import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.os.Handler
import android.os.Looper
import android.view.Surface
import android.view.View
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.JsResult
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.widget.FrameLayout
import org.json.JSONArray
import java.io.Closeable
import java.util.concurrent.atomic.AtomicBoolean

/** Supply WebView with a real window and layout, without drawing a third
 * layer on the TV. Only the program's GL pass displays the browser. */
internal class BrowserHost(context: Context) : FrameLayout(context) {
    init {
        isFocusable = false
        descendantFocusability = FOCUS_BLOCK_DESCENDANTS
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
    }
    override fun dispatchDraw(canvas: Canvas) = Unit
}

/** The UI thread draws the transparent document directly into an Android
 * Surface. The GL owner samples its newest OES image without screen capture,
 * per-frame bitmaps, GPU readback or waiting for JavaScript. */
internal class HtmlLayer(
    private val host: BrowserHost, private val origin: OverlayOrigin, private val stats: Stats,
    private val checkCodes: Boolean, frameHandler: Handler
) : Closeable {
    val textureId = texture(GL_TEXTURE_EXTERNAL_OES, false)
    val transform = FloatArray(16)
    private val main = Handler(Looper.getMainLooper())
    private val arrived = AtomicBoolean()
    private val source = SurfaceTexture(textureId).apply {
        setDefaultBufferSize(WIDTH, HEIGHT)
        // Only signal readiness here. A busy WebView must not hold up the
        // notification for a buffer already posted to the compositor.
        setOnFrameAvailableListener({ arrived.set(true) }, frameHandler)
    }
    private val output = Surface(source)
    private var browser: WebView? = null
    @Volatile private var paintedAt = 0L
    private var latched = 0L
    private val health = PageHealth()
    private val pending = AtomicBoolean()
    @Volatile private var attached = false
    @Volatile private var closed = false
    private var reloadDelay = 2000L
    private var lastProof = 0L

    init {
        main.post(::open)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun open() {
        if (closed) return
        try {
            health.open(System.nanoTime())
            WebView.setWebContentsDebuggingEnabled(false)
            // This browser's visible consumer is the encoder. A window
            // visibility change only affects the separate TV preview. Keep
            // animation callbacks active until the layer is explicitly closed.
            val page = object : WebView(host.context) {
                override fun onWindowVisibilityChanged(visibility: Int) {
                    super.onWindowVisibilityChanged(if (closed) visibility else VISIBLE)
                }
            }
            browser = page
            page.isFocusable = false
            page.isClickable = false
            page.setBackgroundColor(Color.TRANSPARENT)
            page.isVerticalScrollBarEnabled = false
            page.isHorizontalScrollBarEnabled = false
            page.overScrollMode = View.OVER_SCROLL_NEVER
            page.setInitialScale(100)
            page.settings.apply {
                javaScriptEnabled = true
                javaScriptCanOpenWindowsAutomatically = false
                allowFileAccess = false
                allowContentAccess = false
                domStorageEnabled = false
                setGeolocationEnabled(false)
                setSupportMultipleWindows(false)
                setSupportZoom(false)
                useWideViewPort = true
                cacheMode = WebSettings.LOAD_NO_CACHE
                mediaPlaybackRequiresUserGesture = true
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            }
            CookieManager.getInstance().setAcceptThirdPartyCookies(page, false)
            page.webViewClient = object : OverlayClient(origin, stats) {
                override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                    if (view === browser) restart("renderer")
                    return true
                }
            }
            page.webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(message: ConsoleMessage): Boolean {
                    if (message.messageLevel() == ConsoleMessage.MessageLevel.ERROR) stats.increment("overlayScriptErrors")
                    return true
                }
                override fun onJsAlert(view: WebView, url: String, message: String, result: JsResult): Boolean {
                    result.cancel()
                    return true
                }
            }
            host.addView(page, FrameLayout.LayoutParams(WIDTH, HEIGHT))
            page.loadUrl(origin.page)
            main.postDelayed(::inspect, 300)
            attached = true
        } catch (_: RuntimeException) {
            restart("browser")
        }
    }

    private fun inspect() {
        val page = browser ?: return
        if (closed) return
        if (health.expired(System.nanoTime())) {
            restart("timeout")
            return
        }
        // No page text, personal data or network identifiers in status.
        page.evaluateJavascript(STATE) { result ->
            if (closed || page !== browser) return@evaluateJavascript
            val state = result.toIntOrNull() ?: 0
            stats.put("overlayDocument", state and 1 != 0)
            stats.put("overlayQr", state and 2 != 0)
            stats.put("overlaySynchronized", state and 7 == 7)
            stats.put("overlayCashu", state and 8 != 0)
            stats.put("overlayViewport1080", state and 16 != 0)
            val healthy = System.nanoTime()
            health.report(state and 7 == 7, healthy)
            if (state and 7 == 7) {
                reloadDelay = 2000
                if (checkCodes && (lastProof == 0L || healthy - lastProof >= 30_000_000_000L)) {
                    lastProof = healthy
                    page.evaluateJavascript(OverlayProof.MODULES) proof@{ raw ->
                        if (closed || page !== browser) return@proof
                        val grids = runCatching { JSONArray(raw) }.getOrNull() ?: return@proof
                        stats.put("lightningDigest", OverlayProof.digest(grids.optString(0), true))
                        stats.put("cashuDigest", OverlayProof.digest(grids.optString(1), false))
                    }
                }
            }
        }
        main.postDelayed(::inspect, 1000)
    }

    private fun paint() {
        val page = browser
        if (closed || page == null || !page.isAttachedToWindow || page.width != WIDTH || page.height != HEIGHT) {
            pending.set(false)
            return
        }
        try {
            val before = System.nanoTime()
            paintedAt = before
            val canvas = output.lockHardwareCanvas()
            try {
                canvas.drawColor(Color.TRANSPARENT, PorterDuff.Mode.CLEAR)
                page.draw(canvas)
            } finally {
                output.unlockCanvasAndPost(canvas)
            }
            stats.increment("overlayPaints")
            stats.maximum("overlayPaintMaxMs", ((System.nanoTime() - before) / 1_000_000).toInt())
        } catch (_: Exception) {
            pending.set(false)
            restart("paint")
        }
    }

    private val paintNext = Runnable { paint() }

    fun latch(allowDisplay: Boolean): Boolean {
        if (arrived.getAndSet(false)) {
            source.updateTexImage()
            source.getTransformMatrix(transform)
            latched = paintedAt
            pending.set(false)
            stats.increment("overlayLatches")
        } else if (latched != 0L) {
            stats.increment("overlayRepeats")
        }
        // Request one fresh browser frame for the next program slot. A delayed
        // UI thread never queues old page states or blocks the GL thread.
        if (!closed && attached && pending.compareAndSet(false, true)) {
            if (!main.post(paintNext)) pending.set(false)
        }
        val now = System.nanoTime()
        val shown = allowDisplay && health.visible(now, latched)
        if (shown) stats.increment("htmlFrames")
        return shown
    }

    private fun dispose() {
        attached = false
        main.removeCallbacksAndMessages(null)
        pending.set(false)
        health.report(false, System.nanoTime())
        lastProof = 0
        browser?.let {
            host.removeView(it)
            it.destroy()
        }
        browser = null
    }

    private fun restart(stage: String) {
        if (closed) return
        stats.increment("overlayRestarts")
        stats.put("overlayErrorStage", stage)
        stats.put("overlaySynchronized", false)
        dispose()
        main.postDelayed(::open, reloadDelay)
        reloadDelay = minOf(reloadDelay * 2, 30000)
    }

    override fun close() {
        closed = true
        main.post {
            dispose()
            output.release()
            source.release()
        }
    }

    companion object {
        private const val STATE = """(function(){
            const q = id => document.getElementById(id);
            return (q('container') && document.readyState === 'complete' ? 1 : 0)
                | (document.querySelector('#qr-image svg') ? 2 : 0)
                | (q('connection') && q('connection').dataset.state === 'live' ? 4 : 0)
                | (q('cashu-code') && !q('cashu-code').hidden && document.querySelector('#cashu-image svg') ? 8 : 0)
                | (innerWidth === 1920 && innerHeight === 1080 ? 16 : 0);
        })()"""
    }
}
