"""Tambah badge '4K' di bawah badge durasi pada thumbnail yang sudah jadi,
dengan geometri & warna persis make_thumbnail (core/finishing.py)."""
import sys
sys.path.insert(0, "/mnt/nvme/asmr-tools")
from PIL import Image, ImageDraw, ImageFont
from core import finishing as fin

path = sys.argv[1]
img = Image.open(path).convert("RGBA")
W, H = img.size
s = W / 1280.0
f_badge = ImageFont.truetype(fin.FONT_BOLD, max(12, int(44 * s)))
d = ImageDraw.Draw(img)

def pill_box(text):
    bb = d.textbbox((0, 0), text, font=f_badge)
    return bb, bb[2] - bb[0] + int(44 * s), bb[3] - bb[1] + int(26 * s)

_, _, bh_dur = pill_box("3 HOURS")
bb, bw, bh = pill_box("4K")
bx = W - int(46 * s) - bw
by = int(40 * s) + bh_dur + int(14 * s)
d.rounded_rectangle([bx, by, bx + bw, by + bh], radius=int(16 * s),
                    fill=fin.BLUE_STRIP + (255,))
d.text((bx + int(22 * s) - bb[0], by + int(13 * s) - bb[1]), "4K",
       font=f_badge, fill=fin.NAVY + (255,))
img.convert("RGB").save(path, quality=92)
print("BADGE_4K_OK", path, f"{W}x{H}")
