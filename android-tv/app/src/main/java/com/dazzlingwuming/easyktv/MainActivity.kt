package com.dazzlingwuming.easyktv

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.Activity
import android.app.AlertDialog
import android.app.PendingIntent
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import kotlin.system.exitProcess

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private lateinit var statusView: TextView
    private val mainHandler = Handler(Looper.getMainLooper())
    private val processExitHandler = Handler(Looper.getMainLooper())
    private val probeExecutor = Executors.newSingleThreadExecutor()
    private var exitDialog: AlertDialog? = null
    private var backNavigationPending = false
    private var exitInProgress = false
    @Volatile
    private var destroyed = false

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }
        StorageCoordinator.initialize(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.rgb(6, 13, 23))
        }
        statusView = TextView(this).apply {
            text = getString(R.string.starting)
            setTextColor(Color.rgb(243, 247, 255))
            textSize = 22f
            gravity = Gravity.CENTER
        }
        webView = WebView(this).apply {
            visibility = View.INVISIBLE
            setBackgroundColor(Color.rgb(6, 13, 23))
            isFocusable = true
            isFocusableInTouchMode = true
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.setSupportMultipleWindows(false)
            // All UI assets come from the APK's loopback server. An in-place
            // update must never revive an older app.js from WebView's disk
            // cache, especially when navigation behavior changed.
            clearCache(true)
            addJavascriptInterface(AndroidStorageBridge(), "EasyKtvAndroid")
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(
                    view: WebView,
                    request: WebResourceRequest,
                ): Boolean {
                    val uri = request.url
                    return if (uri.host in setOf("127.0.0.1", "localhost")) {
                        false
                    } else {
                        true
                    }
                }

                override fun onPageFinished(view: WebView, url: String) {
                    statusView.visibility = View.GONE
                    webView.visibility = View.VISIBLE
                    webView.requestFocus()
                }
            }
        }
        root.addView(
            statusView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        root.addView(
            webView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        setContentView(root)
        root.post {
            if (!destroyed) {
                enterImmersiveMode()
            }
        }

        CookieManager.getInstance().setAcceptCookie(true)
        registerModernBackHandler()
        startRuntimeService()
        requestNotificationPermissionIfNeeded()
        waitForServer()
    }

    override fun onResume() {
        super.onResume()
        enterImmersiveMode()
        webView.onResume()
    }

    override fun onPause() {
        webView.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        destroyed = true
        exitDialog?.dismiss()
        exitDialog = null
        probeExecutor.shutdownNow()
        mainHandler.removeCallbacksAndMessages(null)
        webView.destroy()
        super.onDestroy()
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
        if (!::webView.isInitialized || webView.visibility != View.VISIBLE) {
            showExitConfirmation()
            return
        }
        backNavigationPending = true
        val dispatched = runCatching {
            webView.evaluateJavascript(
                "window.EasyKtvAndroidBack?.handle?.() === true",
            ) { result ->
                backNavigationPending = false
                if (!result.trim().equals("true", ignoreCase = true)) {
                    showExitConfirmation()
                }
            }
        }.isSuccess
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
                    webView.loadUrl(KtvRuntimeService.LOCAL_URL)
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

    private inner class AndroidStorageBridge {
        @JavascriptInterface
        fun restartForStorageChange() {
            runOnUiThread(::restartForStorageChange)
        }
    }
}
