package org.lightninggoats.shield

import com.google.zxing.common.BitMatrix
import com.google.zxing.qrcode.decoder.Decoder
import java.security.MessageDigest

/** Optional private receiver test. Read the site's generated QR modules from
 * their SVG, decode without following links, retain only a comparison digest. */
internal object OverlayProof {
    fun digest(bits: String, lightning: Boolean): String? {
        val size = kotlin.math.sqrt(bits.length.toDouble()).toInt()
        if (size !in 21..177 || size % 4 != 1 || size * size != bits.length) return null
        val matrix = BitMatrix(size)
        for ((index, bit) in bits.withIndex()) {
            if (bit == '1') matrix.set(index % size, index / size)
            else if (bit != '0') return null
        }
        val text = runCatching { Decoder().decode(matrix).text }.getOrNull() ?: return null
        if (lightning) {
            if (!text.matches(Regex("LNURL1[A-Z0-9]{8,512}"))) return null
        } else if (text.length > 2048 || !text.matches(
                Regex("creqA[A-Za-z0-9_-]+={0,2}|CREQB1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]+"))) return null
        return MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") {
            (it.toInt() and 255).toString(16).padStart(2, '0')
        }
    }

    const val MODULES = """(function(){
        function grid(id) {
            const svg = document.querySelector(id + ' svg');
            if (!svg) return '';
            const side = svg.viewBox.baseVal.width - 8;
            if (!Number.isInteger(side) || side < 21 || side > 177) return '';
            const cells = new Array(side * side).fill('0');
            const path = svg.querySelector('path').getAttribute('d');
            if (path.length > 500000) return '';
            const pattern = /M(\d+),(\d+)h1v1h-1z/g;
            let match;
            while ((match = pattern.exec(path)) !== null) {
                const x = Number(match[1])-4, y = Number(match[2])-4;
                if (x < 0 || y < 0 || x >= side || y >= side) return '';
                cells[y * side + x] = '1';
            }
            return cells.join('');
        }
        return [grid('#qr-image'), grid('#cashu-image')];
    })()"""
}
