package org.lightninggoats.shield

import android.graphics.SurfaceTexture
import android.media.MediaCodec
import android.opengl.EGL14.*
import android.opengl.EGLExt
import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.opengl.GLES30.*
import android.os.Handler
import android.os.HandlerThread
import android.view.Surface
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.LockSupport

internal class Program(
    private val config: LabConfig, private val directory: File,
    private val browserHost: BrowserHost, private val interactive: Boolean, private val completed: (Program) -> Unit
) {
    val stats = Stats()
    val muted = AtomicBoolean(true)
    private val running = AtomicBoolean(true)
    private val surface = AtomicReference<Surface?>()
    private val timeline = Timeline(config.playoutLeadUs)
    private val callbacks = AtomicInteger()
    private val started = System.nanoTime()
    @Volatile private var encoder: VideoEncoder? = null
    private val publisher = if (config.publish || interactive || config.relay?.lab == true)
        Delivery(config, stats, timeline) { encoder?.sync() } else null
    val streaming get() = publisher?.relay == true
    val broadcast get() = publisher?.broadcast == true
    val paused get() = publisher?.paused == true
    val testGrant get() = config.relay?.grant?.takeIf { it.identity.laboratory }
    val hasSound get() = publisher?.audioReady == true
    val canBreak get() = publisher?.canBreak == true
    fun pause(update: Boolean = false): Boolean = publisher?.pause(update = update) == true
    fun resume(plan: RelayPlan) {
        check(running.get() && !streaming && receiving)
        check(plan.lab == (testGrant != null))
        requireNotNull(publisher).resume(plan)
    }
    @Volatile private var preview: Preview? = null
    @Volatile private var source: Rtsp? = null
    @Volatile private var stage = "startup"
    @Volatile private var receiving = false
    private val owner = Thread(::run, "G1-GL")
    private val failed = AtomicBoolean()

    fun attach(value: Surface?) = surface.set(value)
    fun slow(milliseconds: Long) { preview?.delayMs = milliseconds.coerceIn(0, 600) }
    fun start() = owner.start()
    fun stop() {
        running.set(false)
        publisher?.cancel()
        source?.close()
        LockSupport.unpark(owner)
    }

    private fun fail(where: String, error: Throwable) {
        if (!running.get() || !failed.compareAndSet(false, true)) return
        stats.put("error", where + "/" + error.javaClass.simpleName)
        if (error is MediaCodec.CodecException) stats.put("codecDiagnostic", error.diagnosticInfo)
        val location = error.stackTrace.firstOrNull { it.className.startsWith("org.lightninggoats.shield.") }
        if (location != null) stats.put("location", "${location.fileName}:${location.lineNumber}")
        stop()
    }

    private fun receive(output: Surface) {
        var attempts = 0
        var initial = true
        val inputBudget = CodecBudget()
        while (running.get()) {
            var decoder: VideoDecoder? = null
            var audio: Audio? = null
            var opened = false
            val timing = InputTiming()
            var count = 0
            lateinit var session: Rtsp
            val recycling = AtomicBoolean()
            fun inputFault(where: String, e: Throwable) {
                if (!running.get() || !recycling.compareAndSet(false, true)) return
                if (inputBudget.allow(System.nanoTime(), publisher?.persistent == true, e.retryCodec())) {
                    // This session owns both input codecs and their shared clock.
                    // Closing its socket unwinds play() and releases them on the RTSP worker.
                    stats.increment("inputCodecResets")
                    session.close()
                } else fail(where, e)
            }
            session = Rtsp(config, timeline, stats, { tracks ->
                val sound = tracks.getOrNull(1)
                if ((config.relay != null || streaming) && sound == null) {
                    if (!initial && publisher?.persistent == true) {
                        stage = "input"
                        throw java.io.IOException("Waiting for camera audio track")
                    }
                    fail("cameraAudioMissing", IllegalStateException())
                    return@Rtsp
                }
                stage = "decoder"
                decoder = VideoDecoder(tracks.first(), config, output, timeline, timing, stats, ::inputFault)
                if (sound != null) {
                    audio = Audio(sound, publisher, timing, stats, muted, timeline, ::inputFault).also { it.start() }
                }
                publisher?.camera(sound != null, initial)
                stats.increment("rtspSessions")
                if (!initial && !streaming) encoder?.sync()
                initial = false
                opened = true
                stage = "input"
            }, { track, packet ->
                if (track.video) {
                    timing.observe(packet.ptsUs, timeline.nowUs())
                    if (count++ % 30 == 0) stats.put("sourceAdjustmentUs", timing.adjustmentUs)
                    decoder!!.input(packet)
                    receiving = true
                    attempts = 0
                } else audio?.input(packet)
            })
            source = session
            try {
                if (running.get()) session.play()
            } catch (e: Exception) {
                if (!running.get()) break
                stats.put("rtspError", e.javaClass.simpleName)
                attempts++
                val recovering = !initial && publisher?.persistent == true
                if (inputBudget.allow(System.nanoTime(), recovering, e.retryCodec())) {
                    stats.increment("inputCodecResets")
                } else if (e is Rtsp.AccessDenied || e is CodecUnavailable || e is MediaCodec.CodecException ||
                    (!opened && stage == "decoder") || (!recovering && attempts >= 6)) {
                    fail(if (opened) "rtspInput" else stage, e)
                } else stats.increment("rtspRetries")
            } finally {
                receiving = false
                session.close()
                decoder?.close()
                audio?.close()
            }
            if (running.get()) LockSupport.parkNanos(CameraRecovery.retryNs(attempts, count > 0))
        }
    }

    private fun run() {
        var egl: EglOwner? = null
        var inputSurface: Surface? = null
        var sourceTexture: SurfaceTexture? = null
        var overlay: HtmlLayer? = null
        var encoded = EGL_NO_SURFACE
        var network: Thread? = null
        val callbackThread = HandlerThread("G1-Frames").apply { start() }
        try {
            android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_DISPLAY)
            stage = "egl"
            egl = EglOwner()
            stats.put("gles", glGetString(GL_VERSION))
            stats.put("playoutLeadUs", timeline.leadUs)
            stats.put("renderer", glGetString(GL_RENDERER))
            stats.put("extensions", eglQueryString(egl.display, EGL_EXTENSIONS))
            val serverWait = LongArray(1)
            glGetInteger64v(GL_MAX_SERVER_WAIT_TIMEOUT, serverWait, 0)
            if (glGetError() == GL_NO_ERROR) stats.put("serverWaitLimitNs", serverWait[0])
            stage = "scene"
            val image = texture(GL_TEXTURE_EXTERNAL_OES, true)
            val frameHandler = Handler(callbackThread.looper)
            val scene: Composition = config.overlay?.let {
                val page = HtmlLayer(browserHost, it, stats, config.checkCodes, frameHandler)
                overlay = page
                HtmlScene(page, config.width * HEIGHT == config.height * WIDTH)
            } ?: Scene(config.fixture)
            stats.put("scene", if (overlay == null) "test" else "html")
            stats.put("broadcast", config.broadcast)
            stats.put("encoderEnabled", config.encode)
            stats.put("startedNs", started)
            // Composition and the encoder always share a 1080p viewport.
            // The preview owns a different EGL context and viewport.
            glViewport(0, 0, WIDTH, HEIGHT)
            val blit = Quad()
            val notice = if (scene is HtmlScene) CameraNotice() else null
            check(glGetError() == GL_NO_ERROR)
            val tv = Preview(egl, surface, stats)
            preview = tv
            // Only the first camera notification wakes the GL owner. Subsequent
            // callbacks must leave the fixed 30 Hz presentation clock alone.
            var firstImage = true
            sourceTexture = SurfaceTexture(image).apply {
                setDefaultBufferSize(config.width, config.height)
                setOnFrameAvailableListener({
                    callbacks.incrementAndGet()
                    if (firstImage) {
                        firstImage = false
                        LockSupport.unpark(owner)
                    }
                }, frameHandler)
            }
            val output = Surface(sourceTexture)
            inputSurface = output
            val adaptive = config.videoRate.takeIf { it.adaptive }?.let { AdaptiveRate(it.ceiling) }
            val encoderBudget = CodecBudget()
            val encoderFault = AtomicBoolean()
            fun enableEncoder() {
                stage = "encoder"
                val file = if (config.localMux) File(directory, "smoke.mp4") else null
                val codec = VideoEncoder(stats, publisher, file, config.videoRate, adaptive) { where, e ->
                    if (encoderBudget.allow(System.nanoTime(), publisher?.persistent == true, e.retryCodec())) {
                        encoderFault.set(true)
                        LockSupport.unpark(owner)
                    } else fail(where, e)
                }
                encoder = codec
                encoded = egl.window(codec.input)
                check(encoded != EGL_NO_SURFACE)
                // The FBO is independent of EGL's default framebuffer. Keep the encoder
                // surface current for the entire run, including TV detach/reattach.
                egl.current(encoded)
                glViewport(0, 0, WIDTH, HEIGHT)
                stats.increment("encoderStarts")
            }
            if (config.encode) enableEncoder()
            stage = "rtsp"
            network = Thread({
                try { receive(output) } catch (e: Exception) { fail("receiver", e) }
            }, "G1-RTSP").apply { start() }
            val matrix = FloatArray(16)
            val aspect = config.width.toFloat() * HEIGHT / (config.height * WIDTH)
            var lastSlot = -1L
            val camera = CameraContinuity()
            var held = false
            var previousStamp = Long.MIN_VALUE
            // Saved TV sessions end on Stop, Exit or camera loss. Only
            // diagnostic runs use the host timer. Delivery enforces timed offers.
            val duration = config.maxSeconds * 1_000_000_000L
            while (running.get() && (interactive || System.nanoTime() - started < duration)) {
                publisher?.checkExpiry()
                val previous = encoder
                val damaged = encoderFault.getAndSet(false)
                if (previous != null && (previous.reconfigure || damaged)) {
                    val priorRate = stats.targetKbps
                    // Keep the GL context, program clock, audio and transport alive.
                    egl.current(egl.pbuffer)
                    eglDestroySurface(egl.display, encoded)
                    encoded = EGL_NO_SURFACE
                    encoder = null
                    previous.close()
                    if (!running.get()) break
                    encoderFault.set(false)
                    try {
                        enableEncoder()
                    } catch (e: CodecUnavailable) {
                        if (adaptive == null || adaptive.target == priorRate ||
                            publisher?.persistent != true || !running.get()) throw e
                        adaptive.rollback(priorRate)
                        stats.increment("rateRollbacks")
                        enableEncoder()
                    }
                    stats.increment(if (damaged) "encoderResets" else "rateRestarts")
                    stage = "input"
                }
                if (publisher?.sending == true && encoder == null) {
                    enableEncoder()
                    stage = "input"
                }
                if (callbacks.get() == 0 && camera.lastImage == 0L) {
                    if (System.nanoTime() - started > 22_000_000_000L) error("No first image")
                    LockSupport.parkNanos(50_000_000L)
                    continue
                }
                val epoch = timeline.originNs
                if (lastSlot == -1L) stats.put("originNs", epoch)
                waitFor(epoch + timeline.stamp(lastSlot + 1), running)
                if (!running.get()) break
                val wake = System.nanoTime()
                val count = callbacks.getAndSet(0)
                var acquired = wake
                var transformed = wake
                if (count > 0) {
                    sourceTexture.updateTexImage()
                    acquired = System.nanoTime()
                    sourceTexture.getTransformMatrix(matrix)
                    transformed = System.nanoTime()
                    if (count > 1) stats.increment("decimated", (count - 1).toLong())
                    stats.increment("latched")
                }
                // A texture latch can take longer than a slot. Never stamp the newly
                // acquired image with the deadline from before the latch.
                val start = System.nanoTime()
                val slot = maxOf(lastSlot + 1, timeline.slot(start - epoch))
                if (lastSlot >= 0 && slot > lastSlot + 1) stats.increment("missed", slot - lastSlot - 1)
                lastSlot = slot
                if (start - wake > 16_000_000L) stats.trace { "l,$slot,$wake,$start" }
                if (count > 0 && (start - wake > 8_000_000L || slot % 30 == 0L)) {
                    stats.trace { "g,$slot,${acquired - wake},${transformed - acquired},${start - transformed}" }
                }
                val stamp = if (count > 0) sourceTexture.timestamp else previousStamp
                if (streaming && !config.fixture) source?.checkVideo(start, camera.lastImage)
                val mode = camera.frame(start, receiving, count > 0, stamp, streaming && notice != null,
                    publisher?.persistent == true)
                if (mode != CameraContinuity.Mode.LIVE) stats.increment("staleSlots")
                if (mode == CameraContinuity.Mode.STOP) error("Input stalled")
                val slate = mode == CameraContinuity.Mode.SLATE
                val holding = mode == CameraContinuity.Mode.HOLD || slate
                if (holding != held) {
                    held = holding
                    stats.put("cameraHeld", held)
                    if (held) stats.increment("cameraHolds")
                    else if (mode == CameraContinuity.Mode.LIVE) {
                        stats.increment("cameraResumes")
                        encoder?.sync()
                    }
                }
                if (mode == CameraContinuity.Mode.WAIT) continue
                if (held) stats.increment("heldFrames")
                else if (previousStamp == stamp) stats.increment("repeats")
                previousStamp = stamp
                val encoding = encoded != EGL_NO_SURFACE && (config.localMux || publisher?.sending == true)
                // With no TV consumer, render straight into the current encoder
                // surface. Reattach resumes sharing at the next frame boundary.
                val direct = encoding && surface.get() == null
                val frame = if (direct) null else tv.acquire()
                if (frame != null) frame.begin() else glBindFramebuffer(GL_FRAMEBUFFER, 0)
                if (held && scene is HtmlScene) {
                    scene.drawHeld(image, matrix, aspect, slate, notice!!, blit)
                } else scene.draw(image, matrix, slot, aspect)
                if (frame != null) glBindFramebuffer(GL_FRAMEBUFFER, 0)
                if (encoding) {
                    if (frame != null) blit.draw(frame.texture)
                    check(EGLExt.eglPresentationTimeANDROID(egl.display, encoded, timeline.stamp(slot)))
                    check(eglSwapBuffers(egl.display, encoded))
                    if (direct) stats.increment("directRenderFrames")
                }
                if (frame != null) tv.submit(frame, slot)
                stats.increment("rendered")
                stats.trace { "r,$slot,$stamp,$wake,${System.nanoTime()}" }
                if (slot % 150 == 0L) {
                    stats.put("originNs", epoch)
                    check(glGetError() == GL_NO_ERROR)
                }
            }
        } catch (e: Exception) {
            fail(if (stage == "input") "render" else stage, e)
        } finally {
            stop()
            network?.let { LockSupport.unpark(it); it.join(4500) }
            if (network?.isAlive == true) stats.put("inputShutdownStalled", true)
            preview?.close()
            overlay?.close()
            inputSurface?.release()
            sourceTexture?.release()
            callbackThread.quitSafely()
            if (egl != null) {
                egl.clear()
                if (encoded != EGL_NO_SURFACE) eglDestroySurface(egl.display, encoded)
                egl.close()
            }
            encoder?.close()
            publisher?.close()
            stats.put("stopped", true)
            completed(this)
        }
    }
}
