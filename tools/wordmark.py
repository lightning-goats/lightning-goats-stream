"""Regenerate only the Android banner lettering. No edits to the operator's PNG."""
from pathlib import Path
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

FONT = Path("/usr/share/fonts/julietaula-montserrat-fonts")
RES = Path(__file__).resolve().parents[1] / "app/src/main/res/drawable"


def label(text, x, y, width, tracking, weight, color):
    font = TTFont(FONT / f"Montserrat-{weight}.otf")
    glyphs = font.getGlyphSet()
    keys = [font.getBestCmap()[ord(ch)] for ch in text]
    size = (width - tracking * (len(text) - 1)) / sum(glyphs[k].width for k in keys)
    for key in keys:
        pen = SVGPathPen(glyphs, ntos=lambda v: f"{v:.2f}".rstrip("0").rstrip("."))
        glyphs[key].draw(TransformPen(pen, (size, 0, 0, -size, x, y)))
        yield f'    <path android:fillColor="{color}" android:pathData="{pen.getCommands()}"/>'
        x += glyphs[key].width * size + tracking


if __name__ == "__main__":
    text = ['<!-- Montserrat outlines. Regenerate with tools/wordmark.py. -->',
            '<vector xmlns:android="http://schemas.android.com/apk/res/android"',
            '    android:width="160dp" android:height="90dp" android:viewportWidth="320" android:viewportHeight="180">',
            '    <path android:fillColor="#0F1520" android:pathData="M0,0H320V180H0Z"/>',
            *label("LIGHTNING", 137, 62, 163, .3, "ExtraBold", "#FFF8EC"),
            *label("GOATS", 135, 105, 166, -.5, "Black", "#FFF8EC"),
            *label("SHIELD", 138, 135, 163, 13, "ExtraBold", "#FF8621"),
            '</vector>']
    (RES / "wordmark.xml").write_text("\n".join(text) + "\n")
