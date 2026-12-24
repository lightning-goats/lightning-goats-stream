package org.lightninggoats.shield

import android.app.Activity
import android.app.AlertDialog
import android.net.VpnService
import android.os.Handler
import android.os.Looper
import android.view.WindowManager
import org.json.JSONObject
import kotlin.concurrent.thread

/** One expiring invitation or on-TV confirmation at a time. The test
 * credential is memory-only and never opens the broadcaster's vault. */
internal class RelayPanel(
    private val tv: Activity,
    private val idle: () -> Boolean,
    private val canReview: (Boolean) -> Boolean,
    private val refresh: (String?) -> Unit,
    private val confirmed: (RelayPlan) -> Unit
) {
    private val vault = ProfileVault(tv.noBackupFilesDir, "relay")
    private val handler = Handler(Looper.getMainLooper())
    private val prefs = tv.getSharedPreferences("operator", Activity.MODE_PRIVATE)
    private var dialog: AlertDialog? = null
    private var generation = 0L
    private var testPlan: RelayPlan? = null
    private var result = "idle"
    private var reviewDialog = false
    var busy = false
        private set
    var held = runCatching { prefs.getBoolean("hold", false) }.getOrDefault(true)
        private set
    var videoRate = VideoRate.saved(prefs.getInt("videoKbps", VideoRate.DEFAULT.kbps))
        private set

    fun chooseRate() {
        if (!idle() || busy) return
        val rates = VideoRate.values()
        AlertDialog.Builder(tv)
            .setTitle("Video bitrate for both destinations")
            .setSingleChoiceItems(rates.map { it.label }.toTypedArray(), videoRate.ordinal) { box, index ->
                box.dismiss()
                if (idle() && !busy) {
                    val rate = rates[index]
                    val saved = prefs.edit().putInt("videoKbps", rate.kbps).commit()
                    if (saved) videoRate = rate
                    refresh(if (saved) null else "Could not save video bitrate")
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private val tunnel = DirectRoute(tv.applicationContext)
    val hasDirect get() = paired && tunnel.configured
    val direct get() = prefs.getBoolean("direct", false)
    val pathLabel get() = if (direct) "Direct LG1" else "Via HOME"

    private fun stored(): RelayGrant {
        val plain = vault.read()
        return try { RelayGrant.restore(plain) } finally { plain.fill(0) }
    }

    private fun routed(): RelayGrant {
        val grant = stored()
        return if (direct) RelayGrant(tunnel.connect(grant.identity), grant.token) else grant
    }

    fun provision(fields: JSONObject): String {
        check(idle() && paired && !busy && !direct && testGrant == null && testPlan == null)
        return tunnel.provision(fields, stored().identity).also { refresh(null) }
    }

    fun chooseRoute() {
        if (!idle() || busy || !hasDirect) return
        if (direct) {
            if (prefs.edit().putBoolean("direct", false).commit()) {
                tunnel.close()
                refresh("Via HOME   •   Off air")
            }
            return
        }
        val permission = VpnService.prepare(tv)
        if (permission != null) {
            tv.startActivityForResult(permission, 3193)
        } else checkDirect()
    }

    fun checkDirect() {
        if (!idle() || busy || !hasDirect || direct || held) return
        busy = true
        result = "directCheck"
        val ticket = ++generation
        refresh("Checking LG1 over WireGuard…")
        thread(name = "Studio-DirectCheck") {
            val passed = runCatching {
                val grant = stored()
                val route = tunnel.connect(grant.identity)
                val plan = RelayGrant(route, grant.token).inspect()
                plan.current && !plan.lab && plan.openEnded
            }.getOrDefault(false)
            handler.post {
                if (ticket != generation) return@post
                if (passed && idle() && prefs.edit().putBoolean("direct", true).commit()) {
                    finish("directReady", "Direct LG1 verified   •   Off air")
                } else {
                    tunnel.close()
                    finish("failed", "Direct check failed   •   Still via HOME")
                }
            }
        }
    }

    @Volatile private var upload = ""

    fun uploadCheck(useDirect: Boolean, kbps: Int, paced: Boolean) {
        check(canReview(false) && paired && !busy && !held && testGrant == null && testPlan == null)
        check(kbps in setOf(1800, 2200, 2700, 3200, 4200, 5200))
        check(!useDirect || direct)
        busy = true
        upload = ""
        result = "upload"
        val ticket = ++generation
        refresh("Private upload check   •   Off air")
        thread(name = "Studio-Upload") {
            val outcome = runCatching {
                val grant = if (useDirect) routed() else stored()
                grant.uploadCheck(kbps, paced) { upload = it }
                "measured"
            }.getOrElse {
                if (useDirect) tunnel.close()
                "failed-" + it.javaClass.simpleName
            }
            handler.post {
                if (generation == ticket) finish(outcome, "Upload check finished   •   Off air")
            }
        }
    }

    fun closeRoute() = tunnel.close()

    private fun resetRoute() {
        check(prefs.edit().remove("direct").commit())
        tunnel.clear()
    }

    val paired get() = vault.exists

    fun status(state: JSONObject) {
        state.put("uploadMs", upload).put("directConfigured", hasDirect).put("directSelected", direct)
            .put("relaySaved", paired).put("pairing", busy).put("pairResult", result)
            .put("videoKbps", videoRate.kbps).put("held", held).put("testSession", testPlan != null)
            .put("reviewVisible", reviewDialog && dialog?.isShowing == true)
    }

    fun setHold(value: Boolean): Boolean {
        if (value) {
            held = true // Even a storage failure must stop this process.
            cancel()
        }
        val ok = runCatching { prefs.edit().putBoolean("hold", value).commit() }.getOrDefault(false)
        if (ok) held = value
        return ok
    }

    private fun finish(state: String, label: String? = null) {
        generation++
        busy = false
        reviewDialog = false
        result = state
        dialog?.dismiss()
        dialog = null
        refresh(label)
    }

    fun cancel() {
        testPlan = null
        testGrant = null
        if (busy && result == "directCheck") tunnel.close()
        if (busy) finish("cancelled")
    }

    private fun question(title: String, description: String, action: String, seconds: Long,
                         accept: () -> Unit) {
        val ticket = generation
        val box = AlertDialog.Builder(tv)
            .setTitle(title).setMessage(description)
            .setNegativeButton("Cancel") { _, _ -> cancel() }
            .setOnCancelListener { cancel() }
            .setPositiveButton(action) { _, _ ->
                if (ticket == generation && (reviewDialog || idle())) accept() else cancel()
            }.create()
        dialog = box
        box.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        box.show()
        box.getButton(AlertDialog.BUTTON_NEGATIVE).requestFocus()
        handler.postDelayed({
            if (generation == ticket && dialog === box && box.isShowing) finish("expired", "Confirmation expired")
        }, seconds * 1000)
    }

    fun forget() {
        if (!idle() || busy || !paired) return
        busy = true
        question("Forget this relay?", "Remove this Shield’s publish permission from local storage. " +
            "Revoke it on LG1 too. This leaves the camera profile unchanged.", "Forget relay", 60) {
            try {
                resetRoute()
                vault.clear()
                finish("forgotten", "Relay forgotten   •   Off air")
            } catch (_: Exception) {
                finish("failed", "Could not remove pairing   •   Revoke on LG1")
            }
        }
    }

    /** ADB carries only the one-use code and a public certificate. A new
     * credential is generated locally and never sent back to the laptop. */
    fun pair(request: JSONObject, lab: Boolean): Boolean {
        check(idle() && !busy && testPlan == null && testGrant == null)
        require(request.keys().asSequence().toSet() == setOf("cmd", "identity", "code"))
        val identity = RelayIdentity(request.getJSONObject("identity"), lab)
        val code = request.get("code") as? String ?: return false
        if (!code.matches(Regex("[0-9]{6}"))) return false
        busy = true
        result = "confirm"
        val ticket = ++generation
        fun enroll() {
            result = "checking"
            refresh(if (lab) null else "Checking relay…")
            thread(name = "Studio-Enrollment") {
                val grant = runCatching { identity.enroll(code) }.getOrNull()
                handler.post {
                    if (ticket != generation) return@post
                    if (grant == null || !idle()) {
                        finish("failed", if (lab) null else "Pairing failed   •   Check the relay and code")
                    } else if (lab) {
                        // Preflight once the separate mock gateway is listening.
                        testGrant = grant
                        finish("enrolled")
                    } else {
                        try {
                            resetRoute()
                            val plain = grant.sealedInput()
                            try { vault.write(plain) } finally { plain.fill(0) }
                            finish("paired", "Relay paired   •   Off air")
                        } catch (_: Exception) {
                            finish("failed", "Failed to save pairing   •   Revoke on LG1")
                        }
                    }
                }
            }
        }
        if (lab) enroll()
        else question(if (paired) "Replace the current relay?" else "Pair with LG1?",
            "Compare with the fingerprint on the laptop\n\n" + identity.fingerprint +
                "\n\nConfirm only if it matches. Pairing leaves broadcasting off.",
            "Pair relay", 110, ::enroll)
        return true
    }

    private var testGrant: RelayGrant? = null
    fun disconnect() {
        testGrant = null
        testPlan = null
        if (result == "confirm" || result == "checking") cancel()
    }

    fun testPreflight(): Boolean {
        val grant = testGrant ?: return false
        if (!idle() || busy || !grant.identity.laboratory) return false
        testGrant = null
        testPlan = null
        busy = true
        result = "checking"
        val ticket = ++generation
        thread(name = "Studio-Test-Preflight") {
            val plan = runCatching { grant.inspect() }.getOrNull()
            handler.post {
                if (ticket == generation) {
                    testPlan = plan?.takeIf { idle() && it.lab && it.current }
                    finish(if (testPlan != null) "ready" else "failed")
                }
            }
        }
        return true
    }

    fun diagnostic(request: JSONObject): LabConfig {
        check(!busy)
        val plan = if (request.optBoolean("relayTest")) requireNotNull(testPlan) else null
        testPlan = null
        return LabConfig.diagnostic(request, plan, videoRate)
    }

    /** This action has no equivalent in the ADB control protocol. */
    fun review(test: RelayGrant?, resuming: Boolean) {
        val lab = test != null
        if (lab) check(requireNotNull(test).identity.laboratory)
        if (!canReview(lab) || busy || !lab && (!paired || held) || testPlan != null || testGrant != null) return
        busy = true
        result = "reviewing"
        val ticket = ++generation
        refresh("Checking destinations   •   Off air")
        thread(name = "Studio-Preflight") {
            val plan = runCatching {
                (test ?: routed()).inspect()
            }.getOrNull()
            handler.post {
                if (ticket != generation) return@post
                if (plan == null || !plan.current || plan.lab != lab || !lab && held || !canReview(lab)) {
                    if (plan == null && !lab && direct) tunnel.close()
                    finish("failed", "Relay unavailable   •   $pathLabel   •   Stop preview to change route in Settings")
                    return@post
                }
                val notes = if (plan.notes) "HOME may publish public Nostr notes." else "Nostr notes are disarmed."
                val warning = if (plan.plaintext) "\nWarning — zap.stream uses unencrypted RTMP." else ""
                result = "review"
                reviewDialog = true
                val duration = if (plan.openEnded) "Until stopped or camera lost"
                    else "Up to " + ((plan.remaining + 59) / 60) + " min"
                val action = if (resuming) "Resume" else "Start"
                question(if (lab) "$action private stream?" else "Send to " + plan.destinations + "?",
                    if (lab) "${videoRate.label} to two private test receivers on the laptop. No provider connection or posts."
                    else "This can start a public broadcast. Camera audio is on even when the TV is muted.\n\n" +
                        "1080p30   •   ${videoRate.label}   •   $pathLabel   •   $duration\n" + notes + warning + "\n\nTV off can leave you live. Stop here before leaving.",
                    if (lab) "$action test" else "$action broadcast", 55) {
                    if (plan.current && (lab || !held) && canReview(lab)) {
                        finish("confirmed")
                        confirmed(plan)
                    } else finish("expired", "Confirmation expired   •   Off air")
                }
            }
        }
    }
}
