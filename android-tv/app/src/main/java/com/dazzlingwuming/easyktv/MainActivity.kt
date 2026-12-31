package com.dazzlingwuming.easyktv

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.Activity
import android.app.AlertDialog
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Bitmap
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.media3.common.util.UnstableApi
import com.dazzlingwuming.easyktv.player.KtvNativePlayer
import com.dazzlingwuming.easyktv.player.MediaOrigin
import com.dazzlingwuming.easyktv.player.VideoSurface
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import kotlin.system.exitProcess

@UnstableApi
class MainActivity : Activity() {
    private lateinit var root: FrameLayout
    private var webView: WebView? = null
    private lateinit var nativePlayer: KtvNativePlayer
    private val origin = MediaOrigin(KtvRuntimeService.LOCAL_URL)
    private lateinit var statusPanel: LinearLayout
    private lateinit var statusView: TextView
    private lateinit var reopenButton: Button
    private val watchdog = WebViewWatchdog()
    private val watchdogTick = Runnable { checkWebView() }
    private var resumed = false
    private var openPending = false
    private var loadingUrl: String? = null
    private var pageFinished = false
    private val mainHandler = Handler(Looper.getMainLooper())
    private val processExitHandler = Handler(Looper.getMainLooper())
    private val probeExecutor = Executors.newSingleThreadExecutor()
    private var exitDialog: AlertDialog? = null
    private var backNavigationPending = false
    private var exitInProgress = false
    @Volatile
    private var destroyed = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val uiMode = resources.configuration.uiMode and Configuration.UI_MODE_TYPE_MASK
        val isTv = uiMode == Configuration.UI_MODE_TYPE_TELEVISION ||
            packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK)
        requestedOrientation = if (isTv) {
            ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
        } else {
            ActivityInfo.SCREEN_ORIENTATION_FULL_USER
        }
        StorageCoordinator.initialize(this)
        root = FrameLayout(this).apply {
            setBackgroundResource(R.color.ktv_background)
        }
        if (!isTv) applySafeArea(root)
        val surface = VideoSurface(this)
        root.addView(
            surface,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
                Gravity.CENTER,
            ),
        )
        nativePlayer = KtvNativePlayer(root, surface, isTv)
        statusView = TextView(this).apply {
            text = getString(R.string.starting)
            setBackgroundResource(R.color.ktv_background)
            setTextColor(getColor(R.color.ktv_text))
            textSize = 22f
            gravity = Gravity.CENTER
        }
        reopenButton = Button(this).apply {
            setText(R.string.reopen)
            setTextColor(getColor(R.color.ktv_text))
            visibility = View.GONE
            setOnClickListener {
                visibility = View.GONE
                statusView.setText(R.string.reopening)
                openWebView()
            }
        }
        statusPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundResource(R.color.ktv_background)
            addView(statusView)
            addView(reopenButton, LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT)
        }
        root.addView(statusPanel)
        setContentView(root)
        root.post {
            if (!destroyed) {
                enterImmersiveMode()
            }
        }

        registerModernBackHandler()
        startRuntimeService()
        requestNotificationPermissionIfNeeded()
        waitForServer()
    }

    // Only the initial launch probes the server. Replacing the UI never touches the service.
    @SuppressLint("SetJavaScriptEnabled")
    private fun openWebView() {
        if (destroyed || exitInProgress || isFinishing || webView != null) return
        openPending = !resumed
        if (openPending) return
        try {
            if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
                WebView.setWebContentsDebuggingEnabled(true)
            }
            CookieManager.getInstance().setAcceptCookie(true)
            val view = WebView(this)
            webView = view
            with(view) {
                webViewClient = UiClient()
                webChromeClient = WebChromeClient()
                visibility = View.INVISIBLE
                setBackgroundColor(getColor(R.color.ktv_background))
                isFocusable = true
                isFocusableInTouchMode = true
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.databaseEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                settings.allowFileAccess = false
                settings.allowContentAccess = false
                settings.setSupportMultipleWindows(false)
                // An APK update must never revive an older app.js from disk.
                clearCache(true)
                addJavascriptInterface(AndroidStorageBridge(view), "EasyKtvAndroid")
                nativePlayer.attach(view)
                root.addView(view)
                loadUrl(KtvRuntimeService.LOCAL_URL)
            }
        } catch (error: Exception) {
            Log.e("EasyKtv", "Cannot open WebView", error)
            discardWebView()
            showReopenButton()
        }
    }

    private inner class UiClient : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
            view !== webView || !origin.contains(request.url.toString())

        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            if (view !== webView) return
            loadingUrl = url
            pageFinished = false
            backNavigationPending = false
            checkWebView()
            nativePlayer.onPageStarted()
        }

        override fun onPageFinished(view: WebView, url: String) {
            if (view !== webView || url != loadingUrl) return
            loadingUrl = null
            pageFinished = true
            statusPanel.visibility = View.GONE
            view.visibility = View.VISIBLE
            view.requestFocus()
            checkWebView()
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            if (view === webView) recoverWebView("renderer gone")
            return true
        }
    }

    private fun checkWebView(focused: Boolean = hasWindowFocus()) {
        mainHandler.removeCallbacks(watchdogTick)
        val action = watchdog.check(
            SystemClock.uptimeMillis(), SystemClock.elapsedRealtime(),
            resumed && !destroyed && !exitInProgress, focused, pageFinished,
            (getSystemService(POWER_SERVICE) as PowerManager).isInteractive,
        )
        when (action) {
            WebViewWatchdog.Action.Timeout -> {
                recoverWebView("ping timeout")
                return
            }
            is WebViewWatchdog.Action.Ping -> {
                val view = webView ?: return
                view.tryEvaluateJavascript("1") { result ->
                    if (result == "1" && view === webView && watchdog.answered(action.id)) {
                        checkWebView()
                    }
                }
            }
            null -> Unit
        }
        watchdog.nextCheckAtMs?.let { mainHandler.postAtTime(watchdogTick, it) }
    }

    private fun recoverWebView(reason: String) {
        Log.w("EasyKtv", "Replacing WebView: $reason")
        discardWebView()
        if (destroyed || exitInProgress || isFinishing) return
        if (watchdog.allowAutomaticRebuild(SystemClock.elapsedRealtime())) {
            // Let Chromium finish dispatching renderer death before constructing another view.
            mainHandler.post { openWebView() }
        } else {
            showReopenButton()
        }
    }

    private fun discardWebView() {
        val old = webView ?: return
        webView = null
        loadingUrl = null
        pageFinished = false
        backNavigationPending = false
        checkWebView()
        nativePlayer.detach()
        // A dead renderer must not be asked to navigate, run JS or remove interfaces.
        runCatching { root.removeView(old) }.onFailure { Log.w("EasyKtv", "Remove WebView", it) }
        runCatching { old.destroy() }.onFailure { Log.w("EasyKtv", "Destroy WebView", it) }
        statusPanel.visibility = View.VISIBLE
        statusView.setText(R.string.reopening)
    }

    private fun showReopenButton() {
        nativePlayer.pauseForRetry()
        statusView.setText(R.string.webview_failed)
        reopenButton.visibility = View.VISIBLE
        reopenButton.requestFocus()
    }

    @Suppress("DEPRECATION")
    private fun applySafeArea(root: FrameLayout) {
        if (Build.VERSION.SDK_INT >= 30) window.setDecorFitsSystemWindows(false)
        if (Build.VERSION.SDK_INT >= 28) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = if (Build.VERSION.SDK_INT >= 30) {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
                } else {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                }
            }
        }
        // Resize the actual WebView viewport and the centered video together. Hidden
        // bars still reserve touch targets, including after a 180-degree rotation.
        root.setOnApplyWindowInsetsListener { view, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val safe = insets.getInsetsIgnoringVisibility(
                    WindowInsets.Type.displayCutout() or WindowInsets.Type.navigationBars() or
                        WindowInsets.Type.systemGestures(),
                )
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom)
            } else {
                val cutout = if (Build.VERSION.SDK_INT >= 28) insets.displayCutout else null
                val gestures = if (Build.VERSION.SDK_INT >= 29) insets.systemGestureInsets else null
                view.setPadding(
                    maxOf(cutout?.safeInsetLeft ?: 0, gestures?.left ?: 0, insets.stableInsetLeft),
                    maxOf(cutout?.safeInsetTop ?: 0, gestures?.top ?: 0),
                    maxOf(cutout?.safeInsetRight ?: 0, gestures?.right ?: 0, insets.stableInsetRight),
                    maxOf(cutout?.safeInsetBottom ?: 0, gestures?.bottom ?: 0, insets.stableInsetBottom),
                )
            }
            insets
        }
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        enterImmersiveMode()
        window.decorView.requestApplyInsets()
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        enterImmersiveMode()
        webView?.onResume()
        nativePlayer.onResume()
        if (openPending) openWebView()
        checkWebView()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        checkWebView(hasFocus)
    }

    override fun onPause() {
        resumed = false
        checkWebView()
        webView?.onPause()
        super.onPause()
    }

    override fun onStop() {
        nativePlayer.onStop()
        super.onStop()
    }

    override fun onDestroy() {
        destroyed = true
        exitDialog?.dismiss()
        exitDialog = null
        probeExecutor.shutdownNow()
        mainHandler.removeCallbacksAndMessages(null)
        discardWebView()
        nativePlayer.destroy()
        super.onDestroy()
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (::nativePlayer.isInitialized && nativePlayer.dispatchMediaKey(event)) return true
        return super.dispatchKeyEvent(event)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (Build.VERSION.SDK_INT < 33 && keyCode == KeyEvent.KEYCODE_BACK) {
            if (event.repeatCount == 0) handleSystemBack()
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    @Deprecated("Android 13 以上由 OnBackInvokedCallback 处理")
    override fun onBackPressed() {
        if (Build.VERSION.SDK_INT < 33) {
            handleSystemBack()
        } else {
            super.onBackPressed()
        }
    }

    private fun registerModernBackHandler() {
        if (Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT,
            ) {
                handleSystemBack()
            }
        }
    }

    private fun handleSystemBack() {
        if (exitInProgress || backNavigationPending) return
        if (exitDialog?.isShowing == true) return
        val view = webView
        if (view == null || view.visibility != View.VISIBLE) {
            showExitConfirmation()
            return
        }
        backNavigationPending = true
        val dispatched = view.tryEvaluateJavascript(
            // ES5 only: Android 8 ships Chrome 58, where "?." is a syntax error.
            "!!window.EasyKtvAndroidBack && window.EasyKtvAndroidBack.handle() === true",
        ) { result ->
            if (view !== webView || !backNavigationPending) return@tryEvaluateJavascript
            backNavigationPending = false
            if (!result?.trim().equals("true", ignoreCase = true)) {
                showExitConfirmation()
            }
        }
        if (!dispatched) {
            backNavigationPending = false
            showExitConfirmation()
        }
    }

    private fun showExitConfirmation() {
        if (exitInProgress || isFinishing || isDestroyed) return
        exitDialog?.takeIf { it.isShowing }?.let { return }
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.exit_confirmation_title)
            .setMessage(R.string.exit_confirmation_message)
            .setNegativeButton(R.string.exit_confirmation_stay, null)
            .setPositiveButton(R.string.exit_confirmation_exit) { _, _ ->
                performConfirmedExit()
            }
            .create()
        exitDialog = dialog
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_NEGATIVE)?.requestFocus()
        }
        dialog.setOnDismissListener {
            if (exitDialog === dialog) exitDialog = null
            if (!exitInProgress && !destroyed) enterImmersiveMode()
        }
        dialog.show()
    }

    private fun performConfirmedExit() {
        if (exitInProgress) return
        exitInProgress = true
        stopService(Intent(this, KtvRuntimeService::class.java))
        finishAndRemoveTask()
        // Chaquopy owns native worker threads. Give the service a short window
        // to close the HTTP server and release its wake lock, then terminate
        // this dedicated KTV process so no playback or downloader survives an
        // explicit user exit.
        processExitHandler.postDelayed({ exitProcess(0) }, 600L)
    }

    private fun startRuntimeService() {
        val intent = Intent(this, KtvRuntimeService::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 41)
        }
    }

    private fun waitForServer(attempt: Int = 0) {
        if (destroyed) {
            return
        }
        probeExecutor.execute {
            val ready = runCatching {
                val connection = URL(
                    "${KtvRuntimeService.LOCAL_URL}api/health",
                ).openConnection() as HttpURLConnection
                connection.connectTimeout = 500
                connection.readTimeout = 500
                connection.useCaches = false
                try {
                    connection.responseCode in 200..299
                } finally {
                    connection.disconnect()
                }
            }.getOrDefault(false)

            mainHandler.post {
                if (destroyed) {
                    return@post
                }
                if (ready) {
                    openWebView()
                } else {
                    val runtimeStatus = KtvRuntimeService.runtimeStatus
                    statusView.text = when {
                        runtimeStatus.startsWith("error:") ->
                            "启动失败\n${runtimeStatus.removePrefix("error:")}"
                        attempt > 20 ->
                            "正在准备本机模型与曲库…"
                        else -> getString(R.string.starting)
                    }
                    mainHandler.postDelayed(
                        { waitForServer(attempt + 1) },
                        if (attempt < 20) 400L else 1_000L,
                    )
                }
            }
        }
    }

    private fun enterImmersiveMode() {
        if (Build.VERSION.SDK_INT >= 30) {
            // Some Android 16 vendor builds throw inside
            // PhoneWindow.getInsetsController before DecorView is attached.
            // Reading the controller from the already-created decor view
            // avoids that startup crash and still works on Android TV.
            window.decorView.windowInsetsController?.hide(
                WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars(),
            )
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility =
                View.SYSTEM_UI_FLAG_FULLSCREEN or
                View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or
                View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
        }
    }

    private fun restartForStorageChange() {
        val launchIntent = Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            8766,
            launchIntent,
            PendingIntent.FLAG_CANCEL_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        (getSystemService(ALARM_SERVICE) as AlarmManager).set(
            AlarmManager.ELAPSED_REALTIME,
            SystemClock.elapsedRealtime() + 500L,
            pendingIntent,
        )
        stopService(Intent(this, KtvRuntimeService::class.java))
        finishAffinity()
        processExitHandler.postDelayed({ exitProcess(0) }, 120L)
    }

    private inner class AndroidStorageBridge(private val owner: WebView) {
        @JavascriptInterface
        fun restartForStorageChange() {
            runOnUiThread {
                if (owner === webView && !destroyed && !exitInProgress) restartForStorageChange()
            }
        }
    }
}
