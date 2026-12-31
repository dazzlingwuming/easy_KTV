package com.dazzlingwuming.easyktv

import android.util.Log
import android.webkit.ValueCallback
import android.webkit.WebView

/** The provider can reject a call before it reports renderer death to the client. */
internal fun WebView.tryEvaluateJavascript(script: String, callback: ValueCallback<String>? = null): Boolean =
    try {
        evaluateJavascript(script, callback)
        true
    } catch (error: RuntimeException) {
        Log.w("EasyKtv", "WebView rejected JavaScript", error)
        false
    }
