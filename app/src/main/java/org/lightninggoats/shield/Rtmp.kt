package org.lightninggoats.shield

import android.media.MediaFormat
import android.os.ParcelFileDescriptor
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.function.LongConsumer
import java.util.function.LongSupplier

/** Smooth keyframe bursts before TLS. Earn bounded credit only between healthy media frames. */
internal class RelayPacer(
    private val sink: OutputStream, private val kbps: Int,
    private val clock: LongSupplier = LongSupplier(System::nanoTime),
    private val sleep: LongConsumer = LongConsumer { TimeUnit.NANOSECONDS.sleep(it) }
) : OutputStream() {
    private val chunkNs = 2360L * 8_000_000L / kbps
    private var next = 0L
    private var scheduled = false
    private val maxCreditNs = 32768L * 8_000_000L / kbps
    private var creditNs = 0L
    private var reserveNs = 0L
    private var accelerate = false
    var savedNs = 0L
        private set
    private var idleSince = 0L
    private var canEarn = false
    private var healthyFrame = false

    // Only the relay media sender marks frame boundaries. Handshakes and
    // upload diagnostics retain strict spacing. Never cancel outstanding debt.
    fun beginFrame(healthy: Boolean, clear: Boolean = false, key: Boolean = false) {
        savedNs = 0
        accelerate = healthy && clear && key
        if (!clear) reserveNs = 0
        val now = clock.asLong
        val end = idleSince
        if (healthy && canEarn && now - end in 0L..100_000_000L) {
            val unused = (now - maxOf(end, if (scheduled) next else end)).coerceAtLeast(0L)
            if (unused > 0L) next = now // This idle time is already counted in credit.
            val earned = creditNs + unused
            // Save only time that would otherwise be discarded. The normal
            // burst and the keyframe reserve never spend the same credit.
            if (clear && earned > maxCreditNs) {
                reserveNs = minOf(maxCreditNs, reserveNs + (earned - maxCreditNs))
            }
            creditNs = minOf(maxCreditNs, earned)
        } else {
            creditNs = 0L
            reserveNs = 0L
        }
        canEarn = false
        healthyFrame = healthy
    }

    fun endFrame() {
        if (healthyFrame) {
            idleSince = clock.asLong
            canEarn = true
        }
        healthyFrame = false
        accelerate = false
    }

    private fun stalled() {
        healthyFrame = false
        creditNs = 0L
        reserveNs = 0L
        accelerate = false
    }

    override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
    override fun write(data: ByteArray, off: Int, len: Int) {
        var sent = 0
        while (sent < len) {
            // Keep the first write small so a blocked sink cancels credit.
            // Combine only chunks already due together. Preserve each chunk's
            // integer rounding and never wait for additional bytes to arrive.
            val remaining = len - sent
            var count = minOf(2360, remaining)
            var duration = if (count == 2360) chunkNs else count * 8_000_000L / kbps
            if (sent > 0 && healthyFrame) {
                while (count < remaining && count < 4 * 2360 && creditNs >= duration) {
                    val extra = minOf(2360, remaining - count)
                    count += extra
                    duration += if (extra == 2360) chunkNs else extra * 8_000_000L / kbps
                }
            }
            val delay = if (scheduled) next - clock.asLong else 0L
            if (delay > 0) sleep.accept(delay)
            val now = clock.asLong
            // Allow one millisecond of scheduler jitter without accumulating drift.
            val used = minOf(creditNs, duration)
            creditNs -= used
            // Spread the extra credit across paced writes. Never enlarge the
            // initial burst. Even with a full reserve use at most 1.25x pace.
            val extra = if (accelerate) minOf(reserveNs, (duration - used) / 5) else 0L
            reserveNs -= extra
            savedNs += extra
            next = (if (scheduled && now - next <= 1_000_000L) next else now) + duration - used - extra
            scheduled = true
            sink.write(data, off + sent, count)
            if (clock.asLong - now >= 10_000_000L) stalled()
            sent += count
        }
    }
    override fun flush() = sink.flush()
    override fun close() = sink.close()
}

internal fun ByteBuffer.copyBytes(): ByteArray = ByteArray(remaining()).also { duplicate().get(it) }

internal fun nalUnits(bytes: ByteArray): List<ByteArray> = buildList {
    visitNals(bytes) { offset, size -> add(bytes.copyOfRange(offset, offset + size)) }
}

private fun prefix(bytes: ByteArray, i: Int, limit: Int): Int {
    if (i + 2 >= limit || bytes[i].toInt() != 0 || bytes[i+1].toInt() != 0) return 0
    if (bytes[i+2].toInt() == 1) return 3
    return if (i + 3 < limit && bytes[i+2].toInt() == 0 && bytes[i+3].toInt() == 1) 4 else 0
}

private inline fun visitNals(bytes: ByteArray, limit: Int = bytes.size, emit: (Int, Int) -> Unit) {
    var start = prefix(bytes, 0, limit)
    if (start == 0) {
        if (limit > 0 && bytes.u8(0) and 31 in 1..23) {
            emit(0, limit)
            return
        }
        val buffer = ByteBuffer.wrap(bytes, 0, limit)
        while (buffer.hasRemaining()) {
            require(buffer.remaining() >= 4)
            val length = buffer.int
            require(length in 1..buffer.remaining())
            emit(buffer.position(), length)
            buffer.position(buffer.position() + length)
        }
        return
    }
    var i = start
    while (i + 2 < limit) {
        // A nonzero third byte rules out prefixes at i+1 and i+2.
        // At i itself only 00 00 01 or 00 00 00 01 can start a NAL.
        // Check four groups per loop on long stretches of compressed data.
        // Keep the low bit masked so 0 and 1 both take the exact prefix path.
        while (i + 11 < limit && bytes[i + 2].toInt() and 254 != 0 &&
            bytes[i + 5].toInt() and 254 != 0 && bytes[i + 8].toInt() and 254 != 0 &&
            bytes[i + 11].toInt() and 254 != 0) i += 12
        if (i + 2 >= limit) break
        if (bytes[i + 2].toInt() and 254 != 0) {
            i += 3
            continue
        }
        val length = prefix(bytes, i, limit)
        if (length > 0) {
            if (i > start) emit(start, i - start)
            start = i + length
            i = start
        } else i++
    }
    if (start < limit) emit(start, limit - start)
}

/** Owned by one RTMP writer. Consume only size() bytes before the next encode. */
internal class MediaPayload : ByteArrayOutputStream(16384) {
    val storage: ByteArray get() = buf
    private val writer = DataOutputStream(this)

    fun encode(packet: Packet, parameters: ByteArray? = null) {
        reset()
        if (!packet.video) {
            write(0xaf)
            write(1)
            write(packet.bytes, 0, packet.size)
            return
        }
        write(if (packet.key) 0x17 else 0x27)
        writer.writeInt(0x01000000) // AVC NAL units, zero composition offset
        if (parameters != null) {
            // avcHeader emits exactly one SPS and one PPS.
            var pos = 11
            repeat(2) {
                val size = parameters.u16(pos)
                writer.writeInt(size)
                write(parameters, pos + 2, size)
                pos += 3 + size
            }
        }
        visitNals(packet.bytes, packet.size) { offset, size ->
            if (packet.bytes.u8(offset) and 31 !in 7..9) {
                writer.writeInt(size)
                write(packet.bytes, offset, size)
            }
        }
    }
}

private fun binary(block: DataOutputStream.() -> Unit): ByteArray {
    val data = ByteArrayOutputStream()
    DataOutputStream(data).use(block)
    return data.toByteArray()
}

internal fun avcHeader(format: MediaFormat): ByteArray {
    val units = listOfNotNull(format.getByteBuffer("csd-0"), format.getByteBuffer("csd-1"))
        .flatMap { nalUnits(it.copyBytes()) }
    val sps = units.first { it.u8(0) and 31 == 7 }
    val pps = units.first { it.u8(0) and 31 == 8 }
    return binary {
        write(byteArrayOf(0x17, 0, 0, 0, 0, 1, sps[1], sps[2], sps[3], -1, -31))
        writeShort(sps.size)
        write(sps)
        writeByte(1)
        writeShort(pps.size)
        write(pps)
    }
}

private fun DataOutputStream.amf(value: Any?) {
    when (value) {
        null -> writeByte(5)
        is Number -> { writeByte(0); writeDouble(value.toDouble()) }
        is String -> { writeByte(2); writeUTF(value) }
        is Map<*, *> -> {
            writeByte(3)
            value.forEach { (name, field) ->
                writeUTF(name as String)
                amf(field)
            }
            writeShort(0)
            writeByte(9)
        }
        else -> error("AMF field")
    }
}

internal object SlateProtocol {
    private val capability = "LG-SLATE-60/1".toByteArray()
    fun offered(hello: ByteArray, offset: Int) = offset >= 0 && offset <= hello.size - capability.size &&
        capability.indices.all { hello[offset + it] == capability[it] }
    private val history = "LG-STATS/1".toByteArray()
    fun historyOffered(hello: ByteArray, offset: Int): Boolean {
        val start = offset + capability.size
        return offered(hello, offset) && start <= hello.size - history.size &&
            history.indices.all { hello[start + it] == history[it] }
    }
    private val recovery = "LG-OUTAGE-300/1".toByteArray()
    fun enable(hello: ByteArray, offset: Int): String {
        val start = offset + capability.size + history.size
        return if (historyOffered(hello, offset) && start <= hello.size - recovery.size &&
            recovery.indices.all { hello[start + it] == recovery[it] }) "lgRecover" else "lgContinue"
    }
    private val stop = "LG-STOP/1".toByteArray()
    fun scoped(hello: ByteArray, offset: Int): Boolean {
        val start = offset + capability.size + history.size + recovery.size
        return enable(hello, offset) == "lgRecover" && start <= hello.size - stop.size &&
            stop.indices.all { hello[start + it] == stop[it] }
    }
    fun request(owner: ByteArray, cancel: Boolean) = binary {
        require(owner.size == 16)
        amf(if (cancel) "lgCancel" else "lgRecover")
        write(owner)
    }
    fun report(stats: Stats) = binary {
        amf("lgStats")
        stats.performance().forEach { writeInt(it) }
    }
    fun finish(update: Boolean) = if (update) "lgBreak" else "lgEnd"
}

/** Only the protocol-speaking G1 receiver or the pinned Studio gateway.
 * No arbitrary destination URL, server redirect or client-side provider key. */
private class LabConnection(private val config: LabConfig, private val stats: Stats) : Closeable {
    private external fun tcpInfo(fd: Int, values: LongArray): Boolean
    private val payload = MediaPayload()
    private val counters = if (!BuildConfig.DEBUG) null else runCatching { System.loadLibrary("g1_present"); LongArray(7) }.getOrNull()
    private val socket = Socket()
    private val plan = config.relay
    private val closed = AtomicBoolean()
    var scoped = false
        private set
    @Volatile var continuity = false
        private set
    fun finish(update: Boolean) {
        if (continuity && !closed.get()) command(1, SlateProtocol.finish(update))
    }
    private var history = false
    private var lastReport: Long? = null
    fun report(now: Long) {
        if (!history || lastReport?.let { now - it < (if (scoped) 1_000_000_000L else 5_000_000_000L) } == true) return
        lastReport = now
        message(20, 1, 0, SlateProtocol.report(stats))
    }
    private val providers = ProviderFeedback()
    var repeated = false
    fun providerClear(now: Long) = providers.clear(now)
    fun sustained(now: Long) = providers.sustained(now)
    fun providerBusy(now: Long) = providers.busy(now)
    @Volatile private var lastReceiptNs = 0L
    private lateinit var input: DataInputStream
    private lateinit var output: BufferedOutputStream
    private val chunks = RtmpChunks()
    private var chunk = 128
    private val acknowledgements = AckWindow()
    fun overdueMs(now: Long) = acknowledgements.overdueMs(now)

    private var pacer: RelayPacer? = null
    fun beginFrame(packet: Packet, now: Long) {
        val sender = pacer ?: return
        val age = now - packet.queuedNs
        val overdue = overdueMs(now)
        val healthy = age <= 200_000_000L && now - lastReceiptNs <= 2_000_000_000L &&
            overdue <= 200 && !providerBusy(now)
        sender.beginFrame(healthy, age <= 66_000_000L && overdue == 0L && providers.clear(now), packet.key)
    }
    fun endFrame() {
        val sender = pacer ?: return
        sender.endFrame()
        if (sender.savedNs > 0) {
            stats.increment("pacedKeyframes")
            stats.increment("pacingCreditUs", sender.savedNs / 1000)
        }
    }

    fun observeSend(stats: Stats, connection: Int, slot: Long) {
        val values = counters ?: return
        if (socket.isClosed) return
        // API 29+ duplicates this FD. Close the short-lived copy before
        // the next write. Failure to read telemetry must not reset a stream.
        val available = runCatching {
            ParcelFileDescriptor.fromSocket(socket).use { tcpInfo(it.fd, values) }
        }.getOrDefault(false)
        if (available) stats.trace { "k,$slot,$connection,${values.joinToString(",")}" }
    }

    fun open(owner: ByteArray, cancelOnly: Boolean = false) {
        socket.soTimeout = 3500
        socket.tcpNoDelay = true
        socket.sendBufferSize = 128 * 1024
        val transport = plan?.grant?.identity?.connect(socket) ?: socket.apply {
            connect(InetSocketAddress(config.sink, config.sinkPort), 3500)
        }
        val sink = transport.getOutputStream()
        val paced = if (plan == null) sink else RelayPacer(sink, (config.videoRate.ceiling + 200) * 115 / 100).also { pacer = it }
        output = BufferedOutputStream(paced, 65536)
        input = DataInputStream(BufferedInputStream(transport.getInputStream()))
        output.write(3)
        output.write(ByteArray(1536))
        output.flush()
        require(input.readUnsignedByte() == 3)
        val hello = ByteArray(1536)
        input.readFully(hello)
        val expected = plan?.challenge() ?: ("G1SINK/" + config.route).toByteArray()
        if (!hello.copyOfRange(8, 8 + expected.size).contentEquals(expected)) throw RelaySessionChanged()
        input.readFully(ByteArray(1536))
        output.write(hello)
        message(1, 0, 0, byteArrayOf(0, 0, 16, 0))
        chunk = 4096
        val app = plan?.grant?.identity?.application ?: "g1-laboratory"
        val endpoint = "rtmp://${config.sink.hostAddress}:${config.sinkPort}/$app"
        val url = if (plan != null) "rtmps://studio/" + app else endpoint
        command(0, "connect", 1, mapOf("app" to app, "tcUrl" to url, "objectEncoding" to 0))
        expect("NetConnection.Connect.Success")
        command(0, "createStream", 2, null)
        expect("_result")
        command(1, "publish", 0, null, plan?.grant?.token ?: config.route, "live")
        expect("NetStream.Publish.Start")
        if (plan?.openEnded == true && SlateProtocol.offered(hello, 8 + expected.size)) {
            history = SlateProtocol.historyOffered(hello, 8 + expected.size)
            if (SlateProtocol.scoped(hello, 8 + expected.size)) {
                message(20, 1, 0, SlateProtocol.request(owner, cancelOnly))
                if (cancelOnly) {
                    require(input.readUnsignedByte() == 67)
                    return
                }
                scoped = true
            } else {
                if (cancelOnly) return
                command(1, SlateProtocol.enable(hello, 8 + expected.size))
            }
            continuity = true
        }
        if (plan != null) {
            transport.soTimeout = 9000
            lastReceiptNs = System.nanoTime()
            // SSL input availability is not a reliable read signal. Drain the
            // authenticated receipts independently of every network write.
            Thread({ receipts(transport) }, "Studio-Receipts").apply { isDaemon = true; start() }
        }
    }

    private fun receipts(transport: Socket) {
        try {
            val ack = ByteArray(16)
            while (!closed.get()) {
                input.readFully(ack)
                require(ack.u8(0) == 3 && ack.u8(4) == 0 && ack.u16(5) == 4)
                when (ack.u8(7)) {
                    3 -> acknowledgements.receipt((ack.u16(12).toLong() shl 16) + ack.u16(14))
                    4 -> {
                        require(ack.u16(12) == 0x4c47 && ack.u8(14) <= 4 && ack.u8(15) <= 4)
                        if (closed.get()) break
                        val now = System.nanoTime()
                        val levels = providers.receive(now, ack.u16(1), ack.u8(3), ack.u8(14), ack.u8(15))
                        lastReceiptNs = now
                        stats.receipt(now, ack.u8(14), ack.u8(15), levels)
                    }
                    else -> error("Unexpected relay response")
                }
            }
        } catch (_: Exception) {
            // The sending worker owns the reconnect and the bounded backoff.
        } finally {
            close()
            runCatching { transport.close() }
        }
    }

    private fun command(stream: Int, vararg fields: Any?) =
        message(20, stream, 0, binary { fields.forEach { amf(it) } })

    private fun expect(token: String) {
        repeat(6) {
            val head = ByteArray(12)
            input.readFully(head)
            require(head.u8(0) == 3)
            val length = head.u8(4) * 65536 + head.u16(5)
            require(length in 1..8192)
            val body = ByteArray(length)
            var pos = 0
            while (pos < length) {
                if (pos != 0) require(input.readUnsignedByte() == 195)
                val size = minOf(128, length - pos)
                input.readFully(body, pos, size)
                pos += size
            }
            if (head.u8(7) == 20) {
                val response = body.toString(Charsets.ISO_8859_1)
                if ("NetStream.Publish.Denied" in response) throw RelayDenied()
                require(response.contains(token))
                return
            }
        }
        error("No RTMP acknowledgement")
    }

    private var currentHeader: ByteArray? = null
    fun headers(video: ByteArray, audio: ByteArray?) {
        val meta = linkedMapOf("width" to WIDTH, "height" to HEIGHT, "framerate" to FPS,
            "videocodecid" to 7, "videodatarate" to config.videoRate.kbps)
        if (audio != null) meta.putAll(mapOf("audiocodecid" to 10, "audiosamplerate" to RATE,
            "audiodatarate" to 128, "audiochannels" to 2))
        message(18, 1, 0, binary { amf("@setDataFrame"); amf("onMetaData"); amf(meta) })
        message(9, 1, 0, video)
        currentHeader = video
        if (audio != null) message(8, 1, 0, byteArrayOf(-81, 0) + audio)
    }

    fun sample(packet: Packet, stamp: Int) {
        require(stamp >= 0)
        if (closed.get() || plan != null && System.nanoTime() - lastReceiptNs >= 8_000_000_000L)
            throw java.net.SocketTimeoutException("Relay unavailable")
        val changed = packet.avc?.takeUnless { it.contentEquals(currentHeader) }
        payload.encode(packet, changed)
        if (changed != null) currentHeader = changed
        // The writer owns its own copy now. Release before pacing or any TLS wait.
        packet.recycle()
        message(if (packet.video) 9 else 8, 1, stamp, payload.storage, payload.size())
        // The isolated server sends only byte acknowledgements after publish.
        while (plan == null && input.available() >= 16) {
            val ack = ByteArray(16)
            input.readFully(ack)
            require(ack.u8(7) == 3)
        }
    }

    private fun message(kind: Int, stream: Int, time: Int, bytes: ByteArray, size: Int = bytes.size) {
        val channel = when (kind) {
            9 -> 6
            8 -> 4
            1 -> 2
            else -> 3
        }
        chunks.write(output, channel, kind, stream, time, bytes, chunk, size)
        // Interleaved audio is immediately followed by its video frame.
        if (plan == null || kind != 8) output.flush()
        if (plan != null) {
            val continuations = (size - 1) / chunk
            val extended = if (time >= 0xffffff) 4 * (continuations + 1) else 0
            acknowledgements.wrote(size + 12 + continuations + extended, System.nanoTime())
        }
    }

    override fun close() {
        if (!closed.compareAndSet(false, true)) return
        runCatching { socket.shutdownInput() }
        runCatching { socket.shutdownOutput() }
        runCatching { socket.close() }
    }
}

/** Single writer per connection. Reuse the extended timestamp for every
 * continuation once the 24-bit timestamp saturates at 04:39:37.215. */
internal class RtmpChunks {
    private val header = ByteBuffer.allocate(16)

    fun write(output: OutputStream, channel: Int, kind: Int, stream: Int, time: Int,
              bytes: ByteArray, chunk: Int, size: Int = bytes.size) {
        require(time >= 0 && size in 1..minOf(0xffffff, bytes.size) && chunk in 64..65536)
        val extended = time >= 0xffffff
        header.putInt(0, (channel shl 24) or minOf(time, 0xffffff))
        header.putInt(4, (size shl 8) or kind)
        header.putInt(8, Integer.reverseBytes(stream))
        if (extended) header.putInt(12, time)
        val data = header.array()
        output.write(data, 0, if (extended) 16 else 12)
        output.write(bytes, 0, minOf(chunk, size))
        if (size <= chunk) return

        // The first header is consumed. Its last byte can now sit immediately
        // before the extended timestamp as the type-3 basic header.
        data[11] = (192 or channel).toByte()
        var offset = chunk
        while (offset < size) {
            if (extended) output.write(data, 11, 5) else output.write(192 or channel)
            output.write(bytes, offset, minOf(chunk, size - offset))
            offset += chunk
        }
    }
}

/** One cache per codec worker. Misses allocate exactly the current payload
 * so congestion never fills the queue with rounded-up arrays. Only a returned
 * undersized array grows to the bucket limit. Discarded packets can be GC'd
 * without losing slots or handing storage back while a reader still owns it. */
internal class EncodedBuffers(private val video: Boolean) {
    private class Bucket(val limit: Int, count: Int) {
        val free = ArrayBlockingQueue<ByteArray>(count)
    }
    private val buckets = if (video) arrayOf(
        Bucket(16384, 24), Bucket(65536, 4), Bucket(262144, 1), Bucket(524288, 1)
    ) else arrayOf(Bucket(1024, 40))

    // Consume the codec output slice before returning it to MediaCodec.
    fun copy(source: ByteBuffer, ptsUs: Long, key: Boolean): Packet {
        val size = source.remaining()
        val bucket = buckets.firstOrNull { size <= it.limit }
        val previous = bucket?.free?.poll()
        val bytes = when {
            previous == null -> ByteArray(size)
            previous.size >= size -> previous
            else -> ByteArray(bucket.limit)
        }
        source.get(bytes, 0, size)
        return Packet(video, bytes, ptsUs, key, size = size, cache = bucket?.free)
    }
}

internal class Packet(
    val video: Boolean, bytes: ByteArray, val ptsUs: Long, val key: Boolean,
    val queuedNs: Long = System.nanoTime(), val size: Int = bytes.size,
    private val cache: ArrayBlockingQueue<ByteArray>? = null
) {
    var avc: ByteArray? = null
    private var storage: ByteArray? = bytes
    val bytes get() = checkNotNull(storage)

    fun recycle() {
        val destination = cache ?: return
        val array = storage ?: return
        storage = null
        destination.offer(array)
    }

    fun discard(stats: Stats) {
        if (video) stats.increment("discardedVideo")
        recycle()
    }

    fun expired(nowNs: Long, budgetNs: Long = 2_000_000_000L) = nowNs - queuedNs > budgetNs
}

// About 73 packets/s at 30 Hz AVC + 44.1 kHz AAC. A short Wi-Fi stall must
// not force a new GOP. Also check wall age when the input rate drops.
internal class SendQueue(relay: Boolean = false) {
    companion object { const val LIMIT = 160 }
    val limit = if (relay) 2 * LIMIT else LIMIT
    val budgetNs = if (relay) 4_000_000_000L else 2_000_000_000L
    private val pending = ArrayBlockingQueue<Packet>(limit)
    val size get() = pending.size
    fun oldestMs(now: Long) = pending.peek()?.let { maxOf(0L, now - it.queuedNs) / 1_000_000L } ?: 0L
    fun offer(packet: Packet): Boolean =
        pending.peek()?.expired(packet.queuedNs, budgetNs) != true && pending.offer(packet)
    fun poll(): Packet? = pending.poll(200, TimeUnit.MILLISECONDS)
    fun clear(stats: Stats? = null) {
        if (stats == null) return pending.clear()
        val removed = ArrayList<Packet>(pending.size)
        pending.drainTo(removed)
        removed.forEach { it.discard(stats) }
    }
}

/** A congested socket may still be healthy. After discarding dependencies
 * resume only on a newly encoded IDR, keeping the original RTMP timeline. */
internal class RelayRecovery {
    private var cutoff: Long? = null
    var floorUs = Long.MIN_VALUE
        private set

    @Synchronized fun discard(nowNs: Long) { cutoff = nowNs }

    @Synchronized fun accept(packet: Packet): Boolean {
        val start = cutoff ?: return packet.ptsUs >= floorUs
        if (packet.queuedNs < start || !packet.video || !packet.key) return false
        floorUs = packet.ptsUs
        cutoff = null
        return true
    }
}

internal class Publisher(
    private val config: LabConfig, private val stats: Stats,
    private val fail: (String, Throwable) -> Unit, private val sync: () -> Unit
) : Closeable {
    private val packets = SendQueue(config.relay != null)
    private val recovery = RelayRecovery()
    private val overflows = java.util.concurrent.atomic.AtomicInteger()
    fun pressure(now: Long): Pressure? {
        val link = connection ?: return null
        if (!accepting) return null
        val overdue = link.overdueMs(now)
        return Pressure(link, maxOf(packets.oldestMs(now), overdue), overflows.get(), overdue, link.providerBusy(now),
            link.sustained(now), link.providerClear(now), link.repeated)
    }
    private val active = AtomicBoolean(true)
    @Volatile private var accepting = false
    private val requestReset = AtomicBoolean()
    @Volatile private var video: ByteArray? = null
    @Volatile private var audio: ByteArray? = null
    @Volatile private var needsAudio = true
    @Volatile private var connection: LabConnection? = null
    val canBreak get() = accepting && connection?.continuity == true
    @Volatile private var updateBreak = false
    private val owner = ByteArray(16).also { java.security.SecureRandom().nextBytes(it) }
    @Volatile private var scoped = false
    private val worker = Thread(::send, "G1-RTMP")

    fun start(hasAudio: Boolean) {
        needsAudio = hasAudio
        stats.put("sendQueueLimit", packets.limit)
        worker.start()
    }

    fun format(isVideo: Boolean, value: MediaFormat) {
        if (isVideo) video = avcHeader(value)
        else {
            val previous = audio
            val next = value.getByteBuffer("csd-0")!!.copyBytes()
            audio = next
            if (previous != null && !previous.contentEquals(next)) reset()
        }
    }

    fun offer(packet: Packet) {
        // A relay reconnect can outlast the entire latency budget. Start
        // from a fresh IDR instead of queuing through backoff and handshake.
        if (!active.get() || (config.relay != null && !accepting)) return packet.discard(stats)
        if (!packets.offer(packet)) {
            packet.discard(stats)
            overflow()
        }
        val depth = packets.size
        stats.put("sendQueue", depth)
        stats.maximum("sendQueueHighWater", depth)
    }

    private fun overflow() {
        overflows.incrementAndGet()
        stats.increment("publishOverflows")
        if (config.relay == null) {
            reset()
            return
        }
        recovery.discard(System.nanoTime())
        packets.clear(stats)
        sync()
    }

    fun reset() {
        accepting = false
        packets.clear(stats)
        requestReset.set(true)
        connection?.close()
    }

    private fun send() {
        var backoff = 350L
        var failedAttempts = 0
        val target = if (config.relay == null) "G1" else "relay"
        var number = 0
        var lastReconnect: Long? = null
        while (active.get()) {
            val link = LabConnection(config, stats)
            connection = link
            requestReset.set(false)
            try {
                if (!active.get()) break
                stats.put("publish", "Connecting to " + target)
                link.open(owner)
                scoped = link.scoped
                if (number > 0) {
                    val now = System.nanoTime()
                    link.repeated = lastReconnect?.let { now - it <= 60_000_000_000L } == true
                    lastReconnect = now
                }
                if (config.relay != null) {
                    packets.clear(stats)
                    accepting = true
                }
                number++
                stats.increment("connections")
                if (backoff != 350L || video != null) sync()
                var origin = -1L
                stats.put("sentKbps", 0)
                val sentWindow = VideoWindow()
                val audioClock = AudioOrder()
                val bufferedAudio = ArrayDeque<Packet>()
                while (active.get() && !requestReset.get()) {
                    val packet = packets.poll() ?: continue
                    if (!active.get() || requestReset.get()) {
                        packet.discard(stats)
                        break
                    }
                    if (packet.expired(System.nanoTime(), packets.budgetNs)) {
                        packet.discard(stats)
                        overflow()
                        if (config.relay == null) break
                        continue
                    }
                    if (!recovery.accept(packet)) {
                        packet.discard(stats)
                        continue
                    }
                    if (!packet.video) {
                        // Audio is decoded ahead of the scheduled video presentation.
                        // Preserve preroll and interleave it against actual video PTS.
                        if (bufferedAudio.size >= 64) {
                            bufferedAudio.removeFirst()
                            stats.increment("audioPrerollEvictions")
                        }
                        bufferedAudio.addLast(packet)
                        continue
                    }
                    if (origin < 0) {
                        if (!packet.key || video == null || (needsAudio && audio == null)) {
                            packet.discard(stats)
                            continue
                        }
                        link.headers(packet.avc ?: video!!, audio)
                        origin = packet.ptsUs
                        stats.put("publish", "Sending to " + target)
                    }
                    if (packet.ptsUs < origin) {
                        packet.discard(stats)
                        continue
                    }
                    val before = System.nanoTime()
                    try {
                        link.beginFrame(packet, before)
                        while (bufferedAudio.isNotEmpty() && bufferedAudio.first().ptsUs <= packet.ptsUs) {
                            val sample = bufferedAudio.removeFirst()
                            if (sample.ptsUs >= maxOf(origin, recovery.floorUs)) {
                                val stamp = audioClock.next(sample.ptsUs - origin)
                                if (stamp < 0) {
                                    sample.recycle()
                                    stats.increment("audioOverlapPackets")
                                    continue
                                }
                                link.sample(sample, stamp)
                                stats.increment("sentAudio")
                            }
                        }
                        stats.put("interleaveQueue", bufferedAudio.size)
                        link.sample(packet, ((packet.ptsUs - origin + 500) / 1000).toInt())
                        link.endFrame()
                        link.report(before)
                        stats.increment("sentVideo")
                        stats.increment("sentVideoBytes", packet.size.toLong())
                        val targetKbps = stats.targetKbps
                        sentWindow.sample(System.nanoTime(), packet.size, targetKbps)?.let {
                            stats.videoRate("sentKbps", targetKbps, it)
                        }
                    } finally {
                        // Include failed calls. A socket write can block through a reset.
                        val after = System.nanoTime()
                        val slot = (packet.ptsUs * FPS + 500_000L) / 1_000_000L
                        if (BuildConfig.DEBUG && (after - before >= 50_000_000L || slot % 30 == 0L)) {
                            stats.trace { "n,$slot,$before,$after" }
                            link.observeSend(stats, number, slot)
                        }
                    }
                    if (packet.ptsUs - origin > 3_000_000L) {
                        backoff = 350
                        failedAttempts = 0
                    }
                }
            } catch (exception: Exception) {
                if (active.get()) {
                    stats.increment(when (exception) {
                        is RelayDenied -> "relayDenied"
                        is RelaySessionChanged -> "relaySessionChanged"
                        is java.net.SocketTimeoutException -> "relayTimeouts"
                        is java.io.IOException -> "relayIoErrors"
                        else -> "relayProtocolErrors"
                    })
                    stats.increment("publishRetries")
                    stats.put("publish", "Reconnecting to relay")
                    stats.increment(if (exception is javax.net.ssl.SSLHandshakeException)
                        "relayHandshakeFailures" else "relayTransportFailures")
                    failedAttempts++
                    if (config.relay != null && !SignalRecovery.retryRelay(
                            config.relay.openEnded, failedAttempts, exception)) {
                        fail("checkRelay", exception)
                        break
                    }
                }
            } finally {
                accepting = false
                // Only this worker may write to the buffered RTMP transport.
                if (!active.get()) {
                    runCatching { link.finish(updateBreak) }
                }
                link.close()
                connection = null
                packets.clear(stats)
                if (config.relay != null) stats.receipt(0, 0, 0)
            }
            if (active.get()) {
                runCatching { Thread.sleep(backoff) }
                backoff = minOf(4000, backoff * 2)
            }
        }
    }

    // No media, no reconnect loop. A lost END (including a stop in backoff)
    // must not leave a five-minute slate or cancel a newer TV session.
    private fun confirmStop() {
        worker.join(2200)
        if (!scoped) return
        for (delay in listOf(250L, 1100L, 3200L)) {
            Thread.sleep(delay)
            try {
                LabConnection(config, stats).use { it.open(owner, cancelOnly = true) }
                return
            } catch (_: java.io.IOException) {
                stats.increment("stopRetries")
            } catch (_: Exception) {
                return
            }
        }
    }

    @Synchronized fun cancel(update: Boolean = false) {
        if (!active.get()) return
        updateBreak = update
        active.set(false)
        packets.clear(stats)
        if (!update && config.relay?.openEnded == true) {
            Thread(::confirmStop, "Relay-Cancel").apply { isDaemon = true; start() }
        }
        val current = connection
        if (current?.continuity == true) {
            // Let an in-flight frame finish and the writer send its final command.
            // Bound a blocked write without waiting on the Android UI thread.
            Thread({
                worker.join(1500)
                if (worker.isAlive) current.close()
            }, "Relay-Stop").apply { isDaemon = true; start() }
        } else {
            current?.close()
            worker.interrupt()
        }
    }

    override fun close() {
        cancel()
        if (worker.isAlive) worker.join(2000)
    }
}
