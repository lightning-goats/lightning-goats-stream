package org.lightninggoats.shield

import java.io.BufferedInputStream
import java.io.Closeable
import java.io.DataInputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

/** Interleaved TCP only. Credentials never enter a URI, exception or log. */
internal class Rtsp(
    private val config: LabConfig, private val timeline: Timeline, private val stats: Stats,
    private val ready: (List<InputTrack>) -> Unit, private val packet: (InputTrack, AccessUnit) -> Unit
) : Closeable {
    private val socket = Socket()
    private val uri = "rtsp://${config.camera.hostAddress}:${config.port}${config.path}"
    private var session = ""
    private var challenge = ""
    private var sequence = 0
    private var nonceCount = 0
    private lateinit var input: DataInputStream
    private val running = AtomicBoolean(true)
    @Volatile private var firstCompleteVideo = 0L
    @Volatile private var lastCompleteVideo = 0L

    // GL clock checks independently of RTSP reads, including audio-only trickles.
    fun checkVideo(now: Long, lastImage: Long) {
        val frozen = CameraRecovery.frozen(firstCompleteVideo, lastImage, now)
        if ((CameraRecovery.stalled(lastCompleteVideo, now) || frozen) && running.compareAndSet(true, false)) {
            if (frozen) stats.increment("decoderWatchdogs")
            stats.increment("cameraWatchdogs")
            runCatching { socket.close() }
        }
    }

    private val earlyPackets = ArrayDeque<Pair<Int, ByteArray>>()

    fun play() {
        socket.tcpNoDelay = true
        socket.soTimeout = 5000
        socket.connect(InetSocketAddress(config.camera, config.port), 5000)
        input = DataInputStream(BufferedInputStream(socket.getInputStream(), 128 * 1024))
        request("OPTIONS", uri)
        val describe = request("DESCRIBE", uri, "Accept: application/sdp\r\n")
        val tracks = parseSdp(describe.body)
        stats.put("rtspVideo", tracks.first().codec)
        stats.put("rtspAudio", tracks.getOrNull(1)?.codec ?: "absent")
        stats.put("rtspAudioRate", tracks.getOrNull(1)?.rate)
        stats.put("rtspChannels", tracks.getOrNull(1)?.channels)
        stats.put("parameterSets", tracks.first().config.size)
        // Keep only whitelisted SDP fields. Session, origin and control strings
        // can carry private network identifiers or embedded credentials.
        val sdp = org.json.JSONArray()
        for (track in tracks) {
            val safe = org.json.JSONObject().put("codec", track.codec).put("payload", track.payload)
                .put("rate", track.rate).put("configBytes", track.config.sumOf { it.size })
            if (!track.video) safe.put("channels", track.channels)
            for (field in listOf("packetization-mode", "profile-level-id", "sizelength", "indexlength",
                    "indexdeltalength", "mode")) {
                val value = track.params[field] ?: continue
                if (value.matches(Regex("[0-9A-Fa-f]{1,12}|AAC-hbr", RegexOption.IGNORE_CASE))) safe.put(field, value)
            }
            sdp.put(safe)
        }
        stats.put("sdp", sdp)
        ready(tracks)
        val readers = mutableMapOf<Int, RtpReader>()
        val controls = mutableMapOf<String, RtpReader>()
        val base = describe.headers["content-base"] ?: uri
        for ((i, track) in tracks.withIndex()) {
            val target = when {
                track.control.startsWith("rtsp://") -> track.control
                track.control.startsWith("/") -> uri.substringBefore(config.path) + track.control
                else -> base.trimEnd('/') + "/" + track.control
            }
            require(target.none { it.isISOControl() } && '@' !in target)
            val setup = request("SETUP", target, "Transport: RTP/AVP/TCP;unicast;interleaved=${2*i}-${2*i+1}\r\n")
            session = setup.headers["session"]?.substringBefore(';')?.trim() ?: session
            require(session.isNotBlank() && session.none { it.isISOControl() })
            val channel = setup.headers["transport"]?.substringAfter("interleaved=", "")
                ?.substringBefore('-')?.toIntOrNull() ?: (2*i)
            val reader = RtpReader(track, timeline, stats) {
                if (track.video) {
                    lastCompleteVideo = System.nanoTime()
                    if (firstCompleteVideo == 0L) firstCompleteVideo = lastCompleteVideo
                }
                packet(track, it)
            }
            readers[channel] = reader
            controls[target] = reader
        }
        val play = request("PLAY", uri)
        val offset = timeline.inputEpochUs()
        for (part in play.headers["rtp-info"].orEmpty().split(',')) {
            val params = part.split(';').associate { it.substringBefore('=').trim().lowercase() to it.substringAfter('=') }
            val stamp = params["rtptime"]?.toLongOrNull() ?: continue
            val url = params["url"] ?: continue
            controls[url]?.time?.reset(stamp.toInt(), offset)
        }
        while (earlyPackets.isNotEmpty()) {
            val (channel, bytes) = earlyPackets.removeFirst()
            readers[channel]?.receive(bytes, bytes.size)
        }
        val data = ByteArray(65536)
        var lastKeepalive = System.nanoTime()
        var lastVideo = lastKeepalive
        while (running.get()) {
            val code = input.readUnsignedByte()
            if (code == 36) {
                val channel = input.readUnsignedByte()
                val size = input.readUnsignedShort()
                input.readFully(data, 0, size)
                val reader = readers[channel]
                reader?.receive(data, size)
                if (reader?.track?.video == true) lastVideo = System.nanoTime()
            } else {
                val status = response(code).code
                if (status == 401 || status == 403) throw AccessDenied()
            }
            val now = System.nanoTime()
            if (now - lastVideo > 5_000_000_000L) error("Stale video")
            if (now - lastKeepalive > 12_000_000_000L) {
                send("OPTIONS", uri)
                lastKeepalive = now
            }
        }
    }

    override fun close() {
        running.set(false)
        runCatching { socket.close() }
    }

    class AccessDenied : Exception()
    private class Response(val code: Int, val headers: Map<String, String>, val body: String)

    private fun request(method: String, target: String, extra: String = ""): Response {
        send(method, target, extra)
        var reply = readReply()
        if (reply.code == 401 && config.user.isNotBlank()) {
            challenge = reply.headers["www-authenticate"] ?: throw AccessDenied()
            nonceCount = 0
            send(method, target, extra)
            reply = readReply()
        }
        if (reply.code == 401 || reply.code == 403) throw AccessDenied()
        stats.put("rtspCode", reply.code)
        require(reply.code == 200)
        return reply
    }

    private fun send(method: String, target: String, extra: String = "") {
        val request = buildString {
            append("$method $target RTSP/1.0\r\nCSeq: ${++sequence}\r\n")
            append("User-Agent: G1-Probe/1.1\r\n")
            if (session.isNotEmpty()) append("Session: $session\r\n")
            if (challenge.isNotEmpty()) append("Authorization: ${authorization(method, target)}\r\n")
            append(extra)
            append("\r\n")
        }
        socket.getOutputStream().write(request.toByteArray())
    }

    private fun readReply(): Response {
        // Some RTSP servers start sending their first access unit before the PLAY response.
        // Keep these packets until RTP-Info supplies the clock origins.
        var code = input.readUnsignedByte()
        while (code == 36 || code == 13 || code == 10) {
            if (code == 36) {
                require(earlyPackets.size < 256 && earlyPackets.sumOf { it.second.size } < 2_000_000)
                val channel = input.readUnsignedByte()
                val bytes = ByteArray(input.readUnsignedShort())
                input.readFully(bytes)
                earlyPackets.addLast(channel to bytes)
            }
            code = input.readUnsignedByte()
        }
        return response(code)
    }

    private fun response(initial: Int): Response {
        require(initial == 'R'.code)
        val text = StringBuilder("R")
        while (!text.endsWith("\r\n\r\n")) {
            require(text.length < 16384)
            text.append(input.readUnsignedByte().toChar())
        }
        val lines = text.toString().split("\r\n")
        val headers = lines.drop(1).filter { ':' in it }
            .associate { it.substringBefore(':').lowercase() to it.substringAfter(':').trim() }
        val length = headers["content-length"]?.toInt() ?: 0
        require(length in 0..65536)
        val body = ByteArray(length)
        input.readFully(body)
        return Response(lines.first().split(' ')[1].toInt(), headers, body.toString(Charsets.UTF_8))
    }

    private fun authorization(method: String, target: String): String {
        if (challenge.startsWith("Basic ", true)) {
            val raw = "${config.user}:${config.password}".toByteArray()
            return "Basic " + Base64.getEncoder().encodeToString(raw)
        }
        require(challenge.startsWith("Digest ", true))
        val fields = Regex("""(\w+)=(?:"([^"]*)"|([^, ]+))""").findAll(challenge)
            .associate { it.groupValues[1].lowercase() to it.groupValues[2].ifEmpty { it.groupValues[3] } }
        val realm = fields.getValue("realm")
        val nonce = fields.getValue("nonce")
        val algorithm = fields.getOrDefault("algorithm", "MD5").uppercase()
        require(algorithm == "MD5" || algorithm == "SHA-256")
        fun hash(value: String) = MessageDigest.getInstance(algorithm).digest(value.toByteArray())
            .joinToString("") { "%02x".format(it) }
        fun quote(value: String) = "\"" + value.replace("\\", "\\\\").replace("\"", "\\\"") + "\""
        val a1 = hash("${config.user}:$realm:${config.password}")
        val a2 = hash("$method:$target")
        val args = mutableListOf("username=${quote(config.user)}", "realm=${quote(realm)}",
            "nonce=${quote(nonce)}", "uri=${quote(target)}")
        val response = if (fields.containsKey("qop")) {
            require("auth" in fields.getValue("qop").split(',').map(String::trim))
            val cnonce = UUID.randomUUID().toString().replace("-", "")
            val count = (++nonceCount).toString(16).padStart(8, '0')
            args += listOf("qop=auth", "nc=$count", "cnonce=${quote(cnonce)}")
            hash("$a1:$nonce:$count:$cnonce:auth:$a2")
        } else hash("$a1:$nonce:$a2")
        args.add("response=${quote(response)}")
        if ("algorithm" in fields) args.add("algorithm=$algorithm")
        fields["opaque"]?.let { args.add("opaque=${quote(it)}") }
        return "Digest " + args.joinToString(", ")
    }
}
