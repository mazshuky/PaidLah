"""Generate the PaidLah schematic workflow diagram (docs/workflow.png).

Minimalist retro theme matching static/style.css: warm paper background,
near-black 1px borders, muted rust accent, generous spacing. Two columns
(Member / Committee) flow into the OCR engine and status outcomes.

Rendered at 3x supersampling, downscaled with LANCZOS for crisp edges.
"""
import math
from PIL import Image, ImageDraw, ImageFont

# palette — matches static/style.css
PAPER = (245, 241, 232)   # #f5f1e8 page background
PAPER2 = (239, 233, 219)  # #efe9db inset surfaces
INK = (26, 26, 26)        # #1a1a1a text + borders
SOFT = (92, 86, 75)       # #5c564b secondary text
ACCENT = (163, 84, 44)    # #a3542c rust
ACCENT_D = (138, 71, 34)  # #8a4722
OK = (44, 107, 70)        # #2c6b46
OK_BG = (226, 240, 230)   # #e2f0e6
WARN = (138, 90, 0)       # #8a5a00
WARN_BG = (240, 232, 210) # #f0e8d2
BAD = (160, 48, 48)       # #a03030
BAD_BG = (243, 226, 226)  # #f3e2e2
BLUE = (44, 84, 107)      # #2c546b
BLUE_BG = (226, 232, 236) # #e2e8ec

SS = 3
W, H = 1240, 980
img = Image.new("RGB", (W * SS, H * SS), PAPER)
d = ImageDraw.Draw(img)

F_TITLE = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 30 * SS)
F_BOX = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 18 * SS)
F_SMALL = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 16 * SS)
F_TINY = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 14 * SS)


def px(v):
    return v * SS


def box(x, y, w, h, fill=PAPER, outline=INK, width=1):
    """thin 1px square-cornered box, minimalist style"""
    d.rectangle([px(x), px(y), px(x + w), px(y + h)], fill=fill,
                outline=outline, width=width * SS)


def text_c(cx, cy, s, font, fill):
    bbox = d.textbbox((0, 0), s, font=font)
    d.text((px(cx) - (bbox[2] - bbox[0]) // 2, px(cy) - (bbox[3] - bbox[1]) // 2 - bbox[1]),
           s, font=font, fill=fill)


def text_l(x, y, s, font, fill):
    d.text((px(x), px(y)), s, font=font, fill=fill)


def arrow(x1, y1, x2, y2, color=INK, width=1):
    d.line([px(x1), px(y1), px(x2), px(y2)], fill=color, width=width * SS)
    ang = math.atan2(y2 - y1, x2 - x1)
    L = 10 * SS
    for da in (0.45, -0.45):
        d.line([px(x2), px(y2),
                x2 * SS - L * math.cos(ang + da), y2 * SS - L * math.sin(ang + da)],
               fill=color, width=width * SS)


def hline(x, y, w, color=(221, 213, 194)):
    d.line([px(x), px(y), px(x + w), px(y)], fill=color, width=SS)


# ---------- title ----------
text_c(W / 2, 36, "PaidLah — Schematic Workflow", F_TITLE, INK)

# ---------- two columns ----------
GAP = 80
COL_W = 470
COL1_X, COL2_X = 60, 60 + COL_W + GAP
LANE_TOP, LANE_H = 84, 800

for cx, title in ((COL1_X, "MEMBER  ·  no login"), (COL2_X, "COMMITTEE  ·  passcode")):
    text_l(cx, LANE_TOP, title, F_BOX, ACCENT_D)
    hline(cx, LANE_TOP + 32, COL_W)


def step(x, y, num, head, sub=None, w=COL_W):
    box(x, y, w, 74 if sub else 56)
    text_l(x + 20, y + 14, f"{num}. {head}", F_BOX, INK)
    if sub:
        text_l(x + 20, y + 44, sub, F_TINY, SOFT)
    return y + (74 if sub else 56)


# ---------- member column ----------
MY = LANE_TOP + 60
MY = step(COL1_X, MY, 1, "Open sign-up link  /s/<code>",
          "from QR code or WhatsApp share")
arrow(COL1_X + 60, MY + 6, COL1_X + 60, MY + 36)
MY = step(COL1_X, MY + 40, 2, "Enter name, matric, phone",
          "+ upload DuitNow receipt screenshot")

# ---------- engine (full width) ----------
EY = MY + 60
EX, EW = COL1_X, COL2_X + COL_W - COL1_X
box(EX, EY, EW, 118, fill=PAPER2, outline=ACCENT_D, width=2)
text_l(EX + 24, EY + 16, "3. OCR + AUTO-MATCH ENGINE", F_BOX, ACCENT_D)
# three checks, one per line, short and scannable
text_l(EX + 24, EY + 52, "RapidOCR reads amount, date, reference, recipient, account",
       F_SMALL, INK)
text_l(EX + 24, EY + 76, "dHash + SHA-256 catch edited or re-used screenshots",
       F_SMALL, INK)
text_l(EX + 24, EY + 100, "duplicates, wrong payee, stale dates, partial amounts",
       F_SMALL, INK)

arrow(COL1_X + 60, MY + 6, COL1_X + 60, EY - 2)  # member flow into engine

# committee column resumes at top of its lane
CY = LANE_TOP + 60
CY = step(COL2_X, CY, 4, "Unlock with 4-digit passcode  /e/<code>")
arrow(COL2_X + 60, CY + 6, COL2_X + 60, CY + 36)
CY = step(COL2_X, CY + 40, 5, "Dashboard — statuses & stats",
          "receipt preview · one-tap approve / reject")

# engine feeds the committee dashboard (cross arrow)
arrow(EX + EW - 8, EY + 59, COL2_X + COL_W - 60, CY - 40, color=SOFT)
text_c(COL2_X + COL_W / 2, CY - 60, "statuses appear on dashboard", F_TINY, SOFT)

# ---------- status outcomes (full width row under engine) ----------
SY = EY + 118 + 56
SW, S_GAP = 190, 38
statuses = [
    ("PAID", "amount matches", OK, OK_BG),
    ("PARTIAL", "re-upload", WARN, WARN_BG),
    ("MISMATCH", "flagged", BAD, BAD_BG),
    ("OVERPAID", "refund", BLUE, BLUE_BG),
]
for i, (name, sub, fg, bg) in enumerate(statuses):
    x = EX + i * (SW + S_GAP)
    arrow(x + SW / 2, EY + 118, x + SW / 2, SY - 4, color=SOFT)
    box(x, SY, SW, 64, fill=bg, outline=fg)
    text_c(x + SW / 2, SY + 22, name, F_BOX, fg)
    text_c(x + SW / 2, SY + 44, sub, F_TINY, SOFT)

text_c(EX + EW / 2, SY + 64 + 22, "member re-uploads → re-checked", F_TINY, SOFT)

# ---------- committee column continues ----------
CY2 = EY + 118 + 56 + 170
CY2 = step(COL2_X, CY2, 6, "Refund partial / overpaid",
           "refund amount + time recorded")
arrow(COL2_X + 60, CY2 + 6, COL2_X + 60, CY2 + 36)
CY2 = step(COL2_X, CY2 + 40, 7, "Financial report  /e/<code>/report",
           "net collected · ledger · print to PDF")
arrow(COL2_X + 60, CY2 + 6, COL2_X + 60, CY2 + 36)
CY2 = step(COL2_X, CY2 + 40, 8, "Export attendee CSV")

# statuses feed the report too
arrow(COL1_X + COL_W - 60, SY + 64, COL2_X + 30, CY2 - 60, color=SOFT)

# ---------- footer ----------
text_c(W / 2, H - 34, "sign-up → OCR receipt → auto-match → verify → report",
       F_SMALL, SOFT)

img = img.resize((W, H), Image.LANCZOS)
img.save("docs/workflow.png")
print("saved", img.size)
