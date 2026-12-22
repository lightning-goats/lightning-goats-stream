package org.lightninggoats.shield

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.StateListDrawable
import android.util.Base64
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.io.ByteArrayOutputStream

/** All controls and brand assets are local Views, never encoder inputs. */
internal class TvDesign(private val context: Context) {
    val ink = Color.rgb(15, 21, 32)
    val white = Color.rgb(255, 249, 240)
    val orange = Color.rgb(255, 145, 52)
    val soft = Color.rgb(191, 201, 216)
    private val focus = intArrayOf(android.R.attr.state_focused)
    private val down = intArrayOf(android.R.attr.state_pressed)
    private val disabled = intArrayOf(-android.R.attr.state_enabled)
    private val fallback = intArrayOf()

    private fun dp(value: Int) = (value * context.resources.displayMetrics.density).toInt()

    fun logo() = ImageView(context).apply {
        setImageResource(R.drawable.lightning_goats)
        scaleType = ImageView.ScaleType.FIT_CENTER
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }

    fun standby() = LinearLayout(context).apply {
        background = GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
            intArrayOf(Color.rgb(28, 38, 53), ink))
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER
        setPadding(0, 0, 0, dp(150))
        addView(logo(), dp(136), dp(140))
        addView(TextView(context).apply {
            setText(R.string.app_name)
            setTextColor(white)
            textSize = 32f
            typeface = Typeface.DEFAULT_BOLD
            setPadding(0, dp(12), 0, 0)
        })
        addView(TextView(context).apply {
            setText(R.string.remote_hint)
            setTextColor(soft)
            textSize = 15f
            setPadding(0, dp(6), 0, 0)
        })
    }

    fun action(label: String, row: LinearLayout, onClick: () -> Unit): Button {
        fun fill(color: Int) = GradientDrawable().apply {
            cornerRadius = dp(8).toFloat()
            setColor(color)
        }
        val widget = Button(context).apply {
            text = label
            isAllCaps = false
            typeface = Typeface.DEFAULT_BOLD
            setAutoSizeTextTypeUniformWithConfiguration(11, 16, 1, TypedValue.COMPLEX_UNIT_SP)
            maxLines = 2
            isFocusable = true
            gravity = Gravity.CENTER
            setPadding(dp(6), dp(2), dp(6), dp(2))
            stateListAnimator = null
            background = StateListDrawable().apply {
                addState(disabled, fill(Color.rgb(31, 39, 50)))
                addState(down, fill(white))
                addState(focus, fill(orange))
                addState(fallback, fill(Color.rgb(45, 56, 73)))
            }
            setTextColor(ColorStateList(arrayOf(disabled, down, focus, fallback),
                intArrayOf(Color.rgb(146, 155, 166), ink, ink, white)))
            setOnClickListener { onClick() }
        }
        row.addView(widget, LinearLayout.LayoutParams(0, dp(50), 1f).apply {
            setMargins(dp(4), dp(5), dp(4), dp(5))
        })
        return widget
    }

    /** Only fixed launcher resources can be returned by this debug diagnostic.
     * It cannot read a window, camera frame, arbitrary resource, or screen. */
    fun launcher(): JSONObject {
        fun render(drawable: Drawable, width: Int, height: Int): String {
            val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
            return try {
                drawable.setBounds(0, 0, width, height)
                drawable.draw(Canvas(bitmap))
                val out = ByteArrayOutputStream()
                check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, out))
                Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
            } finally { bitmap.recycle() }
        }
        val info = context.applicationInfo
        val pm = context.packageManager
        return JSONObject().put("ok", true).put("label", info.loadLabel(pm))
            .put("banner", render(requireNotNull(info.loadBanner(pm)), 320, 180))
            .put("icon", render(info.loadIcon(pm), 160, 160))
    }
}
