package app.wavelength.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Runs the party while the phone is locked or in another app: captures the phone's sound (CaptureBridge)
 * and runs the Wavelength server (wavelength_android.py, with Chaquopy) on port 8765.
 */
class HostService : Service() {

    companion object {
        const val PORT = 8765
        const val ACTION_START = "app.wavelength.android.START"
        const val ACTION_STOP = "app.wavelength.android.STOP"
        const val EXTRA_RESULT_CODE = "resultCode"
        const val EXTRA_DATA = "data"
        private const val CHANNEL = "party"
        private const val TAG = "Wavelength"

        /** True while the server thread is running. */
        @Volatile var serving = false
            private set
        @Volatile var lastError: String? = null
            private set
    }

    private var projection: MediaProjection? = null
    private var server: Thread? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopParty()
            return START_NOT_STICKY
        }
        startForeground(1, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        val code = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        @Suppress("DEPRECATION")
        val data: Intent? = intent?.getParcelableExtra(EXTRA_DATA)
        if (data != null) startCapture(code, data)
        keepAwake()
        startServer()
        return START_NOT_STICKY
    }

    private fun startCapture(code: Int, data: Intent) {
        try {
            val mpm = getSystemService(MediaProjectionManager::class.java)
            val p = mpm.getMediaProjection(code, data) ?: return
            p.registerCallback(object : MediaProjection.Callback() {
                override fun onStop() {             // the person stopped sharing from the status bar
                    Log.i(TAG, "Sharing stopped")
                    CaptureBridge.stop()
                }
            }, Handler(Looper.getMainLooper()))
            projection = p
            CaptureBridge.start(p)
        } catch (e: Exception) {
            Log.e(TAG, "Couldn't capture this phone's sound", e)
            lastError = "Couldn't capture this phone's sound: ${e.message}"
        }
    }

    private fun startServer() {
        if (server?.isAlive == true) return
        lastError = null
        serving = true                  // from now, so the panel waits instead of reading an old error
        val web = copyWebPages()
        val data = File(filesDir, "data").apply { mkdirs() }
        val share = File(getExternalFilesDir(null) ?: filesDir, "Wavelength Shared").apply { mkdirs() }
        server = Thread({
            try {
                if (!Python.isStarted()) Python.start(AndroidPlatform(this))
                Python.getInstance().getModule("wavelength_android")
                    .callAttr("run", PORT, data.path, share.path, web.path, deviceName())
            } catch (e: Throwable) {
                Log.e(TAG, "The server stopped", e)
                lastError = e.message
            } finally {
                serving = false
            }
        }, "wavelength-server").apply { start() }
    }

    /** The pages ship as app assets; the server reads them from a real folder. */
    private fun copyWebPages(): File {
        val dir = File(filesDir, "web")
        dir.mkdirs()
        for (name in assets.list("web").orEmpty()) {
            assets.open("web/$name").use { input -> File(dir, name).outputStream().use { input.copyTo(it) } }
        }
        return dir
    }

    private fun deviceName(): String =
        Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER} ${Build.MODEL}".trim()

    private fun keepAwake() {
        if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Wavelength:party").apply { acquire() }
        }
        if (wifiLock == null) {
            @Suppress("DEPRECATION")
            wifiLock = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
                .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "Wavelength:party").apply { acquire() }
        }
    }

    private fun stopParty() {
        try {
            if (Python.isStarted()) Python.getInstance().getModule("wavelength_android").callAttr("stop")
        } catch (e: Throwable) {
            Log.w(TAG, "Couldn't stop the server cleanly", e)
        }
        CaptureBridge.stop()
        projection?.stop()
        projection = null
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        wifiLock?.let { if (it.isHeld) it.release() }
        wifiLock = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        CaptureBridge.stop()
        projection?.stop()
        super.onDestroy()
    }

    private fun notification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Party", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, HostService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_wave)
            .setContentTitle("Wavelength party is on")
            .setContentText("Guests hear this phone's sound. Tap to see who's in.")
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .setOngoing(true)
            .build()
    }
}
