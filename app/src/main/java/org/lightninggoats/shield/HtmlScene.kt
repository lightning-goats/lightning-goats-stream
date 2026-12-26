package org.lightninggoats.shield

import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.opengl.GLES30.*

/** Exactly two layers. Android Canvas producers supply premultiplied RGBA.
 * The operator panel and every laboratory primitive live outside this shader. */
internal class HtmlScene(private val layer: HtmlLayer, fullFrame: Boolean) : Composition {
    // Both SurfaceTexture transforms and aspect correction are affine.
    // Evaluate them at four vertices, interpolating in high precision.
    // The camera aspect stays fixed for this scene. Omit two interpolated
    // coordinates and the per-pixel bounds test for the normal 16:9 feed.
    private val defines = if (fullFrame) "#define FULL_FRAME\n" else ""
    private val quad = Quad(vertex = defines + """
        attribute vec2 position;
        attribute vec2 uv;
        uniform mat4 cameraMatrix;
        uniform mat4 pageMatrix;
        uniform vec2 scale;
        #ifndef FULL_FRAME
        varying highp vec2 st;
        #endif
        varying highp vec4 coords;
        void main() {
            gl_Position = vec4(position, 0., 1.);
            #ifdef FULL_FRAME
            vec2 st = uv;
            #else
            st = (uv - .5) / scale + .5;
            #endif
            coords.xy = (cameraMatrix * vec4(st, 0., 1.)).xy;
            coords.zw = (pageMatrix * vec4(uv, 0., 1.)).xy;
        }
    """.trimIndent(), fragment = defines + """
        #extension GL_OES_EGL_image_external : require
        precision highp float;
        #ifndef FULL_FRAME
        varying highp vec2 st;
        #endif
        varying highp vec4 coords;
        uniform samplerExternalOES image;
        uniform samplerExternalOES page;
        uniform bool ready;
        void main() {
            vec3 color = texture2D(image, coords.xy).rgb;
            #ifndef FULL_FRAME
            if (min(st.x, st.y) < 0. || max(st.x, st.y) > 1.) color = vec3(0.);
            #endif
            if (ready) {
                vec4 ink = texture2D(page, coords.zw);
                color = ink.rgb + (1. - ink.a) * color;
            }
            gl_FragColor = vec4(color, 1.);
        }
    """.trimIndent())
    private val transform = quad.uniform("cameraMatrix")
    private val html = quad.uniform("pageMatrix")
    private val aspect = quad.uniform("scale")
    private val visible = quad.uniform("ready")
    private val cameraState = MatrixState()
    private val pageState = MatrixState()
    private var lastReady = false // Uniforms start at zero after link.

    init {
        glUseProgram(quad.program)
        glUniform1i(quad.uniform("page"), 1)
    }

    // During a camera outage, draw the live page last so even transient
    // payment graphics have priority over the camera status label.
    private val pageOnly = Quad(vertex = """
        attribute vec2 position;
        attribute vec2 uv;
        uniform mat4 pageMatrix;
        varying highp vec2 v;
        void main() {
            gl_Position = vec4(position, 0., 1.);
            v = (pageMatrix * vec4(uv, 0., 1.)).xy;
        }
    """.trimIndent(), fragment = """
        #extension GL_OES_EGL_image_external : require
        precision highp float;
        varying highp vec2 v;
        uniform samplerExternalOES image;
        void main() {
            gl_FragColor = texture2D(image, v);
        }
    """.trimIndent())
    private val pageOnlyMatrix = pageOnly.uniform("pageMatrix")

    fun drawHeld(source: Int, matrix: FloatArray, ratio: Float, slate: Boolean, notice: CameraNotice, blit: Quad) {
        val ready = layer.latch()
        if (slate) {
            glClearColor(0f, 0f, 0f, 1f)
            glClear(GL_COLOR_BUFFER_BIT)
        } else {
            composite(source, matrix, ratio, false)
        }
        notice.draw(blit, slate)
        if (!ready) return
        glEnable(GL_BLEND)
        glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
        pageOnly.draw(layer.textureId, GL_TEXTURE_EXTERNAL_OES) {
            glUniformMatrix4fv(pageOnlyMatrix, 1, false, layer.transform, 0)
        }
        glDisable(GL_BLEND)
    }

    override fun draw(source: Int, matrix: FloatArray, slot: Long, ratio: Float) {
        composite(source, matrix, ratio, layer.latch())
    }

    private fun composite(source: Int, matrix: FloatArray, ratio: Float, ready: Boolean) {
        quad.draw(source, GL_TEXTURE_EXTERNAL_OES) {
            if (cameraState.changed(matrix)) glUniformMatrix4fv(transform, 1, false, matrix, 0)
            if (ready && pageState.changed(layer.transform)) {
                glUniformMatrix4fv(html, 1, false, layer.transform, 0)
            }
            if (aspect >= 0) glUniform2f(aspect, minOf(1f, ratio), minOf(1f, 1f / ratio))
            if (ready != lastReady) {
                glUniform1i(visible, if (ready) 1 else 0)
                lastReady = ready
            }
            glActiveTexture(GL_TEXTURE1)
            glBindTexture(GL_TEXTURE_EXTERNAL_OES, if (ready) layer.textureId else source)
        }
    }
}
