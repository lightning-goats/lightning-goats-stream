package org.lightninggoats.shield

import android.opengl.EGL14.*
import android.opengl.EGLConfig
import android.opengl.EGLContext
import android.opengl.EGLDisplay
import android.opengl.EGLExt
import android.opengl.EGLSurface
import android.opengl.GLES30.*
import android.view.Surface
import java.io.Closeable
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

internal class EglOwner : Closeable {
    val display: EGLDisplay = eglGetDisplay(EGL_DEFAULT_DISPLAY)
    val config: EGLConfig
    val context: EGLContext
    val pbuffer: EGLSurface

    init {
        check(eglInitialize(display, IntArray(1), 0, IntArray(1), 0))
        val configs = arrayOfNulls<EGLConfig>(1)
        val count = IntArray(1)
        val attrs = intArrayOf(EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8,
            EGL_RENDERABLE_TYPE, 0x40, EGL_SURFACE_TYPE, EGL_WINDOW_BIT or EGL_PBUFFER_BIT,
            0x3142, 1, EGL_NONE)
        check(eglChooseConfig(display, attrs, 0, configs, 0, 1, count, 0) && count[0] > 0)
        config = configs[0]!!
        context = createContext(EGL_NO_CONTEXT)
        pbuffer = eglCreatePbufferSurface(display, config,
            intArrayOf(EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE), 0)
        check(eglMakeCurrent(display, pbuffer, pbuffer, context))
    }

    fun createContext(share: EGLContext): EGLContext {
        val result = eglCreateContext(display, config, share,
            intArrayOf(EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE), 0)
        check(result != EGL_NO_CONTEXT)
        return result
    }

    fun window(surface: Surface): EGLSurface =
        eglCreateWindowSurface(display, config, surface, intArrayOf(EGL_NONE), 0)

    fun current(target: EGLSurface) {
        check(eglMakeCurrent(display, target, target, context))
    }

    fun clear() {
        eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT)
    }

    override fun close() {
        clear()
        eglDestroySurface(display, pbuffer)
        eglDestroyContext(display, context)
        eglReleaseThread()
        eglTerminate(display)
    }
}

internal class ProgramFrame {
    val texture = texture(GL_TEXTURE_2D, true)
    val framebuffer: Int
    var slot = 0L
    var ready = 0L
    var offeredNs = 0L

    init {
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, WIDTH, HEIGHT, 0, GL_RGBA, GL_UNSIGNED_BYTE, null)
        val names = IntArray(1)
        glGenFramebuffers(1, names, 0)
        framebuffer = names[0]
        glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, texture, 0)
        check(glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE)
        glBindFramebuffer(GL_FRAMEBUFFER, 0)
    }

    fun begin() {
        // Only unread, superseded frames can retain a producer fence. All
        // new writes run on the original producer context, in issue order.
        if (ready != 0L) {
            glDeleteSync(ready)
            ready = 0L
        }
        glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
    }
}

/** A slow window swap can hold one texture. Only the newest queued frame survives. */
internal class Preview(
    private val egl: EglOwner, private val surface: AtomicReference<Surface?>, private val stats: Stats
) : Closeable {
    private val free = ArrayBlockingQueue<ProgramFrame>(3)
    private val latest = ArrayBlockingQueue<ProgramFrame>(1)
    private val active = AtomicBoolean(true)
    @Volatile var delayMs = 0L
    private val worker = Thread(::displayLoop, "G1-Preview")

    init {
        repeat(3) { free.add(ProgramFrame()) }
        worker.start()
    }

    fun acquire(): ProgramFrame = checkNotNull(free.poll())

    fun submit(frame: ProgramFrame, slot: Long) {
        if (surface.get() == null || !active.get()) {
            free.add(frame)
            return
        }
        frame.slot = slot
        frame.ready = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0)
        check(frame.ready != 0L)
        glFlush()
        latest.poll()?.let {
            stats.increment("previewDropped")
            free.add(it)
        }
        if (BuildConfig.DEBUG) frame.offeredNs = System.nanoTime()
        latest.add(frame)
    }

    // Keep both waits on the TV worker. The encoder's command stream never
    // contains a wait on a second context or on the display surface.
    private fun signalled(sync: Long): Boolean = when (glClientWaitSync(sync, 0, 8_000_000L)) {
        GL_ALREADY_SIGNALED, GL_CONDITION_SATISFIED -> true
        GL_TIMEOUT_EXPIRED -> false
        else -> error("TV fence query failed")
    }

    private fun stage(slot: Long, number: Int, startNs: Long): Long {
        if (!BuildConfig.DEBUG) return 0L
        val now = System.nanoTime()
        val elapsed = now - startNs
        if (elapsed >= 8_000_000 || slot % 30 == 0L) {
            stats.trace { "q,$slot,$number,$elapsed" }
        }
        return now
    }

    private fun displayLoop() {
        val display = egl.display
        var window = EGL_NO_SURFACE
        var context = EGL_NO_CONTEXT
        var attached: Surface? = null
        var blit: Quad? = null
        var letterboxed = false
        val width = IntArray(1)
        val height = IntArray(1)
        val presentation = Presentation(stats)
        try {
            context = egl.createContext(egl.context)
            while (active.get()) {
                val wanted = surface.get()?.takeIf { it.isValid }
                if (attached !== wanted) {
                    presentation.detach()
                    egl.clear()
                    if (window != EGL_NO_SURFACE) eglDestroySurface(display, window)
                    window = EGL_NO_SURFACE
                    attached = null
                    if (wanted != null) {
                        window = runCatching { egl.window(wanted) }.getOrDefault(EGL_NO_SURFACE)
                        if (window != EGL_NO_SURFACE && eglMakeCurrent(display, window, window, context)) {
                            attached = wanted
                            presentation.attach()
                            if (blit == null) blit = Quad()
                            eglQuerySurface(display, window, EGL_WIDTH, width, 0)
                            eglQuerySurface(display, window, EGL_HEIGHT, height, 0)
                            val w = minOf(width[0], height[0] * 16 / 9)
                            val h = minOf(height[0], width[0] * 9 / 16)
                            letterboxed = w != width[0] || h != height[0]
                            glViewport((width[0] - w) / 2, (height[0] - h) / 2, w, h)
                            stats.put("previewWidth", width[0])
                            stats.put("previewHeight", height[0])
                            stats.increment("attachments")
                        } else {
                            if (window != EGL_NO_SURFACE) eglDestroySurface(display, window)
                            window = EGL_NO_SURFACE
                            stats.increment("previewSurfaceErrors")
                        }
                    }
                }
                val frame = latest.poll(40, TimeUnit.MILLISECONDS) ?: continue
                var reusable = true
                try {
                    if (attached == null || !attached.isValid || attached !== surface.get()) continue
                    val received = stage(frame.slot, 0, frame.offeredNs)
                    if (!signalled(frame.ready)) {
                        stage(frame.slot, 1, received)
                        stats.increment("previewReadyTimeout")
                        stats.increment("previewDropped")
                        continue
                    }
                    glDeleteSync(frame.ready)
                    frame.ready = 0L
                    val ready = stage(frame.slot, 1, received)
                    if (letterboxed) glClear(GL_COLOR_BUFFER_BIT)
                    reusable = false
                    blit!!.draw(frame.texture)
                    val consumed = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0)
                    check(consumed != 0L)
                    glFlush()
                    val issued = stage(frame.slot, 2, ready)
                    try {
                        // Hold just this one frame until the TV GPU has read it.
                        // The producer can cycle the other two even on a timeout.
                        while (active.get()) {
                            if (signalled(consumed)) {
                                reusable = true
                                break
                            }
                            stats.increment("previewReadTimeout")
                        }
                    } finally {
                        glDeleteSync(consumed)
                    }
                    stage(frame.slot, 3, issued)
                    if (!reusable) break
                    val artificialDelay = delayMs
                    if (artificialDelay > 0) {
                        stats.increment("slowSwaps")
                        Thread.sleep(artificialDelay)
                    }
                    val pending = if (BuildConfig.DEBUG) System.nanoTime() else 0L
                    val frameId = presentation.beforeSwap()
                    val before = if (BuildConfig.DEBUG) stage(frame.slot, 4, pending) else System.nanoTime()
                    EGLExt.eglPresentationTimeANDROID(display, window, before)
                    if (eglSwapBuffers(display, window)) {
                        val after = System.nanoTime()
                        stats.increment("swaps")
                        if (after - before > 1_000_000_000L / FPS) stats.increment("previewSwapOverFrame")
                        stats.trace { "p,${frame.slot},$before,$after" }
                        presentation.record(frame.slot, frameId)
                        stage(frame.slot, 5, after)
                    } else {
                        stats.increment("previewSwapErrors")
                        presentation.detach()
                        egl.clear()
                        eglDestroySurface(display, window)
                        attached = null
                        window = EGL_NO_SURFACE
                    }
                } finally {
                    // Never put a possibly in-use texture back into circulation.
                    if (reusable) free.add(frame)
                }
            }
        } catch (e: Exception) {
            if (active.get()) stats.put("previewError", e.javaClass.simpleName)
        } finally {
            active.set(false)
            presentation.detach()
            egl.clear()
            if (window != EGL_NO_SURFACE) eglDestroySurface(display, window)
            if (context != EGL_NO_CONTEXT) eglDestroyContext(display, context)
            eglReleaseThread()
        }
    }

    override fun close() {
        active.set(false)
        worker.interrupt()
        worker.join(2500)
        if (worker.isAlive) stats.put("previewShutdownStalled", true)
    }
}
