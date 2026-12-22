package org.lightninggoats.shield

import java.net.URI

/** The installation URL comes from the private profile. Never accept credentials,
 * arbitrary paths, redirects or a public/ambiguous origin. */
internal class OverlayOrigin(val page: String, fixture: Boolean) {
    private val uri = URI(page)
    private val host = privateIp(requireNotNull(uri.host), fixture)

    init {
        require(uri.scheme == "http" || uri.scheme == "https")
        require(uri.port in 1..65535 && host.isLoopbackAddress == fixture)
        require(uri.rawUserInfo == null && uri.rawFragment == null && uri.rawQuery == null)
        require(uri.rawPath == "/overlay.html")
        require(page == "${uri.scheme}://${host.hostAddress}:${uri.port}/overlay.html")
    }

    fun permits(candidate: String, main: Boolean, method: String): Boolean {
        if (method != "GET" || candidate.length > 512) return false
        if (main) return candidate == page
        val request = runCatching { URI(candidate) }.getOrNull() ?: return false
        if (request.scheme != uri.scheme || request.rawAuthority != uri.rawAuthority || request.rawFragment != null)
            return false
        val path = request.rawPath ?: return false
        if (path.matches(Regex("/obs-avatar/[0-9a-f]{64}"))) {
            return request.rawQuery == null || request.rawQuery == "retry=1"
        }
        if (request.rawQuery?.matches(Regex("v=[a-zA-Z0-9_.-]{1,80}")) == false) return false
        if (path in setOf("/overlay.css", "/overlay.js", "/vendor/qrcode.js",
                         "/overlay-data.json", "/api/v1/status")) return true
        return !path.contains("..") && !path.contains("//") &&
            path.matches(Regex("/images/[a-zA-Z0-9_./-]+"))
    }

    fun policy(): String {
        val ws = if (uri.scheme == "https") "wss" else "ws"
        return "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; " +
            "img-src 'self' data:; connect-src 'self' $ws://${uri.rawAuthority}/ws/overlay; " +
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
    }
}
