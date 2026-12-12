package org.biomodstack.mobile

import android.graphics.Color
import android.graphics.Insets
import android.os.Build
import android.os.Bundle
import android.view.View
import android.view.WindowInsets
import android.webkit.WebSettings
import android.webkit.WebView
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.biomodstack.mobile.apkupdate.BmsApkUpdater
import org.json.JSONObject

class MainActivity : TauriActivity() {
    override val handleBackNavigation: Boolean = true

    private var attachedWebView: WebView? = null
    private var updater: BmsApkUpdater? = null
    private var listenerRegistered: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        window.decorView.setBackgroundColor(0xFF0F172A.toInt())
        installBmsWindowInsets()
    }

    override fun onWebViewCreate(webView: WebView) {
        super.onWebViewCreate(webView)
        detachUpdaterBridge()

        webView.settings.apply {
            setSupportZoom(true)
            setBuiltInZoomControls(true)
            setDisplayZoomControls(false)
            setUseWideViewPort(true)
            setLoadWithOverviewMode(true)
            setDomStorageEnabled(true)
            if (BuildConfig.DEBUG) {
                mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            }
        }

        val apkUpdater = BmsApkUpdater(this, webView) { BuildConfig.BMS_API_ORIGIN }
        attachedWebView = webView
        updater = apkUpdater

        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(
                webView,
                UPDATER_BRIDGE_NAME,
                ALLOWED_UPDATER_ORIGINS,
            ) { _, message, sourceOrigin, isMainFrame, _ ->
                if (!isMainFrame || sourceOrigin.toString() !in ALLOWED_UPDATER_ORIGINS) {
                    return@addWebMessageListener
                }
                val rawMessage = message.data ?: return@addWebMessageListener
                handleUpdaterMessage(webView, rawMessage)
            }
            listenerRegistered = true
        }
    }

    override fun onResume() {
        super.onResume()
        updater?.reconcileInstallerReturn()
        updater?.resumePendingInstallerIfApproved()
    }

    override fun onDestroy() {
        detachUpdaterBridge()
        super.onDestroy()
    }

    private fun detachUpdaterBridge() {
        val webView = attachedWebView
        if (listenerRegistered && webView != null &&
            WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)
        ) {
            WebViewCompat.removeWebMessageListener(webView, UPDATER_BRIDGE_NAME)
        }
        listenerRegistered = false
        updater?.close()
        updater = null
        attachedWebView = null
    }

    private fun handleUpdaterMessage(webView: WebView, rawMessage: String) {
        when (parseUpdaterAction(rawMessage)) {
            "getShellInfo" -> emitShellInfo(webView)
            "checkForApkUpdate" -> updater?.checkForUpdate()
            "installApkUpdate" -> updater?.installUpdate()
        }
    }

    private fun emitShellInfo(webView: WebView) {
        val detail = JSONObject()
            .put("available", true)
            .put("shellVersion", BuildConfig.VERSION_NAME)
            .put("shellVersionCode", BuildConfig.VERSION_CODE)
            .put("nativeApkUpdateSupported", true)
            .put("nativeApkUpdateChannel", "stable")
            .put("nativeApkUpdateStrategy", "same-origin-verified-user-approved")
        val script = "window.dispatchEvent(new CustomEvent('biomodstack-android-shell-info', { detail: $detail }));"
        webView.post { webView.evaluateJavascript(script, null) }
    }

    // Android 15 enforces edge-to-edge for target 35. Inset the native content
    // container, not CSS in the shell document: the remote UI is a cross-origin
    // iframe and does not inherit shell styles or its safe-area variables.
    private fun installBmsWindowInsets() {
        if (Build.VERSION.SDK_INT < 35) return
        val content = findViewById<View>(android.R.id.content) ?: return
        val left = content.paddingLeft
        val top = content.paddingTop
        val right = content.paddingRight
        val bottom = content.paddingBottom
        content.setOnApplyWindowInsetsListener { view, insets ->
            val types = WindowInsets.Type.systemBars() or
                WindowInsets.Type.displayCutout() or
                WindowInsets.Type.ime()
            val safe = insets.getInsets(types)
            view.setPadding(
                left + safe.left,
                top + safe.top,
                right + safe.right,
                bottom + safe.bottom,
            )
            // The native container owns these insets; descendants must not
            // apply them again. Preserve all other inset types.
            WindowInsets.Builder(insets)
                .setInsets(types, Insets.NONE)
                .build()
        }
        content.requestApplyInsets()
    }

    companion object {
        private const val UPDATER_BRIDGE_NAME = "BmsAndroidUpdater"

        internal val ALLOWED_UPDATER_ORIGINS = setOf(
            "https://tauri.localhost",
            "http://tauri.localhost",
            "https://localhost",
        )

        private val ALLOWED_ACTIONS = setOf(
            "getShellInfo",
            "checkForApkUpdate",
            "installApkUpdate",
        )

        internal fun parseUpdaterAction(rawMessage: String): String? {
            if (rawMessage.length !in 1..256) return null
            val message = runCatching { JSONObject(rawMessage) }.getOrNull() ?: return null
            val keys = message.keys().asSequence().toList()
            if (keys != listOf("action")) return null
            val action = message.opt("action") as? String ?: return null
            return action.takeIf { it in ALLOWED_ACTIONS }
        }
    }
}
