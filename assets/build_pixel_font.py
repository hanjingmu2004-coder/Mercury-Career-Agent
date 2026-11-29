"""Generate an original small bitmap-style font with vector pixel outlines."""
from PIL import Image, ImageDraw, ImageFont
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from pathlib import Path

font = ImageFont.load_default()
chars = list(range(32, 127)) + [0x2192, 0x2197, 0x2191, 0x2304, 0x25aa, 0x25c9]
names = ['.notdef'] + [f'uni{c:04X}' for c in chars]
glyphs, metrics = {}, {}
for name, code in zip(names, [None] + chars):
    pen = TTGlyphPen(None)
    img = Image.new('L', (12, 13))
    if code is not None:
        ImageDraw.Draw(img).text((0, 0), chr(code), font=font, fill=255)
    for y in range(13):
        for x in range(12):
            if img.getpixel((x, y)) > 105:
                left, bottom = x * 85, (10 - y) * 85
                pen.moveTo((left, bottom)); pen.lineTo((left, bottom + 85)); pen.lineTo((left + 85, bottom + 85)); pen.lineTo((left + 85, bottom)); pen.closePath()
    glyphs[name] = pen.glyph()
    metrics[name] = (680, 0)
builder = FontBuilder(1000, isTTF=True)
builder.setupGlyphOrder(names)
builder.setupCharacterMap(dict(zip(chars, names[1:])))
builder.setupGlyf(glyphs)
builder.setupHorizontalMetrics(metrics)
builder.setupHorizontalHeader(ascent=900, descent=-220)
builder.setupNameTable({'familyName':'Mercury Pixel','styleName':'Regular','uniqueFontIdentifier':'MercuryPixel-Regular','fullName':'Mercury Pixel Regular','psName':'MercuryPixel-Regular'})
builder.setupOS2(sTypoAscender=900, sTypoDescender=-220, usWinAscent=900, usWinDescent=220)
builder.setupPost(isFixedPitch=1)
builder.save(Path(__file__).with_name('mercury-pixel.ttf'))
