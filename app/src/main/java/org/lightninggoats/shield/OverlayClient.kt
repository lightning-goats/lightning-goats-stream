package org.lightninggoats.shield

import android.graphics.BitmapFactory
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.URL

/** Read-only browser for the installation's presentation page. No navigation,
 * redirects, cookies, credentials, cross-origin resources or JS/Android bridge. */
internal open class OverlayClient(private val origin: OverlayOrigin, private val stats: Stats) : WebViewClient() {
    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true

    override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse {
        val name = request.url.toString()
        if (!origin.permits(name, request.isForMainFrame, request.method)) {
            stats.increment("overlayDenied")
            return empty(403)
        }
        return try {
            val link = URL(name).openConnection(Proxy.NO_PROXY) as HttpURLConnection
            try {
                link.instanceFollowRedirects = false
                link.connectTimeout = 4000
                link.readTimeout = 6000
                link.useCaches = false
                link.setRequestProperty("Accept-Encoding", "identity")
                check(link.responseCode == 200)
                val mime = link.contentType?.substringBefore(';')?.trim() ?: error("Missing type")
                if (request.isForMainFrame) check(mime == "text/html")
                val portrait = request.url.path?.startsWith("/obs-avatar/") == true
                if (portrait) check(mime in setOf("image/jpeg", "image/png", "image/webp"))
                val limit = if (portrait) 1_000_000 else if (mime.startsWith("image/")) 4_000_000 else 512_000
                check(link.contentLengthLong <= limit)
                val content = ByteArrayOutputStream()
                link.inputStream.use { input ->
                    val buf = ByteArray(16384)
                    while (true) {
                        val n = input.read(buf)
                        if (n == -1) break
                        check(content.size() + n <= limit)
                        content.write(buf, 0, n)
                    }
                }
                val headers = mutableMapOf("Cache-Control" to "no-store", "Referrer-Policy" to "no-referrer")
                if (request.isForMainFrame) headers["Content-Security-Policy"] = origin.policy()
                val bytes = content.toByteArray()
                if (portrait) {
                    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
                    check(bounds.outMimeType == mime && bounds.outWidth in 1..2048 && bounds.outHeight in 1..2048)
                    headers["X-Content-Type-Options"] = "nosniff"
                }
                stats.increment("overlayReads")
                WebResourceResponse(mime, if (mime.startsWith("image/")) null else "UTF-8", 200,
                    "OK", headers, ByteArrayInputStream(bytes))
            } finally {
                link.disconnect()
            }
        } catch (_: Exception) {
            stats.increment("overlayReadErrors")
            empty(503)
        }
    }

    private fun empty(code: Int) = WebResourceResponse("text/plain", "UTF-8", code,
        "Unavailable", mapOf("Cache-Control" to "no-store"), ByteArrayInputStream(ByteArray(0)))
}
