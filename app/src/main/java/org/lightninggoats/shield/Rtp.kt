package org.lightninggoats.shield

import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.util.Base64
import java.util.concurrent.ArrayBlockingQueue

internal val START_CODE = byteArrayOf(0, 0, 0, 1)
internal fun ByteArray.u8(index: Int) = get(index).toInt() and 255
internal fun ByteArray.u16(index: Int) = u8(index) * 256 + u8(index + 1)

internal class InputTrack(
    val type: String,
    val payload: Int,
    val codec: String,
    val rate: Int,
    val channels: Int,
    val control: String,
    val params: Map<String, String>
) {
    val video get() = type == "video"
    val hevc get() = codec == "H265"
    val aac get() = codec == "MPEG4-GENERIC"
    val config: List<ByteArray> = when {
        aac -> listOf(params.getValue("config").chunked(2).map { it.toInt(16).toByte() }.toByteArray())
        hevc -> listOf("sprop-vps", "sprop-sps", "sprop-pps").mapNotNull { params[it] }.map(::parameter)
        video -> params["sprop-parameter-sets"]?.split(',')?.map(::parameter) ?: emptyList()
        else -> emptyList()
    }

    private fun parameter(value: String) = START_CODE + Base64.getDecoder().decode(value)

    init {
        require(rate in 8000..192000 && channels in 1..2)
        require((params["sprop-max-don-diff"] ?: "0") == "0")
        if (aac) {
            require((params["sizelength"] ?: "13") == "13")
            require((params["indexlength"] ?: "3") == "3")
            require((params["indexdeltalength"] ?: "3") == "3")
        }
    }
}

internal fun parseSdp(text: String): List<InputTrack> {
    val result = mutableListOf<InputTrack>()
    val sections = text.replace("\r", "").split("\nm=").drop(1)
    for (section in sections) {
        val lines = section.lines()
        val fields = lines.first().trim().split(Regex("\\s+"))
        val type = fields[0]
        if (type !in setOf("audio", "video") || result.any { it.type == type }) continue
        val control = lines.firstOrNull { it.startsWith("a=control:") }?.substringAfter(':')?.trim() ?: continue
        for (number in fields.drop(3)) {
            val standard = when (number) {
                "0" -> "PCMU/8000/1"
                "8" -> "PCMA/8000/1"
                else -> ""
            }
            val map = lines.firstOrNull { it.startsWith("a=rtpmap:$number ", true) }
                ?.substringAfter(' ')?.trim() ?: standard
            val parts = map.split('/')
            val codec = parts[0].uppercase()
            if (type == "video" && codec !in setOf("H264", "H265")) continue
            if (type == "audio" && codec !in setOf("MPEG4-GENERIC", "PCMU", "PCMA", "L16")) continue
            val fmtp = lines.firstOrNull { it.startsWith("a=fmtp:$number ", true) }
                ?.substringAfter(' ').orEmpty().split(';').filter { '=' in it }
                .associate { it.substringBefore('=').trim().lowercase() to it.substringAfter('=').trim() }
            result += InputTrack(type, number.toInt(), codec, parts[1].toInt(),
                parts.getOrNull(2)?.toInt() ?: 1, control, fmtp)
            break
        }
    }
    require(result.any { it.video })
    require(result.any { !it.video } || sections.none { it.startsWith("audio ") }) { "Unsupported audio" }
    return result.sortedByDescending { it.video }
}

/** An assembled frame has one owner, passed from RTP to the codec input thread. */
internal class AccessUnit(
    val ptsUs: Long, data: ByteArray, val key: Boolean = false,
    val size: Int = data.size, private val recycle: ArrayBlockingQueue<ByteArray>? = null
) {
    private var storage: ByteArray? = data
    var receivedNs = 0L // Set by video input before queue handoff.

    // Audio uses exact-size arrays. Never expose a reusable video array.
    val bytes: ByteArray get() {
        val src = checkNotNull(storage)
        return if (recycle == null && size == src.size) src else src.copyOf(size)
    }

    fun copyTo(buffer: ByteBuffer) {
        buffer.put(checkNotNull(storage), 0, size)
    }

    fun release() {
        val src = storage ?: return
        storage = null
        recycle?.offer(src)
    }
}

/** Keep at most four working arrays per video track, including the writer.
 * Fall back to an exact-size copy on decoder backlog. Never wait for a return. */
private class VideoAssembly(video: Boolean) : ByteArrayOutputStream(if (video) 32768 else 0) {
    private val free = ArrayBlockingQueue<ByteArray>(3)
    init { if (video) repeat(3) { free.add(ByteArray(32768)) } }

    fun finish(pts: Long, key: Boolean): AccessUnit {
        if (buf.size > 512 * 1024) {
            val large = AccessUnit(pts, buf, key, count)
            buf = ByteArray(32768)
            count = 0
            return large
        }
        val next = free.poll() ?: return AccessUnit(pts, toByteArray(), key)
        val unit = AccessUnit(pts, buf, key, count, free)
        buf = next
        count = 0
        return unit
    }

    fun matches(config: ByteArray): Boolean {
        if (config.size != count) return false
        for (i in config.indices) if (config[i] != buf[i]) return false
        return true
    }
}

/** Convert RTP clock ticks using signed modulo-32 deltas. Reset on a new PLAY. */
internal class RtpTime(private val rate: Int) {
    private var previous: Int? = null
    private var ticks = 0L
    private var origin = 0L

    fun reset(stamp: Int, baseUs: Long) {
        previous = stamp
        origin = baseUs
        ticks = 0L
    }

    fun time(stamp: Int, fallbackUs: Long): Long {
        val prev = previous
        if (prev == null) reset(stamp, fallbackUs)
        else ticks += (stamp - prev).toLong()
        previous = stamp
        return origin + ticks * 1_000_000 / rate
    }
}

/** RFC 6184, 7798 and MPEG4-GENERIC AU headers, in decoding order. */
internal class RtpReader(
    val track: InputTrack, private val clock: Timeline, private val stats: Stats,
    private val deliver: (AccessUnit) -> Unit
) {
    val time = RtpTime(track.rate)
    private var previousSeq = -1
    private var previousStamp = 0
    private var framePts = 0L
    private var lastPts = -1L
    private val frame = VideoAssembly(track.video)
    private var key = false
    private var fragmented = false
    private var waitingKey = true

    fun receive(data: ByteArray, size: Int) {
        require(size >= 12 && data.u8(0) shr 6 == 2)
        if (data.u8(1) and 127 != track.payload) return
        var pos = 12 + (data.u8(0) and 15) * 4
        if (data.u8(0) and 16 != 0) pos += 4 + data.u16(pos + 2) * 4
        val end = if (data.u8(0) and 32 != 0) size - data.u8(size - 1) else size
        require(pos < end)
        val seq = data.u16(2)
        val stamp = data.u16(4) shl 16 or data.u16(6)
        if (previousSeq != -1 && (previousSeq + 1) and 65535 != seq) {
            stats.increment("rtpGaps")
            discard()
        }
        val first = previousSeq == -1
        previousSeq = seq
        if (first) clock.start()
        // Fragments of a picture share a timestamp. Map it once, while still
        // checking sequence numbers and packet headers on every fragment.
        if (first || stamp != previousStamp || !track.video) {
            framePts = time.time(stamp, clock.inputEpochUs())
        }
        val pts = framePts
        if (!track.video) {
            if (track.aac) aac(data, pos, end, pts)
            else deliver(AccessUnit(pts, data.copyOfRange(pos, end)))
            return
        }
        if (stamp != previousStamp && frame.size() > 0) {
            // INSTAR repeats the SDP SPS and PPS as unmarked packets with
            // separate timestamps just before an IDR. A byte-for-byte copy of
            // decoder configuration is not a partially received picture.
            if (!fragmented && frame.size() <= 4096 && track.config.any { frame.matches(it) }) {
                stats.increment("repeatedConfig")
                frame.reset()
                key = false
            } else {
                stats.increment("incompleteFrames")
                discard()
            }
        }
        previousStamp = stamp
        val type = kind(data, pos)
        when {
            type == (if (track.hevc) 49 else 28) -> {
                val header = pos + (if (track.hevc) 2 else 1)
                val flags = data.u8(header)
                if (flags and 128 != 0) {
                    fragmented = true
                    frame.write(START_CODE)
                    if (track.hevc) {
                        frame.write((data.u8(pos) and 129) or ((flags and 63) shl 1))
                        frame.write(data.u8(pos + 1))
                        markKey(flags and 63)
                    } else {
                        frame.write((data.u8(pos) and 224) or (flags and 31))
                        markKey(flags and 31)
                    }
                }
                if (!fragmented) return
                frame.write(data, header + 1, end - header - 1)
                if (flags and 64 != 0) fragmented = false
            }
            type == (if (track.hevc) 48 else 24) -> {
                pos += if (track.hevc) 2 else 1
                while (pos < end) {
                    val length = data.u16(pos)
                    pos += 2
                    require(length > 0 && pos + length <= end)
                    single(data, pos, length)
                    pos += length
                }
            }
            type < (if (track.hevc) 48 else 24) -> single(data, pos, end - pos)
            else -> error("Unsupported video packet")
        }
        require(frame.size() <= 3_000_000)
        if (data.u8(1) and 128 != 0 && !fragmented) {
            if (key) waitingKey = false
            if (!waitingKey) {
                if (lastPts >= 0 && (pts - lastPts > 100_000 || pts <= lastPts)) stats.increment("sourceGaps")
                if (lastPts >= 0 && (pts - lastPts > 2_000_000 || pts < lastPts - 500_000)) error("Timestamp reset")
                lastPts = pts
                stats.increment("source")
                stats.trace { "i,$pts,${if (key) 1 else 0},${System.nanoTime()}" }
                deliver(frame.finish(pts, key))
            }
            frame.reset()
            key = false
        }
    }

    private fun kind(data: ByteArray, pos: Int) =
        if (track.hevc) data.u8(pos) shr 1 and 63 else data.u8(pos) and 31

    private fun markKey(type: Int) {
        if (if (track.hevc) type in 16..21 else type == 5) key = true
    }

    private fun single(data: ByteArray, pos: Int, length: Int) {
        markKey(kind(data, pos))
        frame.write(START_CODE)
        frame.write(data, pos, length)
    }

    private fun discard() {
        frame.reset()
        fragmented = false
        waitingKey = true
        key = false
    }

    private fun aac(data: ByteArray, start: Int, end: Int, pts: Long) {
        require(start + 2 <= end)
        val headerBits = data.u16(start)
        require(headerBits % 16 == 0 && headerBits in 16..1024)
        var pos = start + 2 + headerBits / 8
        require(pos <= end)
        repeat(headerBits / 16) { i ->
            val size = data.u16(start + 2 + 2 * i) shr 3
            require(size > 0 && pos + size <= end)
            // This camera includes an ADTS frame *inside* each MPEG4-GENERIC
            // AU. MediaCodec is configured by the SDP AudioSpecificConfig and
            // needs the raw AAC block. The fixture also exercises unframed AUs.
            var raw = pos
            if (size >= 7 && data.u8(pos) == 255 && data.u8(pos + 1) and 0xf6 == 0xf0) {
                val header = if (data.u8(pos + 1) and 1 == 1) 7 else 9
                val length = ((data.u8(pos + 3) and 3) shl 11) or (data.u16(pos + 4) shr 5)
                val objectType = (data.u8(pos + 2) shr 6) + 1
                val rateIndex = data.u8(pos + 2) shr 2 and 15
                val channels = data.u16(pos + 2) shr 6 and 7
                val asc = track.config.first().u16(0)
                require(length == size && size > header && data.u8(pos + 6) and 3 == 0)
                require(objectType == asc shr 11 && rateIndex == asc shr 7 and 15 &&
                    channels == asc shr 3 and 15)
                raw += header
                stats.increment("adtsUnits")
            }
            val stamp = (pts + i * 1024_000_000L / track.rate).coerceAtLeast(0)
            stats.trace { "a,$stamp,${pos + size - raw},${System.nanoTime()}" }
            deliver(AccessUnit(stamp, data.copyOfRange(raw, pos + size)))
            pos += size
        }
        require(pos == end)
    }
}
