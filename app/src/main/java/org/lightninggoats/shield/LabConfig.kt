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

internal class LabConfig(json: JSONObject) {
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
    val sink = privateIp(json.optString("sink", "127.0.0.1"), true)
    val sinkPort = json.optInt("sinkPort")
    val route = json.optString("route")
    val localMux = json.optBoolean("localMux") && fixture
    val maxSeconds = json.optInt("limit", 600)
    val publish get() = encode && !localMux
    // ADB reverse coalesces RTSP data into bursts. Keep the lower lead time
    // for direct LAN fixtures and cameras and report the difference.
    val playoutLeadUs = if (fixture && camera.isLoopbackAddress) 360_000L else 240_000L

    init {
        require(port in 1..65535 && path.matches(Regex("""/[a-zA-Z0-9_/-]{1,96}""")) && !path.contains("//"))
        require(!fixture || (port == LAB_PORT && path == "/fixture" && camera == sink))
        val maximum = if (!fixture && !encode && overlay != null) 43200 else 4200
        require(maxSeconds in 1..maximum && width in 160..3840 && height in 120..2160)
        require(!localMux || (encode && maxSeconds <= 150))
        require(!checkCodes || (overlay != null && publish && sink.isLoopbackAddress))
        require(user.length <= 256 && password.length <= 256)
        require((user + password).none { it.isISOControl() })
        if (publish) {
            require(sinkPort == RECEIVER_PORT)
            require(route.matches(Regex("poc-[0-9a-f]{24}")))
        }
    }
}

internal class Timeline(val leadUs: Long = 240_000L) {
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
    private val data = JSONObject()
    private val log = ArrayDeque<String>()

    @Synchronized fun put(name: String, value: Any?) {
        data.put(name, value ?: JSONObject.NULL)
    }

    @Synchronized fun increment(name: String, count: Long = 1) {
        data.put(name, data.optLong(name) + count)
    }

    @Synchronized fun maximum(name: String, value: Int) {
        if (value > data.optInt(name, -1)) data.put(name, value)
    }

    @Synchronized fun hasError() = data.has("error")

    @Synchronized fun event(message: String) {
        if (log.size >= 1500) {
            log.removeFirst()
            increment("telemetryLost")
        }
        log.addLast(message)
    }

    fun sample(): JSONObject {
        // Values are immutable after insertion. Keep VM telemetry and serialization
        // outside the lock shared with the GL and codec workers.
        val snapshot = synchronized(this) {
            val result = JSONObject(data, data.keys().asSequence().toList().toTypedArray())
            result.put("events", org.json.JSONArray(log.toList()))
            log.clear()
            result
        }
        snapshot.put("cpuMs", android.os.Process.getElapsedCpuTime())
        snapshot.put("monoNs", System.nanoTime())
        snapshot.put("elapsedMs", SystemClock.elapsedRealtime())
        snapshot.put("gc", android.os.Debug.getRuntimeStat("art.gc.gc-count"))
        snapshot.put("javaBytes", Runtime.getRuntime().totalMemory() - Runtime.getRuntime().freeMemory())
        snapshot.put("nativeBytes", android.os.Debug.getNativeHeapAllocatedSize())
        return snapshot
    }

    @Synchronized fun label(stopped: Boolean = false): String {
        if (data.optString("scene") == "html" && !data.has("error")) {
            val overlay = if (data.optBoolean("overlaySynchronized")) "HTML connected" else "Waiting for HTML"
            return "Camera   •   1080p   •   $overlay   •   " +
                if (data.has("sentVideo")) "Private verification" else "Preview only"
        }
        val heading = when {
            data.has("error") -> "Stopped   •   " + data.optString("error") + "   •   "
            stopped -> "Stopped   •   "
            else -> ""
        }
        return heading + "Input " + data.optLong("source") + "    Program " + data.optLong("rendered") +
            "    Preview " + data.optLong("swaps") + "    Repeats " + data.optLong("repeats") +
            "    Missed " + data.optLong("missed") + "    " + data.optString("publish", "Private preview")
    }
}
