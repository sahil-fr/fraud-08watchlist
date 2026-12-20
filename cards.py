"""cards.py - profile / stats card engine for FraudsWatchlist bot.
Usage in bot:  from cards import generate_profile_card, generate_stats_card_cached, get_font, _parse_amount
"""
import os, io, re, math, time, threading, urllib.request, functools, base64, unicodedata
from PIL import Image, ImageDraw, ImageFont, ImageColor, ImageOps, ImageChops

# =====================================================================
#  CARD ENGINE  (fast + high detail)
#  - every static layer (backgrounds, glass boxes, icons, labels) is built once and cached
#  - per request only avatar / names / numbers are drawn
# =====================================================================

CARD_S = 1.25  # render scale vs. 1280px design (1600px output)

def _s(v):
    return int(round(v * CARD_S))

def _c(h):
    return ImageColor.getrgb(h)

# Heavy text (username, names, numbers, badges) -> Lexend (wide but clean, normal digits)
# Light text (labels, alert lines)               -> Syne (matches the reference labels)
# Both are variable fonts downloaded once on first run; Roboto is the fallback.
HEAVY_FONT_URL = "https://github.com/google/fonts/raw/main/ofl/lexend/Lexend%5Bwght%5D.ttf"
HEAVY_FONT_FILE = "Lexend-VF.ttf"
LIGHT_FONT_URL = "https://github.com/google/fonts/raw/main/ofl/syne/Syne%5Bwght%5D.ttf"
LIGHT_FONT_FILE = "Syne-VF.ttf"
_WEIGHT_VALUE = {'black': 800, 'bold': 700, 'medium': 500, 'regular': 400}

_FONT_URL = "https://github.com/googlefonts/roboto/raw/main/src/hinted/"
_FONT_FILES = {
    'black': "Roboto-Black.ttf",
    'bold': "Roboto-Bold.ttf",
    'medium': "Roboto-Medium.ttf",
    'regular': "Roboto-Regular.ttf",
}
_SYS_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
_font_paths = {}
_font_lock = threading.Lock()

def _download(url, name, min_size):
    if not os.path.exists(name) or os.path.getsize(name) < min_size:
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                data = r.read()
            if len(data) > min_size:
                with open(name, "wb") as f:
                    f.write(data)
        except Exception:
            pass
    return name if (os.path.exists(name) and os.path.getsize(name) > min_size) else None

def _font_path(weight):
    with _font_lock:
        if weight in _font_paths:
            return _font_paths[weight]
        _font_paths[weight] = _download(_FONT_URL + _FONT_FILES[weight], _FONT_FILES[weight], 10000)
        return _font_paths[weight]

def _vf_path(kind):
    with _font_lock:
        key = '_' + kind
        if key not in _font_paths:
            if kind == 'heavy':
                _font_paths[key] = _download(HEAVY_FONT_URL, HEAVY_FONT_FILE, 50000)
            else:
                _font_paths[key] = _download(LIGHT_FONT_URL, LIGHT_FONT_FILE, 50000)
        return _font_paths[key]

@functools.lru_cache(maxsize=512)
def _font(weight, size):
    kind = 'heavy' if weight in ('black', 'bold') else 'light'
    vp = _vf_path(kind)
    if vp:
        try:
            f = ImageFont.truetype(vp, size)
            f.set_variation_by_axes([_WEIGHT_VALUE[weight]])
            return f
        except Exception:
            pass
    return _roboto_or_sys(weight, size)

@functools.lru_cache(maxsize=512)
def _roboto_or_sys(weight, size):
    order = {'black': ['black', 'bold', 'medium', 'regular'], 'bold': ['bold', 'medium', 'regular'],
             'medium': ['medium', 'regular', 'bold'], 'regular': ['regular', 'medium', 'bold']}[weight]
    for w in order:
        p = _font_path(w)
        if p:
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    for pth in _SYS_FONTS:
        if os.path.exists(pth):
            try:
                return ImageFont.truetype(pth, size)
            except Exception:
                pass
    return ImageFont.load_default()

@functools.lru_cache(maxsize=256)
def _roboto_strict(weight, size):
    p = _font_path(weight)
    if p:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            return None
    return None

_sig_cache = {}

def _glyph_sig(font, ch):
    """(bbox, hash) of the glyph drawn by `font`; used to spot missing glyphs (boxes / blanks)."""
    key = (id(font), ch)
    if key not in _sig_cache:
        try:
            size = int(getattr(font, "size", 40) or 40)
            side = int(size * 2.5) + 20
            im = Image.new('L', (side, side), 0)
            ImageDraw.Draw(im).text((10, 10), ch, font=font, fill=255)
            _sig_cache[key] = (im.getbbox(), hash(im.tobytes()))
        except Exception:
            _sig_cache[key] = None
    return _sig_cache[key]

def _supports(font, text):
    nd = _glyph_sig(font, '\uffff')
    for ch in text:
        if ch.isspace() or ch in '\u200b\u200d\ufe0f':
            continue
        sig = _glyph_sig(font, ch)
        if sig is None:
            continue  # cannot tell -> assume fine
        if sig[0] is None:
            return False  # blank glyph
        if nd is not None and sig == nd:
            return False  # .notdef box
    return True

def _resolve_font(weight, size, text):
    """Pick a font that can really draw `text`; drop characters nobody can draw (emoji, exotic scripts)."""
    f = _font(weight, size)
    if _supports(f, text):
        return f, text
    rf = _roboto_strict(weight, size)
    if rf is not None and _supports(rf, text):
        return rf, text
    clean = ''.join(ch for ch in text if ch.isspace() or _supports(f, ch))
    return f, ' '.join(clean.split())

def get_font(size, bold=False):
    return _font('bold' if bold else 'regular', int(size))

def _preload_fonts():
    _vf_path('heavy')
    _vf_path('light')
    for w in _FONT_FILES:
        _font_path(w)

threading.Thread(target=_preload_fonts, daemon=True).start()

LOGO_B64 = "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"

@functools.lru_cache(maxsize=8)
def _logo(size):
    im = Image.open(io.BytesIO(base64.b64decode(LOGO_B64))).convert("RGBA")
    return im.resize((size, size), Image.LANCZOS)

# ---------------- primitive helpers ----------------
def _vgrad(size, top, bottom):
    w, h = size
    g = Image.linear_gradient('L').resize((max(w, 1), max(h, 1)), Image.BILINEAR)
    return Image.composite(Image.new('RGB', (w, h), bottom), Image.new('RGB', (w, h), top), g)

def _is_grad(c):
    return isinstance(c, tuple) and len(c) == 2 and isinstance(c[0], tuple)

def _fill_img(size, c):
    if _is_grad(c):
        return _vgrad(size, c[0], c[1])
    return Image.new('RGB', size, c)

def _paste_mask(img, mask, xy, fill, alpha=1.0):
    f = _fill_img(mask.size, fill)
    m = mask if alpha >= 1.0 else mask.point(lambda v: int(v * alpha))
    img.paste(f, xy, m)

@functools.lru_cache(maxsize=64)
def _rr_mask(w, h, r):
    k = 4
    m = Image.new('L', (w * k, h * k), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * k - 1, h * k - 1], radius=r * k, fill=255)
    return m.resize((w, h), Image.LANCZOS)

@functools.lru_cache(maxsize=64)
def _ring_mask(w, h, r, bw):
    outer = _rr_mask(w, h, r)
    inner = Image.new('L', (w, h), 0)
    inner.paste(_rr_mask(w - 2 * bw, h - 2 * bw, max(r - bw, 1)), (bw, bw))
    return ImageChops.subtract(outer, inner)

@functools.lru_cache(maxsize=32)
def _circle_mask(d):
    k = 4
    m = Image.new('L', (d * k, d * k), 0)
    ImageDraw.Draw(m).ellipse([0, 0, d * k - 1, d * k - 1], fill=255)
    return m.resize((d, d), Image.LANCZOS)

def _rrect(img, x0, y0, x1, y1, r, fill, border=None, bw=1.6, alpha=1.0, border_alpha=1.0):
    w, h, rr = _s(x1 - x0), _s(y1 - y0), _s(r)
    _paste_mask(img, _rr_mask(w, h, rr), (_s(x0), _s(y0)), fill, alpha)
    if border is not None:
        _paste_mask(img, _ring_mask(w, h, rr, max(1, _s(bw))), (_s(x0), _s(y0)), border, border_alpha)

def _circle(img, cx, cy, d, fill, alpha=1.0):
    dp = _s(d)
    _paste_mask(img, _circle_mask(dp), (_s(cx) - dp // 2, _s(cy) - dp // 2), fill, alpha)

def _glow(img, cx, cy, r, color, strength=1.0):
    rr = _s(r)
    g = ImageOps.invert(Image.radial_gradient('L')).resize((rr * 2, rr * 2), Image.BILINEAR)
    g = g.point(lambda v: int(((v / 255.0) ** 2) * 255 * strength))
    img.paste(Image.new('RGB', (rr * 2, rr * 2), color), (_s(cx) - rr, _s(cy) - rr), g)

def _tlen(font, text):
    try:
        return font.getlength(text)
    except Exception:
        return font.getbbox(text)[2]

def _fit_size(weight, text, size, maxw, minimum=14):
    size = int(_s(size))
    lim = _s(maxw)
    mn = _s(minimum)
    while size > mn:
        f, t = _resolve_font(weight, size, text)
        if _tlen(f, t) <= lim:
            break
        size -= 2
    return size

def _text(img, x, y, text, weight, size, fill, align='l', maxw=None, minimum=14):
    """x,y in design px. y = vertical centre. fill: rgb or (top,bottom) gradient."""
    text = unicodedata.normalize("NFKC", str(text))  # fancy unicode letters (𝗡𝗼𝘅) -> plain Nox
    px = _fit_size(weight, text, size, maxw, minimum) if maxw else _s(size)
    font, text = _resolve_font(weight, px, text)
    if not text.strip():
        return 0
    wlen = _tlen(font, text)
    left = _s(x) - (wlen / 2 if align == 'c' else (wlen if align == 'r' else 0))
    cy = _s(y)
    if not _is_grad(fill):
        ImageDraw.Draw(img).text((left, cy), text, font=font, fill=fill, anchor='lm')
        return wlen
    try:
        l, t, r, b = font.getbbox(text, anchor='lm')
    except Exception:
        l, t, r, b = 0, -px // 2, int(wlen), px // 2
    w, h = int(r - l) + 6, int(b - t) + 6
    m = Image.new('L', (w, h), 0)
    try:
        ImageDraw.Draw(m).text((3 - l, 3 - t), text, font=font, fill=255, anchor='lm')
    except Exception:
        ImageDraw.Draw(m).text((3, 3), text, font=font, fill=255)
    img.paste(_vgrad((w, h), fill[0], fill[1]), (int(left + l - 3), int(cy + t - 3)), m)
    return wlen

def _segments(img, x, y, segs, weight, size, normal, accent):
    px = _s(size)
    font = _font(weight, px)
    d = ImageDraw.Draw(img)
    cx = _s(x)
    for t, acc in segs:
        d.text((cx, _s(y)), t, font=font, fill=accent if acc else normal, anchor='lm')
        cx += _tlen(font, t)

# ---------------- icons (smooth AA masks, 256x256) ----------------
def _P(k, pts):
    return [(x * k, y * k) for x, y in pts]

def _E(d, k, box, fill=255):
    d.ellipse([v * k for v in box], fill=fill)

def _R(d, k, box, r, fill=255):
    d.rounded_rectangle([v * k for v in box], radius=r * k, fill=fill)

def _G(d, k, pts, fill=255):
    d.polygon(_P(k, pts), fill=fill)

def _L(d, k, pts, w, fill=255):
    d.line(_P(k, pts), fill=fill, width=int(w * k), joint='curve')
    for x, y in (pts[0], pts[-1]):
        r = w / 2.0
        d.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=fill)

_SHIELD = [(128, 12), (216, 42), (216, 112), (208, 150), (184, 192), (150, 224), (128, 244),
           (106, 224), (72, 192), (48, 150), (40, 112), (40, 42)]

def _shield(d, k, scale=1.0, fill=255):
    pts = [(128 + (x - 128) * scale, 130 + (y - 130) * scale) for x, y in _SHIELD]
    _G(d, k, pts, fill)

def _star_pts(cx, cy, ro, ri, n=5):
    pts = []
    for i in range(n * 2):
        a = -math.pi / 2 + i * math.pi / n
        r = ro if i % 2 == 0 else ri
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts

def _skull(d, k, cx, cy, s, fill=255, cut=0):
    def T(x, y):
        return (cx + (x - 128) * s, cy + (y - 128) * s)
    def box(x0, y0, x1, y1):
        a, b = T(x0, y0), T(x1, y1)
        return [a[0] * k, a[1] * k, b[0] * k, b[1] * k]
    d.ellipse(box(56, 28, 200, 170), fill=fill)
    d.rounded_rectangle(box(88, 140, 168, 224), radius=int(16 * s * k), fill=fill)
    d.ellipse(box(80, 88, 118, 128), fill=cut)
    d.ellipse(box(138, 88, 176, 128), fill=cut)
    d.polygon([(T(128, 126)[0] * k, T(128, 126)[1] * k), (T(115, 154)[0] * k, T(115, 154)[1] * k), (T(141, 154)[0] * k, T(141, 154)[1] * k)], fill=cut)
    for x in (112, 126, 140):
        d.rectangle(box(x, 190, x + 5, 224), fill=cut)

def _ic_tg(d, k):
    _G(d, k, [(24, 124), (230, 40), (192, 216), (128, 168), (100, 202), (96, 152)])
    _L(d, k, [(102, 152), (200, 80)], 9, fill=0)

def _ic_report(d, k):
    _R(d, k, (26, 28, 230, 186), 36)
    _G(d, k, [(66, 176), (118, 176), (82, 232)])
    for y, x2 in ((70, 188), (102, 188), (134, 140)):
        _R(d, k, (66, y, x2, y + 20), 10, fill=0)

def _ic_victims(d, k):
    _E(d, k, (24, 74, 82, 132)); d.pieslice([v * k for v in (4, 142, 102, 240)], 180, 360, fill=255)
    _E(d, k, (174, 74, 232, 132)); d.pieslice([v * k for v in (154, 142, 252, 240)], 180, 360, fill=255)
    _E(d, k, (84, 26, 172, 114), fill=0); d.pieslice([v * k for v in (48, 120, 208, 280)], 180, 360, fill=0)
    _E(d, k, (92, 34, 164, 106)); d.pieslice([v * k for v in (56, 128, 200, 272)], 180, 360, fill=255)

def _ic_scam(d, k):
    d.pieslice([v * k for v in (48, 30, 208, 190)], 180, 360, fill=255)
    _R(d, k, (30, 104, 226, 136), 16)
    _R(d, k, (58, 146, 198, 214), 34)
    _E(d, k, (80, 164, 120, 194), fill=0)
    _E(d, k, (136, 164, 176, 194), fill=0)

def _ic_bag(d, k):
    _E(d, k, (40, 82, 216, 242))
    _G(d, k, [(90, 92), (166, 92), (188, 44), (68, 44)])
    _R(d, k, (74, 28, 182, 54), 13)
    try:
        d.text((128 * k, 168 * k), "$", font=_font('black', int(120 * k * 0.9)), fill=0, anchor='mm')
    except Exception:
        pass

def _ic_smile(d, k):
    d.ellipse([v * k for v in (22, 22, 234, 234)], outline=255, width=14 * k)
    _E(d, k, (80, 88, 108, 126)); _E(d, k, (148, 88, 176, 126))
    d.arc([v * k for v in (68, 92, 188, 196)], 22, 158, fill=255, width=14 * k)

def _ic_skull(d, k):
    _skull(d, k, 128, 128, 1.0)

def _ic_info(d, k):
    d.ellipse([v * k for v in (20, 20, 236, 236)], outline=255, width=14 * k)
    _E(d, k, (114, 58, 142, 86)); _R(d, k, (114, 104, 142, 192), 10)

def _ic_star(d, k):
    _G(d, k, _star_pts(128, 134, 114, 48))

def _ic_warn(d, k):
    _G(d, k, [(128, 26), (240, 214), (16, 214)])
    for x, y in ((128, 38), (228, 206), (28, 206)):
        _E(d, k, (x - 14, y - 14, x + 14, y + 14))
    _R(d, k, (115, 92, 141, 156), 10, fill=0)
    _E(d, k, (115, 170, 141, 196), fill=0)

def _ic_person(d, k):
    _E(d, k, (80, 30, 176, 126)); d.pieslice([v * k for v in (30, 138, 226, 334)], 180, 360, fill=255)

def _ic_noshield(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.8, fill=0)
    _L(d, k, [(48, 46), (208, 214)], 24, fill=0)
    _L(d, k, [(48, 46), (208, 214)], 12, fill=255)

def _ic_medal(d, k):
    d.ellipse([v * k for v in (20, 20, 236, 236)], outline=255, width=16 * k)
    _G(d, k, _star_pts(128, 134, 70, 29))

def _ic_shieldcheck(d, k):
    _shield(d, k, 1.0)
    _L(d, k, [(80, 126), (112, 160), (178, 90)], 22, fill=0)

def _ic_sealcheck(d, k):
    _E(d, k, (36, 36, 220, 220))
    for i in range(12):
        a = i * math.pi / 6
        cx, cy = 128 + 88 * math.cos(a), 128 + 88 * math.sin(a)
        _E(d, k, (cx - 30, cy - 30, cx + 30, cy + 30))
    _L(d, k, [(78, 130), (113, 166), (180, 92)], 22, fill=0)

def _ic_shield_ok(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _L(d, k, [(84, 128), (114, 158), (172, 94)], 18)

def _ic_shield_skull(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _skull(d, k, 128, 126, 0.64)

def _ic_shield_warn(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _G(d, k, [(128, 66), (178, 164), (78, 164)])
    for x, y in ((128, 76), (170, 158), (86, 158)):
        _E(d, k, (x - 9, y - 9, x + 9, y + 9))
    _R(d, k, (120, 98, 136, 134), 7, fill=0)
    _E(d, k, (120, 142, 136, 156), fill=0)

def _ic_shield_person(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _E(d, k, (102, 66, 154, 118)); d.pieslice([v * k for v in (78, 124, 178, 224)], 180, 360, fill=255)

def _ic_shield_star(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.82, fill=0)
    _G(d, k, _star_pts(128, 134, 52, 22))

_ICONS = {
    'tg': _ic_tg, 'report': _ic_report, 'victims': _ic_victims, 'scam': _ic_scam, 'bag': _ic_bag,
    'smile': _ic_smile, 'skull': _ic_skull, 'info': _ic_info, 'star': _ic_star, 'warn': _ic_warn,
    'person': _ic_person, 'noshield': _ic_noshield, 'medal': _ic_medal, 'shieldcheck': _ic_shieldcheck,
    'sealcheck': _ic_sealcheck, 'shield_ok': _ic_shield_ok, 'shield_skull': _ic_shield_skull,
    'shield_warn': _ic_shield_warn, 'shield_person': _ic_shield_person, 'shield_star': _ic_shield_star,
}

@functools.lru_cache(maxsize=64)
def _icon_base(name):
    k = 3
    im = Image.new('L', (256 * k, 256 * k), 0)
    _ICONS[name](ImageDraw.Draw(im), k)
    return im.resize((256, 256), Image.LANCZOS)

@functools.lru_cache(maxsize=256)
def _icon_mask(name, size):
    return _icon_base(name).resize((size, size), Image.LANCZOS)

def _icon(img, name, cx, cy, size, fill, alpha=1.0):
    sz = _s(size)
    _paste_mask(img, _icon_mask(name, sz), (_s(cx) - sz // 2, _s(cy) - sz // 2), fill, alpha)

@functools.lru_cache(maxsize=16)
def _gloss_mask(d):
    circ = _circle_mask(d)
    g = Image.linear_gradient('L').transpose(Image.FLIP_TOP_BOTTOM).resize((d, d), Image.BILINEAR)
    g = g.point(lambda v: int(v * 0.16) if v > 110 else 0)
    return ImageChops.multiply(circ, g)

def _gloss(img, cx, cy, d):
    dp = _s(d)
    img.paste(Image.new('RGB', (dp, dp), (255, 255, 255)), (_s(cx) - dp // 2, _s(cy) - dp // 2), _gloss_mask(dp))

def _powered_pill(img, cx, cy, h=40, fs=18, **_ignored):
    """Dark-red glass pill, logo overlapping the left edge, 'Powered by' white + '@fraudswatchlist' red."""
    t1, t2 = "Powered by ", "@fraudswatchlist"
    font = _font('medium', _s(fs))
    font_b = _font('bold', _s(fs))
    tw = (_tlen(font, t1) + _tlen(font_b, t2)) / CARD_S
    w = tw + 40 + h
    x0, x1 = cx - w / 2, cx + w / 2
    _rrect(img, x0, cy - h / 2, x1, cy + h / 2, h / 2, ((52, 8, 12), (26, 4, 7)), border=(110, 20, 28), bw=1.4)
    lg = _s(h + 8)
    lg_img = _logo(lg)
    img.paste(lg_img, (_s(x0) - _s(4), _s(cy) - lg // 2), lg_img)
    d = ImageDraw.Draw(img)
    tx = _s(x0 + h + 8)
    d.text((tx, _s(cy)), t1, font=font, fill=(255, 255, 255), anchor='lm')
    d.text((tx + _tlen(font, t1), _s(cy)), t2, font=font_b, fill=(238, 38, 48), anchor='lm')

# ---------------- cap-height based sizing (keeps proportions right for ANY font) ----------------
@functools.lru_cache(maxsize=16)
def _cap_ratio(weight):
    f = _font(weight, 200)
    try:
        bb = f.getbbox("H")
        return max(0.4, (bb[3] - bb[1]) / 200.0)
    except Exception:
        return 0.72

def _cs(weight, cap):
    """design-px font size whose capital letters are `cap` design-px tall."""
    return cap / _cap_ratio(weight)

# ---------------- extra big watermark icons ----------------
def _wm_skull(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.84, fill=0)
    _skull(d, k, 128, 128, 0.68)

def _wm_person(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.84, fill=0)
    _E(d, k, (92, 50, 164, 122)); d.pieslice([v * k for v in (58, 130, 198, 270)], 180, 360, fill=255)

def _wm_star(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.84, fill=0)
    _G(d, k, _star_pts(128, 134, 66, 28))

def _wm_check(d, k):
    _shield(d, k, 1.0); _shield(d, k, 0.84, fill=0)
    _L(d, k, [(80, 130), (114, 164), (178, 92)], 20)

_ICONS.update({'wm_skull': _wm_skull, 'wm_person': _wm_person, 'wm_star': _wm_star, 'wm_check': _wm_check})

# ---------------- themes ----------------
def _T(**kw):
    return kw

THEMES = {
    'scammer': _T(
        main=(236, 52, 52), accent=(236, 48, 48), label=(150, 14, 14),
        metal=((255, 238, 238), (176, 126, 130)), icon=((236, 66, 66), (150, 16, 20)), val=((228, 56, 56), (150, 18, 22)),
        glow=(104, 0, 0), border=(150, 24, 24), wm='wm_skull', wm_alpha=0.08, ring=(3, 5),
        box=((60, 16, 16), (34, 9, 9)), box_border=(84, 24, 24),
        alert=((52, 18, 18), (32, 10, 10)), alert_border=(84, 28, 28),
        badge=((242, 66, 66), (172, 20, 26)), badge_border=(255, 126, 126), badge_x0=968,
        badge_text="SCAMMER", badge_icon='warn', badge_fg=(255, 255, 255), alert_icon='skull',
        lines=[[("This account has been flagged as", 0)], [("a ", 0), ("confirmed scammer", 1), (".", 0)]],
        boxes=[("Reports", 'report', 'num'), ("Victims", 'victims', 'num'), ("Total Scammed", 'bag', 'val')]),
    'resolved': _T(
        main=(232, 176, 60), accent=(240, 178, 62), label=(178, 142, 82),
        metal=((252, 240, 210), (188, 156, 108)), icon=((238, 188, 74), (170, 118, 28)), val=((242, 180, 52), (196, 120, 18)),
        glow=(84, 60, 10), border=(150, 114, 40), wm='noshield', wm_alpha=0.10, ring=(3, 4),
        box=((66, 50, 18), (34, 26, 10)), box_border=(100, 78, 30),
        alert=((54, 42, 16), (32, 26, 12)), alert_border=(92, 72, 30),
        badge=((240, 198, 98), (172, 124, 36)), badge_border=(252, 228, 160), badge_x0=968,
        badge_text="RESOLVED", badge_icon='noshield', badge_fg=(255, 255, 255), alert_icon='info',
        alert_full=True,
        lines=[[("This account was previously flagged as a ", 0), ("scammer", 1), (" but the ", 0), ("appeal was", 1)],
               [("accepted", 1), (". The case has been ", 0), ("resolved", 1), (".", 0)]],
        boxes=[("Reports", 'report', 'num'), ("Scams", 'scam', 'num'), ("Status", 'smile', 'val')]),
    'clean': _T(
        main=(214, 214, 220), accent=(150, 150, 156), label=(132, 132, 138),
        metal=((254, 254, 255), (150, 150, 158)), icon=((228, 228, 234), (142, 142, 150)), val=((214, 214, 218), (128, 128, 134)),
        glow=(60, 60, 66), border=(104, 104, 110), wm='wm_person', wm_alpha=0.08, ring=(3, 3),
        box=((56, 56, 60), (34, 34, 36)), box_border=(86, 86, 92),
        alert=((52, 52, 56), (34, 34, 38)), alert_border=(86, 86, 92),
        badge=((238, 238, 242), (152, 152, 160)), badge_border=(255, 255, 255), badge_x0=889,
        badge_text="NON-SCAMMER", badge_icon='person', badge_fg=(26, 26, 30), alert_icon='info',
        lines=[[("This account has not been flagged.", 0)], [("No suspicious activity found.", 1)]],
        boxes=[("Reports", 'report', 'num'), ("Victims", 'victims', 'num'), ("Status", 'smile', 'val')]),
    'reputable': _T(
        main=(70, 100, 245), accent=(80, 108, 245), label=(52, 78, 208),
        metal=((238, 234, 255), (150, 142, 198)), icon=((88, 116, 242), (48, 64, 200)), val=((92, 114, 238), (54, 64, 186)),
        glow=(14, 32, 116), border=(46, 66, 176), wm='wm_star', wm_alpha=0.10, ring=(5, 1),
        box=((26, 32, 76), (12, 16, 42)), box_border=(42, 56, 124),
        alert=((30, 38, 86), (16, 22, 52)), alert_border=(48, 62, 134),
        badge=((84, 114, 252), (42, 60, 208)), badge_border=(156, 176, 255), badge_x0=953,
        badge_text="REPUTABLE", badge_icon='medal', badge_fg=(255, 255, 255), alert_icon='star',
        alert_full=True,
        lines=[[("Vouched for by the community.", 0)]],
        boxes=[("Reports", 'report', 'num'), ("Scams", 'scam', 'num'), ("Status", 'smile', 'val')]),
    'verified': _T(
        main=(40, 206, 100), accent=(44, 208, 84), label=(30, 150, 44),
        metal=((238, 255, 244), (150, 198, 166)), icon=((52, 216, 112), (20, 142, 68)), val=((52, 216, 112), (20, 142, 68)),
        glow=(0, 96, 28), border=(34, 170, 80), wm='wm_check', wm_alpha=0.11, ring=(6, 1),
        alert=((12, 36, 22), (8, 24, 16)), alert_border=(26, 76, 44),
        badge=((48, 216, 110), (20, 152, 72)), badge_border=(150, 244, 178), badge_x0=993,
        badge_text="VERIFIED", badge_icon='shieldcheck', badge_fg=(255, 255, 255), alert_icon='sealcheck',
        lines=[[("This account has been ", 0), ("scam-checked", 1)], [("and ", 0), ("verified", 1), (" as safe.", 0)]]),
}

def _bg(W, H, T, glows):
    img = Image.new('RGB', (_s(W), _s(H)), (4, 4, 6))
    for cx, cy, r, st in glows:
        _glow(img, cx, cy, r, T['glow'], st)
    return img

def _border(img, color, w=1.6):
    ImageDraw.Draw(img).rectangle([0, 0, img.width - 1, img.height - 1], outline=color, width=max(1, _s(w)))

def _badge(img, T, x1=1199, y0=77, y1=141, cap=19):
    x0 = T['badge_x0'] if x1 == 1199 and (y1 - y0) == 64 else x1 - 206
    _rrect(img, x0, y0, x1, y1, (y1 - y0) / 2, T['badge'], border=T['badge_border'], bw=1.6)
    isz = 36
    avail = (x1 - x0) - 40 - isz - 10
    px = _fit_size('bold', T['badge_text'], _cs('bold', cap), avail, minimum=10)
    font = _font('bold', px)
    tw = _tlen(font, T['badge_text']) / CARD_S
    total = isz + 10 + tw
    sx = x0 + ((x1 - x0) - total) / 2
    cy = (y0 + y1) / 2
    _icon(img, T['badge_icon'], sx + isz / 2, cy, isz, T['badge_fg'])
    ImageDraw.Draw(img).text((_s(sx + isz + 10), _s(cy)), T['badge_text'], font=font, fill=T['badge_fg'], anchor='lm')

def _alert_pill(img, T, x0, y0, x1_max, y1, text_x, icon_d=68, cap_multi=12.5, cap_single=17.5):
    lines = T['lines']
    cap = cap_single if len(lines) == 1 else cap_multi
    fs = _cs('medium', cap)
    avail = x1_max - text_x - 30

    def widest(sz):
        f = _font('medium', _s(sz))
        return max(sum(_tlen(f, t) for t, _a in ln) for ln in lines) / CARD_S

    while fs > 9 and widest(fs) > avail:
        fs -= 0.5
    x1 = x1_max if T.get('alert_full') else min(x1_max, text_x + widest(fs) + 34)

    h = y1 - y0
    _rrect(img, x0, y0, x1, y1, h / 2, T['alert'], border=T['alert_border'], bw=1.4, alpha=0.88)
    icx, icy = x0 + 9 + icon_d / 2, (y0 + y1) / 2
    _circle(img, icx, icy, icon_d, T['icon'])
    _gloss(img, icx, icy, icon_d)
    _icon(img, T['alert_icon'], icx, icy, icon_d * 0.66, (255, 255, 255))
    cy = (y0 + y1) / 2
    gap = fs * 1.55
    ys = [cy] if len(lines) == 1 else [cy - gap / 2, cy + gap / 2]
    for ln, y in zip(lines, ys):
        _segments(img, text_x, y, ln, 'medium', fs, (255, 255, 255), T['accent'])

def _avatar(img, avatar_bytes, x, y, d, T):
    dp = _s(d)
    av = None
    if avatar_bytes:
        try:
            av = ImageOps.fit(Image.open(io.BytesIO(avatar_bytes)).convert('RGB'), (dp, dp), Image.LANCZOS)
        except Exception:
            av = None
    cx, cy = x + d / 2, y + d / 2
    ring_t, gap = T.get('ring', (4, 3))
    _circle(img, cx, cy, d + 2 * (ring_t + gap), T['icon'])
    if gap:
        _circle(img, cx, cy, d + 2 * gap, (3, 3, 5))
    if av is None:
        base = _vgrad((dp, dp), T['alert'][0], T['alert'][1])
        _paste_mask(base, _icon_mask('person', int(dp * 0.5)), (int(dp * 0.25), int(dp * 0.22)), T['label'])
        av = base
    img.paste(av, (_s(x), _s(y)), _circle_mask(dp))

def _safe_name(name, weight):
    """Display name that the card font can draw; emoji / unsupported scripts are dropped, never shown as boxes."""
    name = unicodedata.normalize("NFKC", str(name or ""))
    f, t = _resolve_font(weight, _s(30), name)
    t = t.strip()
    if not t:
        return "Telegram User"
    return t if len(t) <= 40 else t[:38] + "…"

def _tg_badge(img, cx, cy, d, T):
    _circle(img, cx, cy, d, T['icon'])
    _gloss(img, cx, cy, d)
    _icon(img, 'tg', cx - 1, cy, d * 0.58, (255, 255, 255))

# ---------------- profile card ----------------
@functools.lru_cache(maxsize=8)
def _profile_base(key):
    T = THEMES[key]
    img = _bg(1280, 730, T, [(0, 730, 400, 0.9), (1280, 0, 420, 0.85), (1280, 730, 300, 0.4), (0, 0, 220, 0.18)])
    _icon(img, T['wm'], 1040, 392, 590, T['main'], alpha=T['wm_alpha'])
    _border(img, T['border'], 1.6)

    d = ImageDraw.Draw(img)
    lf = _font('bold', _s(_cs('bold', 14.5)))
    d.text((_s(428), _s(84)), "USERNAME", font=lf, fill=T['label'], anchor='lm')
    d.text((_s(428), _s(193)), "DISPLAY NAME", font=lf, fill=T['label'], anchor='lm')

    _badge(img, T)
    _alert_pill(img, T, 428, 299, 1199, 380, 523)

    boxes = [(82, 427), (468, 813), (853, 1199)]
    for (x0, x1), (label, icon, kind) in zip(boxes, T['boxes']):
        _rrect(img, x0, 437, x1, 621, 40, T['box'], border=T['box_border'], bw=1.6, alpha=0.62)
        cx = (x0 + x1) / 2
        _icon(img, icon, cx, 445, 54, T['icon'])
        ly = 492 if kind == 'num' else 510
        ImageDraw.Draw(img).text((_s(cx), _s(ly)), label, font=_font('medium', _s(_cs('medium', 20))), fill=(255, 255, 255), anchor='mm')

    _powered_pill(img, 640, 672, h=40, fs=_cs('medium', 12.5))
    return img

def _render_profile(key, username, display_name, avatar_bytes, values):
    T = THEMES[key]
    img = _profile_base(key).copy()
    _avatar(img, avatar_bytes, 89, 83, 292, T)

    _tg_badge(img, 448, 132, 40, T)
    _text(img, 482, 132, f"@{username}", 'black', _cs('black', 40), T['metal'], maxw=T['badge_x0'] - 482 - 20, minimum=16)
    dn = _safe_name(display_name, 'bold')
    _text(img, 428, 238, dn, 'bold', _cs('bold', 43), T['metal'], maxw=760, minimum=22)

    centers = [254.5, 640.5, 1026]
    kinds = [b[2] for b in T['boxes']]
    for cx, val, kind in zip(centers, values, kinds):
        if kind == 'num':
            _text(img, cx, 550, str(val), 'black', _cs('black', 66), ((255, 255, 255), (232, 232, 238)), align='c', maxw=290, minimum=30)
        else:
            _text(img, cx, 552, str(val), 'black', _cs('black', 46), T['val'], align='c', maxw=292, minimum=22)
    return img

# ---------------- verified card ----------------
@functools.lru_cache(maxsize=1)
def _verified_base():
    T = THEMES['verified']
    img = _bg(1280, 516, T, [(0, 516, 520, 0.95), (1280, 0, 540, 0.95), (1280, 516, 320, 0.45)])
    _icon(img, T['wm'], 640, 270, 500, T['main'], alpha=T['wm_alpha'])
    _border(img, T['border'], 1.6)
    d = ImageDraw.Draw(img)
    lf = _font('bold', _s(_cs('bold', 15.5)))
    d.text((_s(427), _s(139)), "USERNAME", font=lf, fill=T['label'], anchor='lm')
    d.text((_s(427), _s(247)), "DISPLAY NAME", font=lf, fill=T['label'], anchor='lm')
    _badge(img, T, x1=1199, y0=133, y1=196, cap=20)
    _alert_pill(img, T, 427, 348, 1000, 436, 536, icon_d=78, cap_multi=15)
    _powered_pill(img, 640, 72, h=42, fs=_cs('medium', 13))
    return img

def _render_verified(username, display_name, avatar_bytes):
    T = THEMES['verified']
    img = _verified_base().copy()
    _avatar(img, avatar_bytes, 91, 142, 282, T)
    _tg_badge(img, 448, 190, 44, T)
    _text(img, 484, 190, f"@{username}", 'black', _cs('black', 42), T['metal'], maxw=T['badge_x0'] - 484 - 20, minimum=16)
    dn = _safe_name(display_name, 'bold')
    _text(img, 427, 296, dn, 'bold', _cs('bold', 42), T['metal'], maxw=760, minimum=22)
    return img

# ---------------- stats card ----------------
_MAP_POLYS = [
    [(100, 120), (250, 90), (330, 130), (350, 200), (300, 260), (250, 300), (210, 270), (150, 220), (100, 180)],
    [(260, 320), (340, 330), (380, 400), (350, 500), (300, 580), (270, 480), (250, 400)],
    [(560, 110), (680, 100), (700, 160), (640, 200), (570, 180)],
    [(570, 215), (680, 210), (720, 300), (690, 420), (630, 480), (590, 380), (560, 280)],
    [(700, 100), (900, 80), (1100, 130), (1150, 220), (1040, 290), (900, 250), (800, 230), (720, 200)],
    [(960, 420), (1100, 410), (1140, 480), (1050, 530), (970, 500)],
]

@functools.lru_cache(maxsize=1)
def _stats_base():
    W, H = 1280, 720
    img = Image.new('RGB', (_s(W), _s(H)), (5, 2, 4))
    red = (92, 0, 8)
    for cx, cy, r, st in [(0, 0, 420, 0.9), (1280, 0, 420, 0.9), (0, 720, 440, 0.95), (1280, 720, 440, 0.95), (640, 380, 400, 0.16)]:
        _glow(img, cx, cy, r, red, st)

    mm = Image.new('L', (W, H), 0)
    md = ImageDraw.Draw(mm)
    for poly in _MAP_POLYS:
        md.polygon(poly, fill=255)
    d = ImageDraw.Draw(img)
    step = 9
    for gy in range(16, H - 16, step):
        for gx in range(16, W - 16, step):
            if mm.getpixel((gx, gy)) > 0:
                d.ellipse([_s(gx), _s(gy), _s(gx) + _s(2.4), _s(gy) + _s(2.4)], fill=(86, 14, 20))
    _border(img, (190, 22, 30), 1.6)

    cards = [
        (101, 452, ((10, 42, 25), (4, 15, 9)), (22, 78, 46), 'shield_ok', ((120, 240, 172), (32, 176, 96)), "VERIFIED REPORTS", (96, 156, 122)),
        (466, 817, ((44, 10, 12), (20, 5, 7)), (86, 20, 26), 'shield_skull', ((250, 110, 110), (196, 30, 36)), "SCAMMERS FLAGGED", (172, 84, 92)),
        (828, 1180, ((32, 10, 54), (14, 5, 28)), (66, 24, 100), 'shield_warn', ((214, 146, 250), (140, 60, 212)), "TOTAL SCAM REPORTS", (150, 104, 190)),
    ]
    for x0, x1, fill, bd, icon, icol, label, lcol in cards:
        _rrect(img, x0, 173, x1, 438, 62, fill, border=bd, bw=1.6, alpha=0.92)
        cx = (x0 + x1) / 2
        _icon(img, icon, cx, 245, 78, icol)
        ImageDraw.Draw(img).text((_s(cx), _s(378)), label, font=_font('medium', _s(_cs('medium', 13.5))), fill=lcol, anchor='mm')

    _rrect(img, 101, 448, 1180, 602, 54, ((44, 8, 12), (22, 5, 8)), border=(96, 20, 26), bw=1.6, alpha=0.92)
    ImageDraw.Draw(img).text((_s(158), _s(566)), "LOST TO SCAMS", font=_font('medium', _s(_cs('medium', 13.5))), fill=(158, 58, 66), anchor='lm')
    _icon(img, 'bag', 1096, 526, 80, ((250, 112, 112), (190, 28, 34)))

    _powered_pill(img, 640, 100, h=50, fs=_cs('medium', 15))
    ImageDraw.Draw(img).text((_s(640), _s(639)), "See it. Avoid it. Don't get scammed.", font=_font('medium', _s(_cs('medium', 17.5))), fill=(240, 240, 244), anchor='mm')
    return img

def generate_stats_card(verified_reports, scammers_flagged, total_reports, lost_amount):
    img = _stats_base().copy()
    specs = [(276.5, verified_reports, ((70, 226, 140), (28, 150, 82))),
             (641.5, scammers_flagged, ((226, 56, 60), (150, 20, 26))),
             (1004, total_reports, ((178, 82, 240), (112, 40, 190)))]
    for cx, val, col in specs:
        _text(img, cx, 323, f"{int(val):,}", 'black', _cs('black', 48), col, align='c', maxw=300, minimum=26)
    _text(img, 158, 510, f"${int(lost_amount):,}", 'black', _cs('black', 46), ((226, 56, 60), (150, 20, 26)), maxw=780, minimum=26)
    return _png(img)

def _png(img):
    b = io.BytesIO()
    img.save(b, format='PNG', compress_level=3)
    return b.getvalue()

def generate_profile_card(user_id, username, display_name, reports, victims, status_text, is_scammer, is_resolved=False, avatar_bytes=None, badge=None, lost_amount=0):
    """Scammer (red) > Verified (green) > Reputable (blue) > Resolved (gold) > Non-scammer (grey)."""
    username = str(username).lstrip("@")
    if is_scammer:
        return _png(_render_profile('scammer', username, display_name, avatar_bytes, [reports, victims, f"${int(lost_amount):,}"]))
    if badge == 'verified':
        return _png(_render_verified(username, display_name, avatar_bytes))
    if badge == 'reputable':
        return _png(_render_profile('reputable', username, display_name, avatar_bytes, [reports, 0, "Reputable"]))
    if is_resolved:
        return _png(_render_profile('resolved', username, display_name, avatar_bytes, [reports, 0, "Resolved"]))
    return _png(_render_profile('clean', username, display_name, avatar_bytes, [reports, victims, "Not flagged"]))

def _parse_amount(val):
    m = re.search(r'\d[\d,]*(?:\.\d+)?', str(val or ""))
    if not m:
        return 0
    try:
        return int(float(m.group(0).replace(",", "")))
    except Exception:
        return 0

_stats_cache = {"t": 0, "key": None, "img": None}

def generate_stats_card_cached(*args):
    now = time.time()
    if _stats_cache["key"] == args and now - _stats_cache["t"] < 30:
        return _stats_cache["img"]
    img = generate_stats_card(*args)
    _stats_cache.update({"t": now, "key": args, "img": img})
    return img
