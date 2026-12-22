package org.lightninggoats.shield

import android.net.LocalServerSocket
import android.net.LocalSocket
import android.os.Handler
import android.os.Looper
import android.system.Os
import android.system.OsConstants
import java.io.IOException
import org.json.JSONObject
import java.io.Closeable
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** Debug commands over a device-scoped ADB forward. One control connection owns the run. */
internal class Control(
    private val action: (JSONObject) -> JSONObject, private val disconnected: () -> Unit
) : Closeable {
    private val active = AtomicBoolean(true)
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var listener: LocalServerSocket? = null
    @Volatile private var client: LocalSocket? = null

    private fun bind(): LocalServerSocket? {
        // A TV launcher start can replace an existing activity before Android
        // finishes destroying its old window. Allow that listener to release.
        repeat(80) {
            if (!active.get()) return null
            try {
                return LocalServerSocket("org.lightninggoats.shield.poc.g1")
            } catch (_: IOException) {
                Thread.sleep(50)
            }
        }
        return null
    }

    fun start() {
        Thread({
            try {
                val server = bind() ?: return@Thread
                listener = server
                while (active.get()) {
                    val connection = server.accept()
                    client = connection
                    connection.use { socket ->
                        if (!active.get()) return@use
                        // adbd on a stock Shield runs as the Android shell user.
                        if (socket.peerCredentials.uid != 2000) return@use
                        try {
                            communicate(socket)
                        } catch (_: Exception) {
                            // Do not log the control request, exception text or credentials.
                        } finally {
                            main.post(disconnected)
                        }
                    }
                    client = null
                }
            } catch (_: Exception) {
                if (active.get()) main.post(disconnected)
            } finally {
                runCatching { listener?.close() }
            }
        }, "G1-ADB").start()
    }

    private fun communicate(socket: LocalSocket) {
        socket.soTimeout = 30000
        val source = socket.inputStream.bufferedReader()
        val output = socket.outputStream.bufferedWriter()
        while (active.get()) {
            val line = StringBuilder()
            while (true) {
                val ch = source.read()
                if (ch < 0) return
                if (ch == 10) break
                require(line.length < 8192)
                line.append(ch.toChar())
            }
            val request = JSONObject(line.toString())
            val task = FutureTask { action(request) }
            main.post(task)
            val response = task.get(8, TimeUnit.SECONDS)
            output.write(response.toString())
            output.newLine()
            output.flush()
        }
    }

    override fun close() {
        active.set(false)
        // close alone may leave another thread blocked in accept/read.
        runCatching { client?.shutdownInput() }
        runCatching { client?.shutdownOutput() }
        runCatching { client?.close() }
        runCatching { listener?.fileDescriptor?.let { Os.shutdown(it, OsConstants.SHUT_RDWR) } }
        runCatching { listener?.close() }
    }
}
