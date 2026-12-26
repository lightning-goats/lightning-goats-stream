package org.lightninggoats.shield

/** WebView health is checked on the UI thread. Only the GL thread reads visibility. */
internal class PageHealth {
    private var lastGood = 0L
    @Volatile private var validSince = 0L
    @Volatile private var trustedAt = 0L

    fun open(now: Long) {
        lastGood = now
        trustedAt = 0
    }

    fun report(valid: Boolean, now: Long) {
        if (valid) {
            if (trustedAt == 0L || now - lastGood >= 4_000_000_000L) validSince = now
            lastGood = now
        }
        trustedAt = if (valid) now else 0
    }

    fun expired(now: Long) = now - lastGood >= 30_000_000_000L

    fun visible(now: Long, latched: Long): Boolean {
        val trusted = trustedAt
        return trusted != 0L && now - trusted in 0L until 4_000_000_000L &&
            latched >= validSince && now - latched in 0L until 2_000_000_000L
    }
}

/** Per-camera PCM summaries only. No recorded samples or microphone access. */
internal class CameraMeter {
    enum class Level(val label: String) {
        WAITING("Checking audio"), NORMAL("Audio OK"), QUIET("Audio silent"),
        CLIPPING("Audio clipping"), MISSING("Audio missing"), STALLED("Audio stalled")
    }

    @Volatile private var lastPacket = 0L
    @Volatile private var lastPcm = 0L
    @Volatile private var level = Level.WAITING
    private var quietUs = 0L
    private var intervalUs = 0L
    private var clipped = 0L
    private var frames = 0L

    fun packet(now: Long) { lastPacket = now }

    fun pcm(now: Long, rate: Int, count: Int, peak: Int, clippedFrames: Int) {
        if (count == 0) return
        if (now - lastPcm >= 2_000_000_000L) {
            quietUs = 0
            frames = 0
            clipped = 0
            intervalUs = 0
            level = Level.WAITING
        }
        val duration = count * 1_000_000L / rate
        quietUs = if (peak <= 8) quietUs + duration else 0
        if (peak > 8 && level == Level.QUIET) level = Level.NORMAL
        intervalUs += duration
        frames += count
        clipped += clippedFrames
        if (intervalUs >= 500_000) {
            level = when {
                clipped * 100 >= frames -> Level.CLIPPING
                quietUs >= 5_000_000 -> Level.QUIET
                else -> Level.NORMAL
            }
            intervalUs = 0
            clipped = 0
            frames = 0
        }
        lastPcm = now
    }

    fun status(now: Long, started: Long): Level {
        val packet = lastPacket
        val pcm = lastPcm
        if (now - (if (packet == 0L) started else packet) >= 2_000_000_000L) return Level.MISSING
        if (now - (if (pcm == 0L) started else pcm) >= 2_000_000_000L) return Level.STALLED
        return level
    }
}

/** Ten-second video-only rates. Discard partial windows across pauses or rate changes. */
internal class VideoWindow {
    private var first = 0L
    private var last = 0L
    private var total = 0L
    private var target = 0

    fun sample(now: Long, bytes: Int, kbps: Int): Int? {
        if (target != kbps || now - last !in 0L..1_000_000_000L) {
            first = now
            total = 0
            target = kbps
        }
        last = now
        val elapsed = now - first
        if (elapsed < 10_000_000_000L) {
            total += bytes
            return null
        }
        val measured = (total * 8_000_000L / elapsed).toInt()
        first = now
        total = bytes.toLong()
        return measured
    }
}

/** A new RTSP handshake alone is not proof that the camera is moving again. */
internal class CameraContinuity {
    enum class Mode { LIVE, HOLD, SLATE, WAIT, STOP }

    // Visual grace only. Never delay RTSP recovery or restart the timer on a handshake.
    private val slateAfterNs = 15_000_000_000L
    var lastImage = 0L
        private set
    private var interrupted = true
    private var previous = Long.MIN_VALUE

    fun frame(now: Long, receiving: Boolean, latched: Boolean, stamp: Long, relay: Boolean, persistent: Boolean = false): Mode {
        val limit = if (relay && persistent) SignalRecovery.CAMERA_LIMIT_NS else 10_000_000_000L
        if (lastImage != 0L && now - lastImage > limit) return Mode.STOP
        if (latched && receiving && stamp != previous) {
            previous = stamp
            lastImage = now
            interrupted = false
        }
        if (!receiving || now - lastImage > 500_000_000L) interrupted = true
        return when {
            !interrupted -> Mode.LIVE
            !relay || lastImage == 0L -> Mode.WAIT
            now - lastImage >= slateAfterNs -> Mode.SLATE
            else -> Mode.HOLD
        }
    }
}

/** Keep one strictly increasing AAC clock per relay connection across decoder restarts. */
internal class AudioOrder {
    private var last = -1
    fun next(relativeUs: Long): Int {
        val stamp = ((relativeUs + 500) / 1000).toInt()
        if (stamp <= last) return -1
        last = stamp
        return stamp
    }
}

internal object CameraRecovery {
    fun frozen(firstInput: Long, lastImage: Long, now: Long) =
        firstInput != 0L && now - maxOf(firstInput, lastImage) >= 4_000_000_000L

    fun stalled(lastVideo: Long, now: Long) =
        lastVideo != 0L && now - lastVideo >= 2_000_000_000L

    // First failure follows real camera video. Leave discovery/startup retries conservative.
    fun retryNs(attempts: Int, established: Boolean): Long {
        if (established && attempts <= 1) return 200_000_000L
        return minOf(4_000_000_000L, 400_000_000L shl attempts.coerceIn(0, 4))
    }
}

internal fun previewWanted(foreground: Boolean, attached: Boolean, displayOff: Boolean) =
    foreground && attached && !displayOff

/** Only a currently confirmed open-ended broadcast may ride out a long outage.
 * Every new connection must still pass the pinned certificate and session checks. */
internal object SignalRecovery {
    const val CAMERA_LIMIT_NS = 180_000_000_000L
    fun retryRelay(openEnded: Boolean, failures: Int, problem: Throwable): Boolean {
        if (generateSequence(problem) { it.cause }.take(12).any {
                it is java.security.GeneralSecurityException ||
                    it is javax.net.ssl.SSLPeerUnverifiedException ||
                    it is RelayDenied || it is RelaySessionChanged || it is RelayPinMismatch
            }) return false
        if (!openEnded) return failures < 10 && problem !is javax.net.ssl.SSLHandshakeException
        // A dropped TCP connection during TLS negotiation may surface as SSLHandshakeException.
        // Reattempt the complete handshake, with no fallback or change of destination.
        return problem is java.io.IOException || failures < 10
    }
}

internal class RelayDenied : Exception()
internal class RelaySessionChanged : Exception()
internal class RelayPinMismatch : Exception()

/** Limit codec recreation independently of network reconnects. */
internal class CodecBudget {
    private val faults = ArrayDeque<Long>()
    @Synchronized fun allow(now: Long, live: Boolean, recoverable: Boolean): Boolean {
        if (!live || !recoverable) return false
        while (faults.isNotEmpty() && now - faults.first() >= 60_000_000_000L) faults.removeFirst()
        if (faults.size >= 3) return false
        faults.addLast(now)
        return true
    }
}
