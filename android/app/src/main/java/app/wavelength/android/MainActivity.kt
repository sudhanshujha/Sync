package app.wavelength.android

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView

/**
 * Start screen, then the host panel. The panel is Wavelength's own control page, served by this app on
 * http://127.0.0.1:8765/control, so the phone host has the same door, speakers, pairing and room sync as a laptop.
 */
class MainActivity : Activity() {

    private companion object {
        const val REQ_PERMISSIONS = 1
        const val REQ_CAPTURE = 2
        const val GREEN = 0xFF1ED760.toInt()
        const val DARK = 0xFF0B0B0F.toInt()
    }

    private lateinit var root: FrameLayout
    private var web: WebView? = null
    private var starting: TextView? = null
    private var loaded = false
    private val main = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = DARK
        root = FrameLayout(this).apply { setBackgroundColor(DARK) }
        setContentView(root)
        if (HostService.serving) showPanel() else showStart()
    }

    // ---- the start screen
    private fun showStart(message: String? = null) {
        web = null
        starting = null
        root.removeAllViews()
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(28), dp(28), dp(28), dp(28))
        }
        column.addView(text("〰 Wavelength", 30f, GREEN, bold = true))
        column.addView(text("Play this phone's sound on every phone, laptop and TV in the room.", 18f, Color.WHITE).apply {
            setPadding(0, dp(14), 0, dp(8))
        })
        column.addView(text("Guests scan a QR code and listen in their browser. Nothing to install. " +
                "Android will ask to share this phone's sound: that's how Wavelength hears what you play.", 15f, 0xFFA7A7A7.toInt()))
        if (message != null) column.addView(text(message, 15f, 0xFFFF5A5F.toInt()).apply { setPadding(0, dp(14), 0, 0) })
        column.addView(Button(this).apply {
            text = "Start the party"
            textSize = 18f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(DARK)
            setBackgroundColor(GREEN)
            setPadding(dp(24), dp(16), dp(24), dp(16))
            setOnClickListener { askPermissions() }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(28) })
        root.addView(column, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
    }

    private fun askPermissions() {
        val wanted = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) wanted += Manifest.permission.POST_NOTIFICATIONS
        val missing = wanted.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isEmpty()) askToShare() else requestPermissions(missing.toTypedArray(), REQ_PERMISSIONS)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_PERMISSIONS) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) askToShare()
        else showStart("Wavelength needs the audio permission to share this phone's sound. Tap Start and choose Allow.")
    }

    private fun askToShare() {
        val mpm = getSystemService(MediaProjectionManager::class.java)
        // Share the whole screen, not one app: with one app, guests would hear only that app.
        val intent = if (Build.VERSION.SDK_INT >= 34)
            mpm.createScreenCaptureIntent(android.media.projection.MediaProjectionConfig.createConfigForDefaultDisplay())
        else mpm.createScreenCaptureIntent()
        @Suppress("DEPRECATION")
        startActivityForResult(intent, REQ_CAPTURE)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_CAPTURE) return
        if (resultCode != RESULT_OK || data == null) {
            showStart("Sharing wasn't allowed, so guests would hear nothing. Tap Start and choose Start now.")
            return
        }
        startForegroundService(Intent(this, HostService::class.java)
            .setAction(HostService.ACTION_START)
            .putExtra(HostService.EXTRA_RESULT_CODE, resultCode)
            .putExtra(HostService.EXTRA_DATA, data))
        showPanel()
    }

    // ---- the host panel
    @SuppressLint("SetJavaScriptEnabled")
    private fun showPanel() {
        root.removeAllViews()
        val column = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val view = WebView(this).apply {
            setBackgroundColor(DARK)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            webChromeClient = object : WebChromeClient() {
                // "Listen for knocks" and "Sync the room" use the microphone.
                override fun onPermissionRequest(request: PermissionRequest) {
                    request.grant(request.resources.filter { it == PermissionRequest.RESOURCE_AUDIO_CAPTURE }.toTypedArray())
                }
            }
            webViewClient = object : WebViewClient() {
                private var failed = false
                override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) {
                    failed = false
                }
                override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                    if (request.isForMainFrame) failed = true           // the server is still starting
                }
                override fun onPageFinished(view: WebView, url: String) {
                    if (failed) return
                    loaded = true
                    starting?.visibility = View.GONE
                }
            }
        }
        web = view
        loaded = false
        val frame = FrameLayout(this)
        frame.addView(view, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        starting = text("Starting the party…", 18f, Color.WHITE).apply {
            gravity = Gravity.CENTER
            setBackgroundColor(DARK)
        }
        frame.addView(starting, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        column.addView(frame, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        column.addView(Button(this).apply {
            text = "Stop the party"
            setTextColor(Color.WHITE)
            setBackgroundColor(0xFF242424.toInt())
            setOnClickListener {
                startService(Intent(this@MainActivity, HostService::class.java).setAction(HostService.ACTION_STOP))
                showStart()
            }
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(column, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        load()
    }

    /** Loads the panel, and tries again each second until the server answers or reports that it stopped. */
    private fun load() {
        val view = web ?: return
        if (loaded) return
        val error = HostService.lastError
        if (!HostService.serving && error != null) {
            startService(Intent(this, HostService::class.java).setAction(HostService.ACTION_STOP))
            showStart("The party couldn't start: ${error.lineSequence().firstOrNull { it.isNotBlank() } ?: error}")
            return
        }
        view.loadUrl("http://127.0.0.1:${HostService.PORT}/control")
        main.postDelayed({ if (web === view) load() }, 1000)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val view = web
        if (view != null && view.canGoBack()) view.goBack() else moveTaskToBack(true)    // the party keeps going
    }

    // ---- helpers
    private fun text(s: String, size: Float, color: Int, bold: Boolean = false) = TextView(this).apply {
        text = s
        textSize = size
        setTextColor(color)
        if (bold) setTypeface(typeface, Typeface.BOLD)
        textAlignment = View.TEXT_ALIGNMENT_CENTER
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
}
