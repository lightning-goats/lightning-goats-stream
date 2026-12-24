package org.lightninggoats.shield

import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.opengl.GLES30.*

/** Exactly two layers. Android Canvas producers supply premultiplied RGBA.
 * The operator panel and every laboratory primitive live outside this shader. */
internal class HtmlScene(private val layer: HtmlLayer) : Composition {
    // Both SurfaceTexture transforms and aspect correction are affine.
    // Evaluate them at four vertices, interpolating in high precision.
    private val quad = Quad(vertex = """
        attribute vec2 position;
        attribute vec2 uv;
        uniform mat4 cameraMatrix;
        uniform mat4 pageMatrix;
        uniform vec2 scale;
        varying highp vec2 st;
        varying highp vec4 coords;
        void main() {
            gl_Position = vec4(position, 0., 1.);
            st = (uv - .5) / scale + .5;
            coords.xy = (cameraMatrix * vec4(st, 0., 1.)).xy;
            coords.zw = (pageMatrix * vec4(uv, 0., 1.)).xy;
        }
    """.trimIndent(), fragment = """
        #extension GL_OES_EGL_image_external : require
        precision highp float;
        varying highp vec2 st;
        varying highp vec4 coords;
        uniform samplerExternalOES image;
        uniform samplerExternalOES page;
        uniform bool ready;
        void main() {
            vec3 color = texture2D(image, coords.xy).rgb;
            if (min(st.x, st.y) < 0. || max(st.x, st.y) > 1.) color = vec3(0.);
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
    private val sampler = quad.uniform("page")

    override fun draw(source: Int, matrix: FloatArray, slot: Long, ratio: Float) {
        val ready = layer.latch()
        glViewport(0, 0, WIDTH, HEIGHT)
        glUseProgram(quad.program)
        glUniformMatrix4fv(transform, 1, false, matrix, 0)
        glUniformMatrix4fv(html, 1, false, layer.transform, 0)
        glUniform2f(aspect, minOf(1f, ratio), minOf(1f, 1f / ratio))
        glUniform1i(visible, if (ready) 1 else 0)
        glActiveTexture(GL_TEXTURE1)
        glBindTexture(GL_TEXTURE_EXTERNAL_OES, if (ready) layer.textureId else source)
        glUniform1i(sampler, 1)
        quad.draw(source, GL_TEXTURE_EXTERNAL_OES)
    }
}
