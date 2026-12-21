package app.wavelength.android

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.util.Log

/**
 * What this phone plays (music, video, games), as 16-bit stereo PCM at 48 kHz.
 *
 * Kotlin starts and stops the capture; the Python server pulls blocks with read() from its own thread
 * (app/adapters/android/system_audio.py). Apps that opt out of capture come through silent.
 */
object CaptureBridge {
    const val RATE = 48000
    private const val TAG = "Wavelength"

    @Volatile private var record: AudioRecord? = null

    @JvmStatic
    fun isCapturing(): Boolean = record?.recordingState == AudioRecord.RECORDSTATE_RECORDING

    /** Blocks until n bytes are ready. Empty when capture isn't running or has just stopped. */
    @JvmStatic
    fun read(n: Int): ByteArray {
        val r = record ?: return ByteArray(0)
        val buf = ByteArray(n)
        var off = 0
        while (off < n) {
            val got = try { r.read(buf, off, n - off) } catch (e: Exception) { -1 }
            if (got <= 0) return ByteArray(0)
            off += got
        }
        return buf
    }

    @SuppressLint("MissingPermission")     // MainActivity asks for RECORD_AUDIO before starting
    fun start(projection: MediaProjection) {
        stop()
        val config = AudioPlaybackCaptureConfiguration.Builder(projection)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()
        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setSampleRate(RATE)
            .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
            .build()
        val minBuf = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_STEREO, AudioFormat.ENCODING_PCM_16BIT)
        val r = AudioRecord.Builder()
            .setAudioFormat(format)
            .setBufferSizeInBytes(maxOf(minBuf * 2, RATE * 4 / 5))     // about 200 ms of slack
            .setAudioPlaybackCaptureConfig(config)
            .build()
        r.startRecording()
        record = r
        Log.i(TAG, "Capturing this phone's sound: ${r.recordingState == AudioRecord.RECORDSTATE_RECORDING}")
    }

    fun stop() {
        val r = record ?: return
        record = null
        try { r.stop() } catch (_: Exception) { }      // wakes a read() that's waiting
        // Release a moment later, once Python's read() has returned, so it never reads a released recorder.
        android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({ r.release() }, 500)
    }
}
