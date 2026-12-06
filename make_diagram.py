"""Generate the PaidLah schematic workflow diagram (docs/workflow.png).

Drawn with PIL in the app's light pixel-art palette: two lanes (Member,
Committee), the OCR + auto-match engine, and the four status outcomes.
Rendered at 3x supersampling, downscaled with LANCZOS for crisp edges.
"""
import math
from PIL import Image, ImageDraw, ImageFont

# palette (matches static/style.css light theme)
BG      = (254, 245, 216)
PAPER   = (255, 254, 241)
BORDER  = (95, 87, 79)
SHADOW  = (196, 181, 150)
INK     = (29, 43, 83)
MUTED   = (79, 91, 107)
BLUE_D  = (29, 95, 143)
GREEN   = (216, 245, 207); GREEN_D = (11, 94, 30)
AMBER   = (255, 236, 179); AMBER_D = (107, 70, 0)
PINK    = (255, 217, 232); PINK_D  = (147, 36, 76)
SKY     = (214, 238, 251); SKY_D   = (20, 97, 138)

SS = 3
W, H = 1180, 980
img = Image.new("RGB", (W * SS, H * SS), BG)
d = ImageDraw.Draw(img)

F_TITLE = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 30 * SS)
F_BOX   = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 18 * SS)
F_SMALL = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 16 * SS)
F_TINY  = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 14 * SS)


def px(v):
    return v * SS


def box(x, y, w, h, fill, outline=BORDER):
    d.rectangle([px(x + 4), px(y + 4), px(x + w), px(y + h)], fill=SHADOW)
    d.rectangle([px(x), px(y), px(x + w - 4), px(y + h - 4)], fill=fill)
    d.rectangle([px(x), px(y), px(x + w - 4), px(y + h - 4)], outline=outline, width=2 * SS)


def text_c(cx, cy, s, font, fill):
    bbox = d.textbbox((0, 0), s, font=font)
    d.text((px(cx) - (bbox[2] - bbox[0]) // 2, px(cy) - (bbox[3] - bbox[1]) // 2 - bbox[1]),
           s, font=font, fill=fill)


def arrow(x1, y1, x2, y2, color=BORDER, width=2):
    d.line([px(x1), px(y1), px(x2), px(y2)], fill=color, width=width * SS)
    ang = math.atan2(y2 - y1, x2 - x1)
    L = 11 * SS
    for da in (0.45, -0.45):
        d.line([px(x2), px(y2),
                x2 * SS - L * math.cos(ang + da), y2 * SS - L * math.sin(ang + da)],
               fill=color, width=width * SS)


def vline_down(x, y1, y2, color=BORDER):
    """vertical line with arrowhead pointing down"""
    arrow(x, y1, x, y2, color)


# ---------- title ----------
text_c(W / 2, 34, "PaidLah — Schematic Workflow", F_TITLE, INK)

# ---------- lanes ----------
LANE_TOP, LANE_BOT = 62, 916
MEMBER_X, MEMBER_W = 30, 500     # x, width
COMMIT_X, COMMIT_W = 556, 594
MX = MEMBER_X + MEMBER_W // 2    # member lane centre x = 280
CX = COMMIT_X + COMMIT_W // 2    # committee lane centre x = 853
BW = 430                          # committee box width

for (x0, w), name, tint in (
    ((MEMBER_X, MEMBER_W), "MEMBER  (no login)", SKY),
    ((COMMIT_X, COMMIT_W), "COMMITTEE  (passcode)", AMBER),
):
    d.rectangle([px(x0), px(LANE_TOP), px(x0 + w), px(LANE_BOT)], fill=tint,
                outline=BORDER, width=2 * SS)
    text_c(x0 + w / 2, LANE_TOP + 24, name, F_BOX, INK)


def step_box(x_center, y, label, sub=None, fill=PAPER, w=BW):
    box(x_center - w // 2, y, w, 66 if sub else 50, fill)
    text_c(x_center, y + (25 if not sub else 22), label, F_BOX, INK)
    if sub:
        text_c(x_center, y + 46, sub, F_TINY, MUTED)
    return y + (66 if sub else 50)


# ---------- member lane ----------
y = step_box(MX, 110, "1. Open sign-up link  /s/<code>", "from QR code or WhatsApp share", w=400)
vline_down(MX, y + 2, y + 34)
y = step_box(MX, y + 36, "2. Enter name, matric, phone", "+ upload DuitNow receipt screenshot", w=400)

# ---------- committee lane ----------
cy = step_box(CX, 110, "4. Unlock with 4-digit passcode  /e/<code>")
vline_down(CX, cy + 2, cy + 34)
cy = step_box(CX, cy + 36, "5. Dashboard — statuses, stats,", "receipt preview, one-tap approve / reject")
vline_down(CX, cy + 2, cy + 34)
cy = step_box(CX, cy + 36, "6. Refund partial / overpaid", "refund amount + time recorded")
vline_down(CX, cy + 2, cy + 34)
cy = step_box(CX, cy + 36, "7. Financial report  /e/<code>/report", "net collected, ledger, print to PDF")
vline_down(CX, cy + 2, cy + 34)
cy = step_box(CX, cy + 36, "8. Export attendee CSV", None)

# ---------- engine (member lane only) ----------
EY = y + 42
EX, EW = MEMBER_X + 24, MEMBER_W - 48     # 54..482
box(EX, EY, EW, 128, PAPER, outline=BLUE_D)
text_c(EX + EW / 2, EY + 26, "3. OCR + AUTO-MATCH ENGINE", F_BOX, BLUE_D)
for i, line in enumerate((
    "RapidOCR reads amount, date,",
    "reference, recipient, account",
    "dHash + SHA-256 catch edited or",
    "re-used screenshots; duplicates,",
    "wrong payee, stale date checked",
)):
    text_c(EX + EW / 2, EY + 52 + i * 15, line, F_TINY, MUTED)

vline_down(MX, y + 2, EY - 2)  # member flow into engine

# engine feeds the committee dashboard (cross-lane)
arrow(EX + EW - 2, EY + 64, CX - BW // 2 - 8, 110 + 33, MUTED)
text_c((EX + EW + CX - BW // 2) / 2 + 10, EY + 40, "statuses appear on dashboard", F_TINY, MUTED)

# ---------- status outcomes ----------
SY = EY + 128 + 30
SW = 118
statuses = [
    (EX,            "PAID",     GREEN, GREEN_D, "amount ok"),
    (EX + 91,       "PARTIAL",  AMBER, AMBER_D, "re-upload"),
    (EX + 182,      "MISMATCH", PINK,  PINK_D,  "flagged"),
    (EX + 273,      "OVERPAID", SKY,   SKY_D,   "refund"),
]
for x, name, tint, dark, sub in statuses:
    box(x, SY, SW, 62, tint)
    text_c(x + SW / 2, SY + 22, name, F_BOX, dark)
    text_c(x + SW / 2, SY + 44, sub, F_TINY, MUTED)

# fan-out arrows from engine bottom to each status
for x, *_ in statuses:
    arrow(MX if x == EX else None or x + SW / 2 if x != EX else MX,
          EY + 128, x + SW / 2, SY - 2, MUTED, width=1)

# re-upload loop note
text_c(EX + EW / 2, SY + 62 + 18, "member re-uploads → re-checked", F_TINY, MUTED)

# statuses feed report too
arrow(EX + 182 + SW / 2, SY + 62, CX - BW // 2 - 8, 470, MUTED)

# ---------- footer ----------
text_c(W / 2, H - 30, "sign-up → OCR receipt → auto-match → verify → report", F_SMALL, MUTED)

img = img.resize((W, H), Image.LANCZOS)
img.save("docs/workflow.png")
print("saved", img.size)
