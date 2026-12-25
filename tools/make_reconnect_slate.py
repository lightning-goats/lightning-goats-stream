"""Build the LG1 video-only slate locally. Runtime needs no encoder or fonts."""
from pathlib import Path
import subprocess
import av
from PIL import Image, ImageDraw, ImageFont


def build():
    image = Image.new("RGB", (1920, 1080), "#101b24")
    draw = ImageDraw.Draw(image)
    font = subprocess.check_output(["fc-match", "-f", "%{file}", "Noto Sans"], text=True)
    for y, size, color, label in [
        (410, 44, "#ffc477", "LIGHTNING GOATS"),
        (530, 94, "white", "Reconnecting"),
        (658, 38, "#c0d2dd", "Waiting for the live camera feed"),
    ]:
        draw.text((960, y), label, font=ImageFont.truetype(font, size), fill=color, anchor="mm")
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 1920, 1080, "yuv420p"
    from fractions import Fraction
    encoder.time_base = Fraction(1, 30)
    encoder.framerate = Fraction(30, 1)
    encoder.options = {"preset": "medium", "crf": "20", "tune": "zerolatency",
                       "x264-params": "sps-id=15:keyint=30:repeat-headers=1:annexb=0:threads=1"}
    result = bytearray()
    for i in range(30):
        frame = av.VideoFrame.from_image(image).reformat(format="yuv420p")
        frame.pts = i
        packet, = encoder.encode(frame)
        assert packet.is_keyframe == (i == 0)
        # Retain only parameter sets and slices, excluding encoder strings.
        body = bytes(packet)
        data = bytearray([23 if i == 0 else 39, 1, 0, 0, 0])
        while body:
            n = int.from_bytes(body[:4], "big")
            assert 0 < n <= len(body) - 4
            if body[4] & 31 in (1, 5, 7, 8):
                data.extend(body[:4+n])
            body = body[4+n:]
        assert len(data) > 10
        result.extend(len(data).to_bytes(4, "big") + data)
    Path(__file__).with_name("relay").joinpath("reconnecting.avc").write_bytes(result)


if __name__ == "__main__":
    build()
