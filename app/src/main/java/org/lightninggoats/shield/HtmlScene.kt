package org.lightninggoats.shield

import android.opengl.GLES11Ext.GL_TEXTURE_EXTERNAL_OES
import android.opengl.GLES30.*

/** Exactly two layers. Android Canvas producers supply premultiplied RGBA.
 * The operator panel and every laboratory primitive live outside this shader. */
internal class HtmlScene(private val layer: HtmlLayer) : Composition {
    private val quad = Quad("""
        #extension GL_OES_EGL_image_external : require
        precision highp float;
        varying vec2 v;
        uniform samplerExternalOES image;
        uniform samplerExternalOES page;
        uniform mat4 cameraMatrix;
        uniform mat4 pageMatrix;
        uniform vec2 scale;
        uniform bool ready;
        void main() {
            vec2 st = (v - .5) / scale + .5;
            vec3 color = texture2D(image, (cameraMatrix * vec4(st, 0., 1.)).xy).rgb;
            if (min(st.x, st.y) < 0. || max(st.x, st.y) > 1.) color = vec3(0.);
            if (ready) {
                vec4 ink = texture2D(page, (pageMatrix * vec4(v, 0., 1.)).xy);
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
