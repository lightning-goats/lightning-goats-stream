package org.lightninggoats.shield

import android.app.ActivityManager
import android.content.Context
import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.media.MediaFormat
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.PowerManager
import android.view.WindowManager
import org.json.JSONArray
import org.json.JSONObject

internal const val AVC = MediaFormat.MIMETYPE_VIDEO_AVC
internal const val HEVC = MediaFormat.MIMETYPE_VIDEO_HEVC
internal const val AAC = MediaFormat.MIMETYPE_AUDIO_AAC
internal const val SURFACE = MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface
internal const val CBR = MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR

internal object Capabilities {
    private val all by lazy { MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos }

    fun hardware(mime: String, encoder: Boolean, width: Int, height: Int): List<MediaCodecInfo> =
        all.filter {
            if (it.isEncoder != encoder || mime !in it.supportedTypes ||
                !it.isHardwareAccelerated || it.isSoftwareOnly || it.isAlias) return@filter false
            val caps = it.getCapabilitiesForType(mime)
            val video = caps.videoCapabilities ?: return@filter false
            video.isSizeSupported(width, height) && (!encoder || (SURFACE in caps.colorFormats &&
                caps.encoderCapabilities?.isBitrateModeSupported(CBR) == true &&
                video.areSizeAndRateSupported(width, height, FPS.toDouble())))
        }

    fun flags(codec: MediaCodecInfo) = JSONObject().apply {
        put("name", codec.name)
        put("canonical", codec.canonicalName)
        put("hardware", codec.isHardwareAccelerated)
        put("software", codec.isSoftwareOnly)
        put("vendor", codec.isVendor)
        put("encoder", codec.isEncoder)
        put("alias", codec.isAlias)
    }

    fun format(format: MediaFormat): JSONObject {
        val fields = JSONObject()
        for (key in listOf("width", "height", "stride", "crop-left", "crop-right", "crop-top", "crop-bottom",
            "color-format", "frame-rate", "bitrate", "bitrate-mode", "i-frame-interval", "profile", "level",
            "channel-count", "sample-rate", "aac-profile", "color-standard", "color-range", "color-transfer",
            "max-bframes", "low-latency", "latency", "priority", "operating-rate")) {
            if (format.containsKey(key)) runCatching { fields.put(key, format.getInteger(key)) }
        }
        return fields.put("mime", format.getString("mime"))
    }

    private fun codecList() = JSONArray().apply {
        for (info in all) for (mime in info.supportedTypes) {
            if (mime !in setOf(AVC, HEVC, AAC) || (mime == HEVC && info.isEncoder)) continue
            val item = flags(info).put("mime", mime)
            runCatching {
                val caps = info.getCapabilitiesForType(mime)
                item.put("profiles", JSONArray(caps.profileLevels.map { "${it.profile}/${it.level}" }))
                item.put("maxInstances", caps.maxSupportedInstances)
                item.put("surface", SURFACE in caps.colorFormats)
                if (!info.isEncoder && mime != AAC && Build.VERSION.SDK_INT >= 30) {
                    item.put("lowLatency", caps.isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency))
                }
                caps.videoCapabilities?.let { video ->
                    item.put("width", video.supportedWidths.toString())
                    item.put("height", video.supportedHeights.toString())
                    item.put("rates", video.supportedFrameRates.toString())
                    item.put("alignment", "${video.widthAlignment}x${video.heightAlignment}")
                    item.put("bitrate", video.bitrateRange.toString())
                    item.put("1080p30", video.areSizeAndRateSupported(1920, 1080, 30.0))
                    item.put("1440p30", video.areSizeAndRateSupported(2560, 1440, 30.0))
                    val points = video.supportedPerformancePoints
                    item.put("performancePoints", points?.let { JSONArray(it.map { p -> p.toString() }) } ?: JSONObject.NULL)
                }
                caps.audioCapabilities?.let {
                    item.put("channels", it.maxInputChannelCount)
                    item.put("sampleRates", JSONArray(it.supportedSampleRates?.toList().orEmpty()))
                }
                caps.encoderCapabilities?.let {
                    item.put("cbr", it.isBitrateModeSupported(CBR))
                    item.put("vbr", it.isBitrateModeSupported(MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR))
                    item.put("cq", it.isBitrateModeSupported(MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CQ))
                }
            }.onFailure { item.put("capabilityError", it.javaClass.simpleName) }
            put(item)
        }
    }

    @Suppress("DEPRECATION")
    fun report(context: Context) = JSONObject().apply {
        val manager = context.getSystemService(ActivityManager::class.java)!!
        val ram = ActivityManager.MemoryInfo().also(manager::getMemoryInfo)
        val thermal = context.getSystemService(PowerManager::class.java)!!
        val connectivity = context.getSystemService(ConnectivityManager::class.java)!!
        val net = connectivity.getNetworkCapabilities(connectivity.activeNetwork)
        val display = context.getSystemService(WindowManager::class.java)!!.defaultDisplay
        put("model", Build.MODEL)
        put("device", Build.DEVICE)
        put("api", Build.VERSION.SDK_INT)
        put("build", Build.VERSION.INCREMENTAL)
        put("abis", JSONArray(Build.SUPPORTED_ABIS.toList()))
        put("process64", android.os.Process.is64Bit())
        put("ramBytes", ram.totalMem)
        put("lowRam", manager.isLowRamDevice)
        put("displayWidth", display.mode.physicalWidth)
        put("displayHeight", display.mode.physicalHeight)
        put("refresh", display.refreshRate.toDouble())
        put("network", when {
            net?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true -> "Ethernet"
            net?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true -> "Wi-Fi"
            else -> "unknown"
        })
        put("thermalStatus", runCatching { thermal.currentThermalStatus }.getOrNull() ?: JSONObject.NULL)
        put("codecs", codecList())
    }
}
