"""Image and video helpers: sort artwork from photos, make the artwork slide, build reels."""
import io
import pathlib
import subprocess
import tempfile

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

FONTS = pathlib.Path(__file__).resolve().parent  # .ttf files sit next to this file
W, H = 1080, 1350
CREAM, INK, NIGHT = (236, 229, 216), (30, 26, 22), (19, 18, 16)


def font(name, size, wght=None):
    f = ImageFont.truetype(str(FONTS / name), size)
    if wght:
        try:
            f.set_variation_by_axes([wght, 125] if 'Archivo' in name else [wght])
        except Exception:
            pass
    return f


def open_image(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    return im.convert('RGB')


def is_artwork(im: Image.Image) -> bool:
    """Artwork has a plain white background all round; a photo doesn't."""
    small = im.convert('L').resize((200, 200))
    px = small.load()
    b = 8  # border width in pixels of the small image
    sides = {
        'top': [px[x, y] for x in range(200) for y in range(b)],
        'bottom': [px[x, y] for x in range(200) for y in range(200 - b, 200)],
        'left': [px[x, y] for x in range(b) for y in range(200)],
        'right': [px[x, y] for x in range(200 - b, 200) for y in range(200)],
    }
    white_sides = sum(1 for v in sides.values() if sum(1 for p in v if p >= 238) / len(v) > 0.6)
    return white_sides >= 3


def to_jpeg(im: Image.Image, path: pathlib.Path, size=None, quality=92):
    if size:
        im = ImageOps.fit(im, size, Image.LANCZOS, centering=(0.5, 0.45))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, 'JPEG', quality=quality, optimize=True)


def _paper(color, seed=1):
    base = Image.new('RGB', (W, H), color)
    noise = Image.effect_noise((W, H), 18).convert('L').filter(ImageFilter.GaussianBlur(0.6))
    return Image.blend(base, Image.merge('RGB', [noise] * 3), 0.06)


def _spaced(draw, cx, y, text, fnt, fill, spacing):
    widths = [draw.textlength(c, font=fnt) for c in text]
    x = cx - (sum(widths) + spacing * (len(text) - 1)) / 2
    for c, w in zip(text, widths):
        draw.text((x, y), c, font=fnt, fill=fill)
        x += w + spacing


def artwork_slide(art: Image.Image, title: str, sub: str) -> Image.Image:
    """Artwork on cream paper, like a print in a lookbook. Works for ink and colour art."""
    bg = _paper(CREAM)
    a = art.convert('RGB')
    # push near-white to pure white so the paper shows through cleanly
    a = a.point(lambda v: 255 if v > 232 else v)
    s = min(820 / a.width, 1000 / a.height)
    a = a.resize((max(1, int(a.width * s)), max(1, int(a.height * s))), Image.LANCZOS)
    x, y = (W - a.width) // 2, 120
    region = bg.crop((x, y, x + a.width, y + a.height))
    bg.paste(ImageChops.multiply(region, a), (x, y))
    d = ImageDraw.Draw(bg)
    _spaced(d, W / 2, 52, 'ANAKH STUDIO', font('Archivo.ttf', 22, 800), INK, 9)
    t = font('CormorantItalic.ttf', 64, 600)
    d.text(((W - d.textlength(title, font=t)) / 2, 1150), title, font=t, fill=INK)
    _spaced(d, W / 2, 1240, sub.upper(), font('IBMPlexMono-Medium.ttf', 20), (90, 80, 70), 3)
    return bg


def _ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return 'ffmpeg'


def _label_png(path, w, h, lines):
    """Transparent PNG with text lines: [(text, font_name, size, wght, colour, y, spacing)]."""
    im = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    for text, fname, size, wght, colour, y, spacing in lines:
        f = font(fname, size, wght)
        if spacing:
            _spaced(d, w / 2, y, text, f, colour, spacing)
        else:
            d.text(((w - d.textlength(text, font=f)) / 2, y), text, font=f, fill=colour)
    im.save(path)


def build_reel(photos, out_path, seconds=3.0):
    """Slow push-in on each photo, soft cross-fades, end card. Silent track (add a song in Instagram)."""
    ff = _ffmpeg()
    tmp = pathlib.Path(tempfile.mkdtemp())
    top = tmp / 'top.png'
    _label_png(top, 1080, 1920, [('ANAKH STUDIO', 'Archivo.ttf', 26, 800, (255, 255, 255, 230), 72, 8)])
    end_png = tmp / 'end.png'
    bg = Image.new('RGB', (1080, 1920), NIGHT)
    d = ImageDraw.Draw(bg)
    _spaced(d, 540, 820, 'ANAKH STUDIO', font('Archivo.ttf', 54, 800), CREAM, 14)
    t = font('CormorantItalic.ttf', 70, 600)
    line = 'New drop · link in bio'
    d.text(((1080 - d.textlength(line, font=t)) / 2, 925), line, font=t, fill=CREAM)
    _spaced(d, 540, 1060, 'OVERSIZED · HEAVYWEIGHT · PRINTED TO ORDER', font('IBMPlexMono-Medium.ttf', 24), CREAM, 2)
    bg.save(end_png)

    frames = int(seconds * 30)
    segs = []
    for i, p in enumerate(photos):
        seg = tmp / f'seg{i}.mp4'
        vf = (f"[0:v]scale=-2:3840:flags=lanczos,crop=2160:3840,"
              f"zoompan=z='1+0.07*on/{frames}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=30[b];"
              "[b][1:v]overlay=0:0")
        subprocess.run([ff, '-y', '-loop', '1', '-framerate', '30', '-t', str(seconds), '-i', str(p), '-i', str(top),
                        '-filter_complex', vf, '-r', '30', '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'veryfast',
                        '-crf', '19', str(seg)], check=True, capture_output=True)
        segs.append((seg, seconds))
    end = tmp / 'end.mp4'
    subprocess.run([ff, '-y', '-loop', '1', '-framerate', '30', '-t', '2.4', '-i', str(end_png), '-vf', 'fade=in:st=0:d=0.4',
                    '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19', str(end)],
                   check=True, capture_output=True)
    segs.append((end, 2.4))

    x = 0.35
    args, fc, last, offset = [], [], '[0:v]', 0.0
    for s, _ in segs:
        args += ['-i', str(s)]
    for k in range(1, len(segs)):
        offset += segs[k - 1][1] - x
        fc.append(f"{last}[{k}:v]xfade=transition=fade:duration={x}:offset={offset:.3f}[v{k}]")
        last = f'[v{k}]'
    total = sum(d for _, d in segs) - x * (len(segs) - 1)
    cmd = [ff, '-y', *args, '-f', 'lavfi', '-t', f'{total:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
    if fc:
        cmd += ['-filter_complex', ';'.join(fc), '-map', last]
    else:
        cmd += ['-map', '0:v']
    cmd += ['-map', f'{len(segs)}:a', '-shortest', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
            '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', str(out_path)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_path
