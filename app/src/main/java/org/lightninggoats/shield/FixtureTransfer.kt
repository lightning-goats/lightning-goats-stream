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

/** A supervised fixture upload for B-encode. No camera, boot task, playback or wake lock. */
class FixtureTransfer : Service() {
    companion object {
        private const val CHANNEL = "fixture-transfer"
        private const val STOP = "org.lightninggoats.shield.STOP_FIXTURE"
        private var pending: Program? = null

        // Both endpoints run on the main looper in the same process. Nothing
        // sensitive is put in the Intent or persisted for a process restart.
        internal fun launch(context: Context, program: Program) {
            check(pending == null)
            pending = program
            try {
                context.startForegroundService(Intent(context, FixtureTransfer::class.java))
            } catch (e: Exception) {
                pending = null
                throw e
            }
        }
    }

    private var owner: Program? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP) {
            owner?.stop()
            return START_NOT_STICKY
        }
        val program = pending
        pending = null
        if (program == null || owner != null) {
            if (owner == null) stopSelf()
            return START_NOT_STICKY
        }
        owner = program
        val manager = getSystemService(NotificationManager::class.java)!!
        manager.createNotificationChannel(NotificationChannel(
            CHANNEL, "G1 fixture uploads", NotificationManager.IMPORTANCE_LOW
        ))
        val stop = PendingIntent.getService(this, 0, Intent(this, FixtureTransfer::class.java).setAction(STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle(getString(R.string.app_name))
            .setContentText("Sending the synthetic test to the private receiver")
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
        startForeground(11, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        program.stats.put("supervisedUpload", true)
        program.start()
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        owner?.stop()
        owner = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }
}
