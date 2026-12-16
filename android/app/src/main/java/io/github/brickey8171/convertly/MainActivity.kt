package io.github.brickey8171.convertly

import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.util.Base64
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.addCallback
import androidx.activity.result.contract.ActivityResultContracts
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

class MainActivity : ComponentActivity() {

    companion object {
        const val HOME = "https://brickey8171.github.io/Convertly/"
        const val HOST = "brickey8171.github.io"
    }

    private lateinit var web: WebView
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingLink: String? = null
    private var pendingKey: String? = null
    private val activeJobs = ConcurrentHashMap.newKeySet<String>()

    private val pickFiles = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        fileCallback?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data))
        fileCallback = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        web.setBackgroundColor(0xFF121014.toInt())
        setContentView(web)

        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            allowFileAccess = false
            allowContentAccess = true
            userAgentString = "$userAgentString ConvertlyApp/Android"
        }
        web.addJavascriptInterface(Bridge(), "ConvertlyAndroid")

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val uri = request.url
                if (uri.host == HOST) return false
                openExternal(uri)
                return true
            }

            override fun onPageFinished(view: WebView, url: String?) {
                deliverPending()
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) view.loadDataWithBaseURL(null, offlinePage(), "text/html", "utf-8", null)
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.mode == FileChooserParams.MODE_OPEN_MULTIPLE)
                }
                return try {
                    pickFiles.launch(Intent.createChooser(intent, "Choose files"))
                    true
                } catch (e: ActivityNotFoundException) {
                    fileCallback = null
                    false
                }
            }
        }

        onBackPressedDispatcher.addCallback(this) {
            if (web.canGoBack()) web.goBack() else finish()
        }

        handleIntent(intent)
        if (savedInstanceState != null) web.restoreState(savedInstanceState) else web.loadUrl(HOME)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
        deliverPending()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    /** Shared links ("Share → Convertly") and private setup links (convertly://setup?key=...). */
    private fun handleIntent(intent: Intent?) {
        when (intent?.action) {
            Intent.ACTION_SEND -> {
                val text = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return
                pendingLink = Regex("https?://\\S+").find(text)?.value
            }
            Intent.ACTION_VIEW -> {
                val data = intent.data ?: return
                if (data.scheme == "convertly") {
                    data.getQueryParameter("key")?.let { pendingKey = it }
                    data.getQueryParameter("url")?.let { pendingLink = it }
                }
            }
        }
    }

    private fun deliverPending() {
        if (!::web.isInitialized || Uri.parse(web.url ?: "").host != HOST) return
        pendingKey?.let { key ->
            pendingKey = null
            js("try{localStorage.setItem('convertly.key',${q(key)});var k=document.getElementById('srvKey');if(k)k.value=${q(key)};toast('Server key saved');}catch(e){}")
        }
        pendingLink?.let { link ->
            pendingLink = null
            js("(function(){var i=document.getElementById('linkUrl');if(i){i.value=${q(link)};i.scrollIntoView({block:'center'});}})()")
        }
    }

    private fun openExternal(uri: Uri) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, uri))
        } catch (_: ActivityNotFoundException) {
        }
    }

    private fun q(s: String) = JSONObject.quote(s)

    private fun js(code: String) {
        web.post { web.evaluateJavascript(code, null) }
    }

    private fun keepScreenOn() = runOnUiThread {
        if (activeJobs.isEmpty()) window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun offlinePage() = """
        <html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
        <body style="background:#121014;color:#f1ece8;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center">
        <div><h2>You're offline</h2><p style="color:#a39aa5">Convertly needs internet the first time it loads.</p>
        <a href="$HOME" style="display:inline-block;margin-top:10px;padding:10px 18px;border-radius:10px;background:#ff7a45;color:#1a0f08;text-decoration:none;font-weight:600">Try again</a></div>
        </body></html>
    """.trimIndent()

    /** Methods the web page can call as window.ConvertlyAndroid.* */
    inner class Bridge {
        private inner class PendingSave(val file: File, val name: String, val mime: String) {
            val out = FileOutputStream(file)
        }

        private val saves = ConcurrentHashMap<String, PendingSave>()

        @JavascriptInterface
        fun saveBegin(name: String, mime: String): String {
            val id = UUID.randomUUID().toString()
            val safe = name.replace(Regex("[\\\\/:*?\"<>|]"), "_").ifBlank { "download" }
            saves[id] = PendingSave(File(cacheDir, "save-$id"), safe, mime)
            return id
        }

        @JavascriptInterface
        fun saveChunk(id: String, base64: String) {
            saves[id]?.out?.write(Base64.decode(base64, Base64.DEFAULT))
        }

        @JavascriptInterface
        fun saveEnd(id: String): String {
            val s = saves.remove(id) ?: return "error: unknown file"
            return try {
                s.out.close()
                Saver.save(applicationContext, s.file, s.name, s.mime)
            } catch (e: Exception) {
                "error: ${e.message}"
            } finally {
                s.file.delete()
            }
        }

        @JavascriptInterface
        fun ytdlStart(id: String, url: String, format: String, quality: String) {
            activeJobs.add(id)
            keepScreenOn()
            Downloader.start(applicationContext, id, url, format, quality, object : Downloader.Listener {
                override fun progress(id: String, fraction: Float, message: String) =
                    js("window.__convertlyNative&&__convertlyNative.progress(${q(id)},$fraction,${q(message)})")

                override fun done(id: String, fileName: String, location: String) {
                    activeJobs.remove(id); keepScreenOn()
                    js("window.__convertlyNative&&__convertlyNative.done(${q(id)},${q(fileName)},${q(location)})")
                }

                override fun error(id: String, message: String) {
                    activeJobs.remove(id); keepScreenOn()
                    js("window.__convertlyNative&&__convertlyNative.error(${q(id)},${q(message)})")
                }
            })
        }

        @JavascriptInterface
        fun ytdlCancel(id: String) = Downloader.cancel(id)

        @JavascriptInterface
        fun platform(): String = "android"
    }
}
