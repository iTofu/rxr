"""Add the Enter keycap to a rendered demo: keycap.py <out-base>  (rewrites <out-base>.gif and .mp4)

rxr never runs anything by itself: it fills in `rxr resume <id>` and the user presses Enter. In the
recording that keystroke is invisible (the hero frame holds still, then the payoff appears), so a
small keycap fades in just before it, shows a pressed state on the exact frame the payoff starts,
and is gone before the green "resumed" line. Standard library only; needs ffmpeg (vhs brings it).

The Enter frame is found from the video: the end of its longest still stretch (the hero; the tape
holds it longest on purpose). Override with KEYCAP_ENTER_FRAME=<n> if the tape ever changes that.
"""
import os
import shutil
import subprocess
import sys

FPS = 25
W, H = 1336, 604
FRAME = W * H * 3
FFMPEG = shutil.which('ffmpeg') or sys.exit('keycap.py: ffmpeg not found')

# Geometry: the lower-right corner of the text area (x 56..1280, y 96..548, see rxr.tape).
# The rows there are empty in the hero and the payoff, so the key never covers text.
KW, KH = 56, 48
X0, Y0 = 1280 - KW, 548 - KH
SS = 4  # supersampling per axis

# Merino Dark: dark face, subtle border, light glyph; pressed = accent fill (the cursor colour).
UP = dict(lip=(0x21, 0x26, 0x2d), border=(0x3d, 0x44, 0x4d), face=(0x16, 0x1b, 0x22),
          glyph=(0xe6, 0xed, 0xf3), top=0, lip_h=3)
DOWN = dict(lip=(0x1f, 0x6f, 0xeb), border=(0x58, 0xa6, 0xff), face=(0x2f, 0x81, 0xf7),
            glyph=(0xff, 0xff, 0xff), top=2, lip_h=1)  # face 2 px lower, bottom edge unchanged

# Timeline in frames relative to the Enter frame E (25 fps): (offset, opacity, pressed).
# Fade in from E-8 (~0.32 s before), pressed E..E+3 (160 ms), fade out, gone at E+14 (~0.56 s
# after), i.e. two frames before the green "resumed" line.
TIMELINE = ([(-8, .25, 0), (-7, .5, 0), (-6, .75, 0)] + [(k, 1., 0) for k in range(-5, 0)]
            + [(k, 1., 1) for k in range(0, 4)] + [(k, 1., 0) for k in range(4, 10)]
            + [(10, .8, 0), (11, .6, 0), (12, .4, 0), (13, .2, 0)])


def in_rrect(x, y, x0, y0, x1, y1, r):
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return x0 <= x <= x1 and y0 <= y <= y1 and (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def near_seg(x, y, seg, hw):
    (ax, ay), (bx, by) = seg
    dx, dy = bx - ax, by - ay
    t = max(0., min(1., ((x - ax) * dx + (y - ay) * dy) / float(dx * dx + dy * dy)))
    return (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2 <= hw * hw


def glyph(cx, cy):
    """The return symbol: down the right side, left along the bottom, arrowhead at the left."""
    r, l, b = cx + 12, cx - 12, cy + 4
    return [((r, cy - 9), (r, b)), ((r, b), (l, b)), ((l, b), (l + 6, b - 6)), ((l, b), (l + 6, b + 6))]


def raster(s):
    """Premultiplied RGBA tile, KW x KH, as a list of (r, g, b, a) floats."""
    top, bot = s['top'], KH - s['lip_h']
    segs = glyph(KW / 2., (top + bot) / 2.)
    tile = []
    for py in range(KH):
        for px in range(KW):
            acc = [0., 0., 0., 0.]
            for sy in range(SS):
                for sx in range(SS):
                    x, y = px + (sx + .5) / SS, py + (sy + .5) / SS
                    c = None
                    if in_rrect(x, y, 0, top, KW, KH, 8):
                        c = s['lip']
                    if in_rrect(x, y, 0, top, KW, bot, 8):
                        c = s['border']
                    if in_rrect(x, y, 1, top + 1, KW - 1, bot - 1, 7):
                        c = s['face']
                        if any(near_seg(x, y, g, 1.3) for g in segs):
                            c = s['glyph']
                    if c:
                        acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]; acc[3] += 1
            n = SS * SS
            tile.append((acc[0] / n, acc[1] / n, acc[2] / n, acc[3] / n))
    return tile


def paint(buf, tile, op):
    for i, (r, g, b, a) in enumerate(tile):
        if a == 0:
            continue
        o = ((Y0 + i // KW) * W + X0 + i % KW) * 3
        k = 1 - a * op
        buf[o] = round(buf[o] * k + r * op)
        buf[o + 1] = round(buf[o + 1] * k + g * op)
        buf[o + 2] = round(buf[o + 2] * k + b * op)


def enter_frame(src):
    """End of the longest still stretch: frames compared at 300x158 grey, a change is >6 levels."""
    w, h = 300, 158
    p = subprocess.run([FFMPEG, '-v', 'error', '-i', src, '-vf', 'scale=%d:%d,format=gray' % (w, h),
                        '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
    n = len(p) // (w * h)
    best, start, prev = (0, 0), 0, None
    for i in range(n):
        f = p[i * w * h:(i + 1) * w * h]
        if prev is not None and f != prev and any(abs(a - b) > 6 for a, b in zip(f, prev)):
            best = max(best, (i - start, i))
            start = i
        prev = f
    if best[0] < 3.5 * FPS:
        sys.exit('keycap.py: no still stretch of 3.5 s found; set KEYCAP_ENTER_FRAME')
    return best[1]


def run(src, dst, enc, plan):
    dec = subprocess.Popen([FFMPEG, '-v', 'error', '-i', src, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                           stdout=subprocess.PIPE)
    out = subprocess.Popen([FFMPEG, '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                            '-s', '%dx%d' % (W, H), '-r', str(FPS), '-i', '-'] + enc + [dst],
                           stdin=subprocess.PIPE)
    n = 0
    while True:
        buf = dec.stdout.read(FRAME)
        if len(buf) < FRAME:
            break
        if n in plan:
            buf = bytearray(buf)
            tile, op = plan[n]
            paint(buf, tile, op)
        out.stdin.write(buf)
        n += 1
    out.stdin.close()
    if dec.wait() or out.wait():
        sys.exit('keycap.py: ffmpeg failed on ' + src)
    return n


def main():
    base = sys.argv[1]
    gif, mp4 = base + '.gif', base + '.mp4'
    e = int(os.environ.get('KEYCAP_ENTER_FRAME') or enter_frame(gif))
    tiles = {0: raster(UP), 1: raster(DOWN)}
    plan = {e + k: (tiles[p], op) for k, op, p in TIMELINE}
    # Same encoders vhs uses: one 256-colour palette for the GIF, x264 CRF 20 for the MP4.
    for src, enc in ((gif, ['-filter_complex', 'split[a][b];[a]palettegen=max_colors=256[p];[b][p]paletteuse']),
                     (mp4, ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '20', '-an'])):
        tmp = src + '.keycap' + os.path.splitext(src)[1]
        run(src, tmp, enc, plan)
        os.replace(tmp, src)
    print('keycap: Enter at frame %d (%.2f s), key at %d,%d %dx%d' % (e, e / float(FPS), X0, Y0, KW, KH))


if __name__ == '__main__':
    main()
