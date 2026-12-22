package org.lightninggoats.shield

import android.media.MediaFormat
import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.DataOutputStream
import java.nio.ByteBuffer
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

internal fun ByteBuffer.copyBytes(): ByteArray = ByteArray(remaining()).also { duplicate().get(it) }

internal fun nalUnits(bytes: ByteArray): List<ByteArray> {
    fun prefix(i: Int): Int {
        if (i + 2 >= bytes.size || bytes[i].toInt() != 0 || bytes[i+1].toInt() != 0) return 0
        if (bytes[i+2].toInt() == 1) return 3
        return if (i + 3 < bytes.size && bytes[i+2].toInt() == 0 && bytes[i+3].toInt() == 1) 4 else 0
    }
    if (prefix(0) == 0) {
        if (bytes.isNotEmpty() && bytes.u8(0) and 31 in 1..23) return listOf(bytes)
        val buffer = ByteBuffer.wrap(bytes)
        return buildList {
            while (buffer.hasRemaining()) {
                val length = buffer.int
                require(length in 1..buffer.remaining())
                add(ByteArray(length).also { buffer.get(it) })
            }
        }
    }
    val result = mutableListOf<ByteArray>()
    var start = prefix(0)
    var i = start
    while (i < bytes.size) {
        val length = prefix(i)
        if (length > 0) {
            if (i > start) result.add(bytes.copyOfRange(start, i))
            start = i + length
            i = start
        } else i++
    }
    if (start < bytes.size) result.add(bytes.copyOfRange(start, bytes.size))
    return result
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

private fun DataOutputStream.u24(number: Int) {
    writeByte(number shr 16)
    writeShort(number)
}

/** Intentionally interoperates only with tools/receiver.py. No arbitrary destination URL. */
private class LabConnection(private val config: LabConfig, stats: Stats) : Closeable {
    private val link = MediaSocket(config, stats, receiver = true)
    private lateinit var input: DataInputStream
    private lateinit var output: DataOutputStream
    private var chunk = 128

    fun open() {
        val socket = link.open(3500)
        output = DataOutputStream(BufferedOutputStream(socket.getOutputStream(), 65536))
        input = DataInputStream(BufferedInputStream(socket.getInputStream()))
        output.writeByte(3)
        output.write(ByteArray(1536))
        output.flush()
        require(input.readUnsignedByte() == 3)
        val hello = ByteArray(1536)
        input.readFully(hello)
        val expected = ("G1SINK/" + config.route).toByteArray()
        require(hello.copyOfRange(8, 8 + expected.size).contentEquals(expected))
        input.readFully(ByteArray(1536))
        output.write(hello)
        message(1, 0, 0, byteArrayOf(0, 0, 16, 0))
        chunk = 4096
        val app = "g1-laboratory"
        val endpoint = "rtmp://${config.sink.hostAddress}:${config.sinkPort}/$app"
        command(0, "connect", 1, mapOf("app" to app, "tcUrl" to endpoint, "objectEncoding" to 0))
        expect("NetConnection.Connect.Success")
        command(0, "createStream", 2, null)
        expect("_result")
        command(1, "publish", 0, null, config.route, "live")
        expect("NetStream.Publish.Start")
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
                require(body.toString(Charsets.ISO_8859_1).contains(token))
                return
            }
        }
        error("No RTMP acknowledgement")
    }

    fun headers(video: ByteArray, audio: ByteArray?) {
        val meta = linkedMapOf("width" to WIDTH, "height" to HEIGHT, "framerate" to FPS,
            "videocodecid" to 7, "videodatarate" to 3000)
        if (audio != null) meta.putAll(mapOf("audiocodecid" to 10, "audiosamplerate" to RATE,
            "audiodatarate" to 128, "audiochannels" to 2))
        message(18, 1, 0, binary { amf("@setDataFrame"); amf("onMetaData"); amf(meta) })
        message(9, 1, 0, video)
        if (audio != null) message(8, 1, 0, byteArrayOf(-81, 0) + audio)
    }

    fun sample(packet: Packet, stamp: Int) {
        require(stamp in 0 until 0xffffff)
        if (packet.video) {
            val frame = binary {
                writeByte(if (packet.key) 0x17 else 0x27)
                write(byteArrayOf(1, 0, 0, 0))
                for (nal in nalUnits(packet.bytes)) {
                    if (nal.u8(0) and 31 in 7..9) continue
                    writeInt(nal.size)
                    write(nal)
                }
            }
            message(9, 1, stamp, frame)
        } else {
            message(8, 1, stamp, byteArrayOf(-81, 1) + packet.bytes)
        }
        // The isolated server sends only byte acknowledgements after publish.
        while (input.available() >= 16) {
            val ack = ByteArray(16)
            input.readFully(ack)
            require(ack.u8(7) == 3)
        }
    }

    private fun message(kind: Int, stream: Int, time: Int, bytes: ByteArray) {
        val channel = when (kind) {
            9 -> 6
            8 -> 4
            1 -> 2
            else -> 3
        }
        output.writeByte(channel)
        output.u24(time)
        output.u24(bytes.size)
        output.writeByte(kind)
        output.writeInt(Integer.reverseBytes(stream))
        var offset = 0
        while (offset < bytes.size) {
            if (offset > 0) output.writeByte(192 or channel)
            val length = minOf(chunk, bytes.size - offset)
            output.write(bytes, offset, length)
            offset += length
        }
        output.flush()
    }

    override fun close() {
        link.close()
    }
}

internal class Packet(val video: Boolean, val bytes: ByteArray, val ptsUs: Long, val key: Boolean)

internal class Publisher(
    private val config: LabConfig, private val stats: Stats, private val sync: () -> Unit
) : Closeable {
    private val packets = ArrayBlockingQueue<Packet>(90)
    private val active = AtomicBoolean(true)
    private val requestReset = AtomicBoolean()
    @Volatile private var reconnecting = false
    @Volatile private var video: ByteArray? = null
    @Volatile private var audio: ByteArray? = null
    @Volatile private var needsAudio = true
    @Volatile private var connection: LabConnection? = null
    private val worker = Thread(::send, "G1-RTMP")

    fun start(hasAudio: Boolean) {
        needsAudio = hasAudio
        worker.start()
    }

    fun format(isVideo: Boolean, value: MediaFormat) {
        if (isVideo) video = avcHeader(value)
        else audio = value.getByteBuffer("csd-0")!!.copyBytes()
    }

    fun offer(packet: Packet) {
        // Preserve initial audio preroll, but never let media from an outage
        // back up behind a reconnect or overflow the queue while waiting.
        if (reconnecting) {
            stats.increment("discardedWhileReconnecting")
            return
        }
        if (!packets.offer(packet)) {
            stats.increment("publishOverflows")
            reset()
        }
        stats.put("sendQueue", packets.size)
    }

    fun reset() {
        reconnecting = true
        packets.clear()
        requestReset.set(true)
        connection?.close()
    }

    private fun send() {
        var backoff = 350L
        while (active.get()) {
            val link = LabConnection(config, stats)
            connection = link
            requestReset.set(false)
            try {
                stats.put("publish", "Connecting to G1")
                link.open()
                if (requestReset.get() || !active.get()) continue
                reconnecting = false
                stats.increment("connections")
                if (backoff != 350L || video != null) sync()
                var origin = -1L
                val bufferedAudio = ArrayDeque<Packet>()
                while (active.get() && !requestReset.get()) {
                    val packet = packets.poll(200, TimeUnit.MILLISECONDS) ?: continue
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
                        if (!packet.key || video == null || (needsAudio && audio == null)) continue
                        link.headers(video!!, audio)
                        origin = packet.ptsUs
                        stats.put("publish", "Sending to G1")
                    }
                    if (packet.ptsUs < origin) continue
                    while (bufferedAudio.isNotEmpty() && bufferedAudio.first().ptsUs <= packet.ptsUs) {
                        val sample = bufferedAudio.removeFirst()
                        if (sample.ptsUs >= origin) {
                            link.sample(sample, ((sample.ptsUs - origin + 500) / 1000).toInt())
                            stats.increment("sentAudio")
                        }
                    }
                    stats.put("interleaveQueue", bufferedAudio.size)
                    link.sample(packet, ((packet.ptsUs - origin + 500) / 1000).toInt())
                    stats.increment("sentVideo")
                    if (packet.ptsUs - origin > 3_000_000L) backoff = 350
                }
            } catch (exception: Exception) {
                if (active.get()) {
                    stats.increment("publishRetries")
                    stats.put("publish", "Retry " + exception.javaClass.simpleName)
                }
            } finally {
                reconnecting = true
                link.close()
                connection = null
                packets.clear()
                stats.put("sendQueue", 0)
                stats.put("interleaveQueue", 0)
            }
            if (active.get()) {
                runCatching { Thread.sleep(backoff) }
                backoff = minOf(4000, backoff * 2)
            }
        }
    }

    override fun close() {
        active.set(false)
        connection?.close()
        worker.interrupt()
        if (worker.isAlive) worker.join(2000)
    }
}
