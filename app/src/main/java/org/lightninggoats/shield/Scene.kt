package org.lightninggoats.shield

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.opengl.GLES30.*
import android.opengl.GLUtils
import com.google.zxing.BarcodeFormat
import com.google.zxing.qrcode.QRCodeWriter
import java.nio.ByteBuffer
import java.nio.ByteOrder

internal fun texture(target: Int, linear: Boolean = false): Int {
    val names = IntArray(1)
    glGenTextures(1, names, 0)
    glBindTexture(target, names[0])
    val filter = if (linear) GL_LINEAR else GL_NEAREST
    glTexParameteri(target, GL_TEXTURE_MIN_FILTER, filter)
    glTexParameteri(target, GL_TEXTURE_MAG_FILTER, filter)
    glTexParameteri(target, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
    glTexParameteri(target, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
    return names[0]
}

private fun shader(type: Int, text: String): Int {
    val id = glCreateShader(type)
    glShaderSource(id, text)
    glCompileShader(id)
    val status = IntArray(1)
    glGetShaderiv(id, GL_COMPILE_STATUS, status, 0)
    check(status[0] == GL_TRUE) { glGetShaderInfoLog(id) }
    return id
}

/** One snapshot per shader uniform. SurfaceTexture rewrites the same
 * array in place, so reference equality cannot detect a crop or flip. */
internal class MatrixState {
    private val previous = FloatArray(16)
    private var initialized = false

    fun changed(matrix: FloatArray): Boolean {
        if (initialized && previous.contentEquals(matrix)) return false
        matrix.copyInto(previous)
        initialized = true
        return true
    }
}

internal class Quad(fragment: String = BLIT, vertex: String = VERTEX) {
    val program = glCreateProgram()
    private val vertexArray: Int

    init {
        val vs = shader(GL_VERTEX_SHADER, vertex)
        val fs = shader(GL_FRAGMENT_SHADER, fragment)
        glAttachShader(program, vs)
        glAttachShader(program, fs)
        glLinkProgram(program)
        glDeleteShader(vs)
        glDeleteShader(fs)
        val status = IntArray(1)
        glGetProgramiv(program, GL_LINK_STATUS, status, 0)
        check(status[0] == GL_TRUE) { glGetProgramInfoLog(program) }
        glUseProgram(program)
        glUniform1i(uniform("image"), 0)

        // A Quad lives in one EGL context. In particular the TV worker must
        // create its own VAO even though it shares textures with the producer.
        val vertices = ByteBuffer.allocateDirect(64).order(ByteOrder.nativeOrder()).asFloatBuffer()
        vertices.put(floatArrayOf(-1f,-1f,0f,0f, 1f,-1f,1f,0f, -1f,1f,0f,1f, 1f,1f,1f,1f))
        vertices.flip()
        val names = IntArray(1)
        glGenVertexArrays(1, names, 0)
        vertexArray = names[0]
        check(vertexArray != 0)
        glBindVertexArray(vertexArray)
        glGenBuffers(1, names, 0)
        check(names[0] != 0)
        glBindBuffer(GL_ARRAY_BUFFER, names[0])
        glBufferData(GL_ARRAY_BUFFER, vertices.remaining() * 4, vertices, GL_STATIC_DRAW)
        attribute("position", 0)
        attribute("uv", 8)
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glBindVertexArray(0)
        check(glGetError() == GL_NO_ERROR)
    }

    private fun attribute(name: String, offset: Int) {
        val location = glGetAttribLocation(program, name)
        check(location >= 0)
        glVertexAttribPointer(location, 2, GL_FLOAT, false, 16, offset)
        glEnableVertexAttribArray(location)
    }

    fun uniform(name: String) = glGetUniformLocation(program, name)

    inline fun draw(id: Int, target: Int = GL_TEXTURE_2D, setup: () -> Unit = {}) {
        glUseProgram(program)
        setup()
        glActiveTexture(GL_TEXTURE0)
        glBindTexture(target, id)
        glBindVertexArray(vertexArray)
        glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)
    }

    companion object {
        private const val VERTEX = """
            attribute vec2 position;
            attribute vec2 uv;
            varying vec2 v;
            void main() {
                gl_Position = vec4(position, 0., 1.);
                v = uv;
            }"""
        private const val BLIT = """
            precision highp float;
            varying vec2 v;
            uniform sampler2D image;
            void main() { gl_FragColor = texture2D(image, v); }"""
    }
}

private fun qrTexture(text: String): Int {
    val bits = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 290, 290)
    val data = ByteBuffer.allocateDirect(290 * 290)
    for (y in 0 until 290) for (x in 0 until 290) {
        data.put(if (bits[x, y]) 0.toByte() else 255.toByte())
    }
    data.flip()
    val id = texture(GL_TEXTURE_2D)
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
    glTexImage2D(GL_TEXTURE_2D, 0, GL_LUMINANCE, 290, 290, 0, GL_LUMINANCE, GL_UNSIGNED_BYTE, data)
    return id
}

/** One static glyph atlas. Program motion and numeric text are composed in GLES. */
private fun atlasTexture(fixture: Boolean): Int {
    val bitmap = Bitmap.createBitmap(512, 256, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 35f
        typeface = Typeface.create(Typeface.MONOSPACE, Typeface.BOLD)
    }
    "0123456789:".forEachIndexed { n, character ->
        canvas.drawText(character.toString(), 5f + n * 32, 38f, paint)
    }
    canvas.drawText("PRIVATE TEST", 12f, 102f, paint)
    canvas.drawText("FEED DEMO", 12f, 166f, paint)
    canvas.drawText(if (fixture) "TEST CHART" else "GOAT CAM", 12f, 230f, paint)
    val texture = texture(GL_TEXTURE_2D)
    GLUtils.texImage2D(GL_TEXTURE_2D, 0, bitmap, 0)
    bitmap.recycle()
    return texture
}

internal interface Composition {
    fun draw(source: Int, matrix: FloatArray, slot: Long, ratio: Float)
}

internal class Scene(fixture: Boolean) : Composition {
    private val quad = Quad(COMPOSITE)
    private val transform = quad.uniform("transform")
    private val counter = quad.uniform("slot")
    private val time = quad.uniform("seconds")
    private val aspect = quad.uniform("scale")
    init {
        glUseProgram(quad.program)
        glUniform1i(quad.uniform("qr"), 1)
        glUniform1i(quad.uniform("atlas"), 2)
    }
    private val codes = intArrayOf(qrTexture("SHIELD-G1-A"), qrTexture("SHIELD-G1-B"))
    private val glyphs = atlasTexture(fixture)

    override fun draw(source: Int, matrix: FloatArray, slot: Long, ratio: Float) {
        quad.draw(source, GL_TEXTURE_EXTERNAL_OES) {
            glUniformMatrix4fv(transform, 1, false, matrix, 0)
            glUniform1f(counter, (slot % 1048576).toFloat())
            glUniform1f(time, ((System.currentTimeMillis() / 1000) % 86400).toFloat())
            glUniform2f(aspect, minOf(1f, ratio), minOf(1f, 1f / ratio))
            glActiveTexture(GL_TEXTURE1)
            glBindTexture(GL_TEXTURE_2D, codes[((slot / 150) % 2).toInt()])
            glActiveTexture(GL_TEXTURE2)
            glBindTexture(GL_TEXTURE_2D, glyphs)
        }
    }

    companion object {
        private const val COMPOSITE = """#extension GL_OES_EGL_image_external : require
            precision highp float;
            varying vec2 v;
            uniform samplerExternalOES image;
            uniform sampler2D qr;
            uniform sampler2D atlas;
            uniform mat4 transform;
            uniform float slot;
            uniform float seconds;
            uniform vec2 scale;
            const vec3 ink = vec3(.02, .085, .09);
            const vec3 gold = vec3(1., .71, .13);
            float glyph(vec2 p) { return texture2D(atlas, p / vec2(512., 256.)).a; }
            float digit(vec2 p, float number) {
                return glyph(vec2(mod(p.x, 32.) + 32. * number, p.y));
            }
            void main() {
                vec2 st = (v - .5) / scale + .5;
                vec3 c = texture2D(image, (transform * vec4(st, 0., 1.)).xy).rgb;
                if (min(st.x, st.y) < 0. || max(st.x, st.y) > 1.) c = vec3(0.);
                vec2 p = vec2(v.x, 1. - v.y) * vec2(1920., 1080.);
                float phase = mod(slot, 150.);
                if (p.y < 52. && p.x < 720.) {
                    float bit = floor(p.x / 36.);
                    c = vec3(mod(floor(slot / exp2(bit)), 2.));
                }
                if (p.y > 1048.) c = p.x < 1920. * phase / 150. ? gold : ink;
                if (p.y >= 690. && p.y < 980. && p.x >= 1560. && p.x < 1850.) {
                    c = texture2D(qr, (p - vec2(1560.,690.)) / 290.).rgb;
                }
                if (distance(p, vec2(120. + mod(slot, 180.) * 7., 585.)) < 24.) c = gold;
                vec2 label = p - vec2(96., 940.);
                if (label.y >= 0. && label.y < 52. && label.x >= 0. && label.x < 790.) {
                    float mask = 0.;
                    if (label.x < 280.) mask = glyph(label + vec2(0., 64.));
                    else if (label.x < 504.) {
                        vec2 pos = label - vec2(280., 0.);
                        float place = 6. - floor(pos.x / 32.);
                        mask = digit(pos, mod(floor(slot / pow(10., place)), 10.));
                    } else if (label.x >= 528. && label.x < 784.) {
                        vec2 pos = label - vec2(528., 0.);
                        float i = floor(pos.x / 32.);
                        float n = i < 2. ? floor(seconds / 3600.) :
                            (i < 5. ? mod(floor(seconds / 60.), 60.) : mod(seconds, 60.));
                        float d = mod(i, 3.);
                        mask = digit(pos, d == 2. ? 10. : (d == 0. ? floor(n / 10.) : mod(n, 10.)));
                    }
                    c = mix(ink, label.x < 280. ? gold : vec3(1.), mask);
                }
                vec2 feed = p - vec2(780. + 3. * min(phase, 60.), 80.);
                if (feed.x >= 0. && feed.x < 260. && feed.y >= 0. && feed.y < 60.) {
                    float row = phase < 60. ? 128. : 192.;
                    c = mix(phase < 60. ? vec3(.0,.54,.28) : ink,
                            vec3(1.), glyph(feed + vec2(0.,row)));
                }
                gl_FragColor = vec4(c, 1.);
            }"""
    }
}

/** A held image is always labeled in both the outgoing program and the TV view. */
internal class CameraNotice {
    // Upload both labels once. A drop never allocates a bitmap on the render path.
    private val paused = label("Camera paused", 260, 52, 28f)
    private val reconnecting = label("Camera reconnecting", 640, 88, 40f)

    private fun label(text: String, width: Int, height: Int, size: Float): Int {
        val id = texture(GL_TEXTURE_2D)
        val image = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(image)
        canvas.drawColor(Color.rgb(18, 22, 28))
        canvas.translate(0f, height.toFloat())
        canvas.scale(1f, -1f)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            textAlign = Paint.Align.CENTER
            typeface = Typeface.DEFAULT_BOLD
            textSize = size
        }
        canvas.drawText(text, width / 2f, (height - paint.ascent() - paint.descent()) / 2f, paint)
        GLUtils.texImage2D(GL_TEXTURE_2D, 0, image, 0)
        image.recycle()
        return id
    }

    fun draw(blit: Quad, slate: Boolean) {
        if (slate) {
            glViewport((WIDTH - 640) / 2, (HEIGHT - 88) / 2, 640, 88)
            blit.draw(reconnecting)
        } else {
            glViewport(64, 152, 260, 52)
            blit.draw(paused)
        }
        glViewport(0, 0, WIDTH, HEIGHT)
    }
}
