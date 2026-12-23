package org.lightninggoats.shield

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import java.util.UUID

/** Foreground upload for a single TV-confirmed relay session. No credentials,
 * automatic resume or control of another session through a stale Stop action. */
class BroadcastTransfer : Service() {
    internal class Session(val lab: Boolean, var ready: (() -> Unit)?, val stop: () -> Unit) {
        val id = UUID.randomUUID().toString()
        var active = false

        fun launch(context: Context) {
            check(current == null)
            current = this
            try {
                checkNotNull(context.startForegroundService(Intent(context, BroadcastTransfer::class.java)
                    .putExtra("session", id)))
            } catch (e: RuntimeException) {
                current = null
                throw e
            }
        }

        fun release(context: Context) {
            if (current !== this) return
            current = null
            ready = null
            active = false
            context.stopService(Intent(context, BroadcastTransfer::class.java))
        }
    }

    companion object {
        private var current: Session? = null // main looper only
        private const val CHANNEL = "stream-upload"
    }

    private var owner: Session? = null
    private var cpu: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val session = current
        if (session == null) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        if (intent?.getStringExtra("session") != session.id) return START_NOT_STICKY
        if (intent.action == "stop") {
            session.stop()
            return START_NOT_STICKY
        }
        if (owner === session) return START_NOT_STICKY
        owner = session
        try {
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(NotificationChannel(
                CHANNEL, "Broadcasts", NotificationManager.IMPORTANCE_LOW))
            val stop = PendingIntent.getService(this, 0,
                Intent(this, BroadcastTransfer::class.java).setAction("stop")
                    .setIdentifier(session.id).putExtra("session", session.id), PendingIntent.FLAG_IMMUTABLE)
            val notification = Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(if (session.lab) "Private receiver test" else "Broadcasting video and camera audio")
                .setOngoing(true)
                .addAction(Notification.Action.Builder(null, "Stop", stop).build()).build()
            startForeground(12, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            cpu = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "LightningGoats:Upload")
            refresh()
            session.active = true
            val begin = checkNotNull(session.ready)
            session.ready = null
            begin()
        } catch (_: RuntimeException) {
            session.stop()
        }
        return START_NOT_STICKY
    }

    private val handler = android.os.Handler(android.os.Looper.getMainLooper())
    private fun refresh() {
        if (owner == null || owner !== current) return
        cpu?.apply {
            setReferenceCounted(false)
            acquire(120_000L)
        }
        handler.postDelayed(::refresh, 60_000L)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        owner?.stop()
        stopSelf(startId)
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        if (cpu?.isHeld == true) cpu?.release()
        if (owner != null && owner === current) owner?.stop()
        owner = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }
}
