package org.lightninggoats.shield

import android.os.SystemClock
import org.json.JSONObject
import java.net.InetAddress
import java.util.concurrent.atomic.AtomicLong

internal const val WIDTH = 1920
internal const val HEIGHT = 1080
internal const val FPS = 30
internal const val RATE = 44100
internal const val LAB_PORT = 18554
internal const val RECEIVER_PORT = 21935

internal fun privateIp(host: String, loopback: Boolean): InetAddress {
    require(host.matches(Regex("""[0-9]{1,3}(\.[0-9]{1,3}){3}""")))
    val address = InetAddress.getByAddress(host.split('.').map { it.toInt().also { v -> require(v < 256) }.toByte() }.toByteArray())
    require(host == address.hostAddress && (address.isSiteLocalAddress || (loopback && host == "127.0.0.1")))
    return address
}

internal enum class VideoRate(val kbps: Int, val label: String, val id: Int = kbps, val ceiling: Int = kbps) {
    AUTO(4000, "Auto 2.5–4 Mbps", 0), BOOST(4000, "Auto 2.5–5 Mbps", 1, 5000),
    LOW(1500, "1.5 Mbps"), TWO(2000, "2 Mbps"), MEDIUM(2500, "2.5 Mbps"),
    THREE(3000, "3 Mbps"), FOUR(4000, "4 Mbps"), FIVE(5000, "5 Mbps"), HIGH(6800, "6.8 Mbps");

    val adaptive get() = this == AUTO || this == BOOST

    companion object {
        val DEFAULT = AUTO
        fun saved(id: Int) = values().firstOrNull { it.id == id } ?: DEFAULT
    }
}

internal class LabConfig private constructor(json: JSONObject, val relay: RelayPlan?, val videoRate: VideoRate) {
    constructor(json: JSONObject, rate: VideoRate = VideoRate.THREE) : this(json, null, rate)

    companion object {
        private val allowed = setOf("cmd", "fixture", "source", "sourcePort", "path", "width", "height",
            "user", "password", "preview", "overlay", "checkCodes", "encode", "sink", "sinkPort",
            "route", "localMux", "limit", "relayTest")

        fun diagnostic(json: JSONObject, session: RelayPlan?, rate: VideoRate = VideoRate.DEFAULT): LabConfig {
            require(session == null || session.lab)
            return if (session == null) LabConfig(json) else LabConfig(json, session, rate)
        }

        /** Only constructed by the on-screen confirmation with a fresh plan.
         * Re-serialize the saved profile so diagnostic fields cannot cross over. */
        fun confirmed(camera: LabConfig, session: RelayPlan): LabConfig {
            require(!session.lab && session.current && (!camera.encode || camera.broadcast) && camera.preview)
            val plain = StationProfile.serialize(camera)
            val data = try { StationProfile.settings(plain) } finally { plain.fill(0) }
            return LabConfig(data.put("encode", true).put("limit", session.remaining), session, camera.videoRate)
        }
    }

    val fixture = json.optBoolean("fixture", true)
    val camera = privateIp(json.optString("source", "127.0.0.1"), fixture)
    val port = json.optInt("sourcePort", LAB_PORT)
    val path = json.optString("path", "/fixture")
    val width = json.optInt("width", WIDTH)
    val height = json.optInt("height", HEIGHT)
    val user = json.optString("user")
    val password = json.optString("password")
    val preview = json.optBoolean("preview", true)
    val overlay = if (json.has("overlay")) OverlayOrigin(json.getString("overlay"), fixture) else null
    val checkCodes = json.optBoolean("checkCodes")
    val encode = json.optBoolean("encode", false)
    val sink = relay?.grant?.identity?.via ?: privateIp(json.optString("sink", "127.0.0.1"), true)
    val sinkPort = if (relay != null) RELAY_PORT else json.optInt("sinkPort")
    val route = json.optString("route")
    val localMux = json.optBoolean("localMux") && fixture
    val maxSeconds = json.optInt("limit", 600)
    val publish get() = encode && !localMux
    val broadcast get() = relay?.lab == false
    private val testSettings = json.takeIf { relay?.lab == true }

    fun rechecked(plan: RelayPlan): LabConfig {
        require(plan.lab && plan.grant === relay?.grant && plan.current)
        return diagnostic(JSONObject(requireNotNull(testSettings).toString()).put("encode", true), plan, videoRate)
    }
    // ADB reverse coalesces RTSP data into bursts. Keep the lower lead time
    // for direct LAN fixtures and cameras and report the difference.
    val playoutLeadUs = if (fixture && camera.isLoopbackAddress) 360_000L else LAN_LEAD_US

    init {
        require(json.keys().asSequence().all { it in allowed })
        require(!json.has("relayTest") || json.get("relayTest") == true)
        require(json.has("relayTest") == (relay?.lab == true))
        require(port in 1..65535 && path.matches(Regex("""/[a-zA-Z0-9_/-]{1,96}""")) && !path.contains("//"))
        require(!fixture || (port == LAB_PORT && path == "/fixture" && camera == sink))
        val maximum = if (!fixture && (!encode || broadcast) && overlay != null) 43200 else 4200
        require((maxSeconds in 1..maximum || maxSeconds == -1 && relay?.openEnded == true) && width in 160..3840 && height in 120..2160)
        require(!localMux || (encode && maxSeconds <= 150))
        require(!checkCodes || (overlay != null && (publish || relay?.lab == true) && sink.isLoopbackAddress))
        require(user.length <= 256 && password.length <= 256)
        require((user + password).none { it.isISOControl() })
        if (relay != null) {
            // An armed *test* grant can start in private preview so the
            // remote can exercise first-time encoder startup on the same RTSP
            // connection. A real plan can only enter via confirmed().
            require(relay.current && (publish || relay.lab && preview) && width == WIDTH && height == HEIGHT)
            require(!json.has("route") && !json.has("sink") && !json.has("sinkPort") && !json.has("localMux"))
            require(if (broadcast) !fixture && overlay != null && !checkCodes && preview else maxSeconds <= 600)
            relay.consume()
        } else if (publish) {
            require(sinkPort == RECEIVER_PORT)
            require(route.matches(Regex("poc-[0-9a-f]{24}")))
        }
    }
}

private const val LAN_LEAD_US = 200_000L

internal class Timeline(val leadUs: Long = LAN_LEAD_US) {
    private val epoch = AtomicLong()
    val originNs: Long get() = epoch.get()
    fun start(): Long {
        epoch.compareAndSet(0, System.nanoTime() + leadUs * 1000)
        return epoch.get()
    }

    fun nowUs(): Long = if (epoch.get() == 0L) 0 else (System.nanoTime() - epoch.get()) / 1000
    fun inputEpochUs(): Long = if (epoch.get() == 0L) 0 else (nowUs() + leadUs).coerceAtLeast(0)
    fun stamp(slot: Long) = slot * 1_000_000_000L / FPS
    fun slot(ns: Long) = ns * FPS / 1_000_000_000L
}

internal class Stats {
    val cameraMeter = CameraMeter()
    @Volatile var targetKbps = 0
        private set

    @Synchronized fun videoTarget(kbps: Int) {
        targetKbps = kbps
        data.put("targetVideoKbps", kbps)
        data.put("encodedKbps", 0)
        data.put("sentKbps", 0)
    }

    @Synchronized fun videoRate(key: String, target: Int, kbps: Int) {
        if (target == targetKbps) data.put(key, kbps)
    }

    private fun audioLevel() = cameraMeter.status(System.nanoTime(), data.optLong("startedNs"))

    private val data = JSONObject()
    private val log = ArrayDeque<String>()
    private class Counter(var value: Long)
    private val counters = mutableMapOf<String, Counter>()

    private fun value(name: String) = counters[name]?.value ?: data.optLong(name)

    @Synchronized fun put(name: String, value: Any?) {
        counters.remove(name)
        data.put(name, value ?: JSONObject.NULL)
    }

    @Synchronized fun increment(name: String, count: Long = 1) {
        // Only box counter values when producing a diagnostic snapshot.
        val counter = counters.getOrPut(name) { Counter(data.optLong(name)) }
        counter.value += count
    }

    @Synchronized fun maximum(name: String, value: Int) {
        if (value > (counters[name]?.value ?: data.optLong(name, -1L))) put(name, value)
    }

    @Synchronized fun hasError() = data.has("error")

    @Synchronized fun receipt(timeNs: Long, youtube: Int, zap: Int, levels: Int = 0) {
        data.put("receiptNs", timeNs)
        data.put("youtubeRoute", youtube)
        data.put("zapRoute", zap)
        data.put("youtubeQueue", levels shr 2)
        data.put("zapQueue", levels and 3)
        if (levels shr 2 == 3) increment("youtubeBusyReports")
        if (levels and 3 == 3) increment("zapBusyReports")
        if (timeNs > 0) increment("receipts")
    }

    private fun recentReceipt() = data.optLong("receiptNs") > 0 &&
        System.nanoTime() - data.optLong("receiptNs") in 0..3_000_000_000L

    // Keep the hot path numeric. Serialize recovery progress only on a status read.
    private var recoveryMs = 0L
    private var recoveryDelayMs = 0L
    @Synchronized fun pressure(input: Pressure?, controller: AdaptiveRate) {
        data.put("oldestMs", input?.ageMs ?: 0L)
        data.put("ackOverdueMs", input?.ackOverdueMs ?: 0L)
        recoveryMs = controller.recoveryMs
        recoveryDelayMs = controller.recoveryDelayMs
        controller.recoveryReset?.let { increment(it.counter) }
    }

    /** Fixed numeric fields only. Keep this list in sync with relay.history. */
    @Synchronized fun performance() = listOf(
        "targetVideoKbps", "encodedKbps", "sentKbps", "cameraHolds", "heldFrames",
        "missed", "discardedVideo", "publishOverflows", "publishRetries", "ackOverdueMs", "oldestMs"
    ).map { value(it).coerceIn(0, Int.MAX_VALUE.toLong()).toInt() }

    @Synchronized fun mediaCounters() = listOf(
        "playoutLeadUs", "lateDecode", "repeats", "missed", "monitorDrops", "audioOverflow",
        "encodedKbps", "sentKbps", "cameraHolds", "cameraResumes", "heldFrames", "audioOverlapPackets",
        "ceilingKbps", "targetVideoKbps", "rateChanges", "oldestMs", "ackOverdueMs", "publishOverflows",
        "relayHandshakeFailures", "relayTransportFailures", "publishRetries", "sentVideo", "sentVideoBytes", "sentAudio", "receipts", "swaps", "htmlFrames",
        "youtubeQueue", "zapQueue", "youtubeBusyReports", "zapBusyReports", "pacedKeyframes", "pacingCreditUs",
        "inputCodecResets", "encoderResets", "rateRollbacks",
        "decoderWatchdogs", "rateRestarts", "relayDenied", "relaySessionChanged", "relayTimeouts",
        "relayIoErrors", "relayProtocolErrors", "stopRetries",
        "cameraWatchdogs", "headlessTransitions", "discardedVideo", "directRenderFrames", "rendered", "overlayLatches", "overlayRepeats",
        "realtimeEncoder", "realtimeDecoder", "realtimeFallbackEncoder", "realtimeFallbackDecoder",
        "lowLatencyAdvertised", "decodePastTarget", "previewSwapOverFrame",
        "lateAtInput", "lateAtSubmit", "lateAtOutput", "lateUnmatched",
        "previewReadyTimeout", "previewReadTimeout", "previewDropped", "overlayPaintMaxMs"
    ).joinToString(" ") { "$it=${value(it)}" } +
        " audioHealth=${audioLevel().ordinal} recoveryMs=$recoveryMs recoveryDelayMs=$recoveryDelayMs " +
        RecoveryReset.entries.joinToString(" ") { "${it.counter}=${value(it.counter)}" }

    fun diagnostics(): String {
        // Capture a consistent sample, then format it off the media workers' lock.
        val elapsed: Double
        val camera: Long
        val program: Long
        val html: Long
        val tv: Long
        val sentBytes: Long
        val missed: Long
        val repeated: Long
        val overlayRepeats: Long
        val target: String
        val window: String
        synchronized(this) {
            elapsed = ((System.nanoTime() - data.optLong("startedNs")) / 1_000_000_000.0).coerceAtLeast(1.0)
            camera = value("source")
            program = value("rendered")
            html = value("overlayLatches")
            tv = value("swaps")
            sentBytes = value("sentVideoBytes")
            missed = value("missed")
            repeated = value("repeats")
            overlayRepeats = value("overlayRepeats")
            val encoded = data.optInt("encodedKbps")
            val sent = data.optInt("sentKbps")
            window = if (encoded > 0 && sent > 0 && recentReceipt() && !data.optBoolean("streamPaused"))
                "\nLast 10 s    Encoded $encoded kb/s    Sent $sent kb/s" else ""
            target = when {
                data.optBoolean("rateRejected") -> "   •   Auto unavailable"
                data.optBoolean("adaptive") -> "   •   Target " + data.optInt("targetVideoKbps") + " kb/s"
                else -> ""
            }
        }
        val averages = String.format(java.util.Locale.ROOT,
            "Session  %d s    •    FPS    Camera %.1f    Program %.1f    HTML %.1f    TV %.1f",
            elapsed.toInt(), camera / elapsed, program / elapsed, html / elapsed, tv / elapsed)
        val rate = (sentBytes * .008 / elapsed).toInt()
        return "$averages\nMissed $missed    Repeated $repeated    HTML repeats $overlayRepeats    Video $rate kb/s$target$window"
    }

    @Synchronized fun routeLabel(): String {
        if (!recentReceipt()) return "Waiting for relay receipt    •    Playback and Nostr status unknown"
        fun hint(key: String, queue: String) = if (data.optInt(queue) == 3) "backlogged" else when (data.optInt(key)) {
            0 -> "off"
            1 -> "connecting"
            2 -> "sending"
            3 -> "ingest accepted"
            else -> "retrying"
        }
        return "YouTube " + hint("youtubeRoute", "youtubeQueue") + "    •    zap.stream " + hint("zapRoute", "zapQueue") +
            "    •    Playback and Nostr status unknown"
    }

    // The detailed trace is consumed only by the debug control socket.
    inline fun trace(message: () -> String) {
        if (BuildConfig.DEBUG) event(message())
    }

    @Synchronized private fun event(message: String) {
        if (log.size >= 1500) {
            log.removeFirst()
            increment("telemetryLost")
        }
        log.addLast(message)
    }

    @Synchronized internal fun snapshot(): JSONObject {
        val result = JSONObject(data, data.keys().asSequence().toList().toTypedArray())
        for ((key, counter) in counters) result.put(key, counter.value)
        result.put("events", org.json.JSONArray(log.toList()))
        log.clear()
        return result
    }

    fun sample(): JSONObject {
        // Values are immutable after insertion. Keep VM telemetry and serialization
        // outside the lock shared with the GL and codec workers.
        val snapshot = snapshot()
        snapshot.put("cpuMs", android.os.Process.getElapsedCpuTime())
        snapshot.put("monoNs", System.nanoTime())
        snapshot.put("elapsedMs", SystemClock.elapsedRealtime())
        snapshot.put("gc", android.os.Debug.getRuntimeStat("art.gc.gc-count"))
        snapshot.put("javaBytes", Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory())
        snapshot.put("nativeBytes", android.os.Debug.getNativeHeapAllocatedSize())
        return snapshot
    }

    @Synchronized fun label(stopped: Boolean = false): String {
        if (!stopped && data.optString("scene") == "html" && !data.has("error")) {
            val overlay = when {
                data.optBoolean("overlaySynchronized") -> "HTML connected"
                else -> "Waiting for HTML"
            }
            val breakNs = data.optLong("breakUntilNs") - System.nanoTime()
            val mode = when {
                breakNs > 0L -> "Update break · resume within " + (breakNs / 1_000_000_000L) + " s"
                data.optBoolean("streamProblem") -> "Paused   •   Check relay"
                data.optBoolean("streamPaused") -> "Streaming paused"
                data.optBoolean("broadcast") -> if (recentReceipt()) "Relay receiving"
                    else "Broadcast    •    " + data.optString("publish", "Starting")
                data.optBoolean("encoderEnabled") -> "Private verification"
                else -> "Preview only"
            }
            val source = if (data.optBoolean("cameraHeld")) "Camera reconnecting" else "1080p30"
            return "$source   •   $overlay   •   $mode   •   " + audioLevel().label
        }
        val heading = when {
            data.has("error") -> "Stopped   •   " + data.optString("error") + "   •   "
            stopped -> "Stopped   •   "
            else -> ""
        }
        return heading + "Input " + value("source") + "    Program " + value("rendered") +
            "    Preview " + value("swaps") + "    Repeats " + value("repeats") +
            "    Missed " + value("missed") + "    " + data.optString("publish", "Private preview")
    }
}
