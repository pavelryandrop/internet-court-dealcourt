#!/usr/bin/env python3
"""Build the DealCourt demo video (<=45s, 1280x720) from real run results.

Frames are rendered with PIL from demo-result.json and the real demo
log lines, then assembled with ffmpeg xfade transitions. The video
shows the three required logos (Internet Court, GenLayer, LI.FI),
the deal flow, both adjudication cases with real transaction hashes,
and the public repository.
"""
import json
import os
import subprocess
import textwrap

import cairosvg
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VID = os.path.join(ROOT, "video")
FRAMES = os.path.join(VID, "frames")
os.makedirs(FRAMES, exist_ok=True)

W, H = 1280, 720
BG = (10, 12, 24)
PANEL = (18, 22, 42)
INK = (240, 244, 255)
MUTED = (150, 160, 190)
GREEN = (46, 204, 140)
RED = (240, 92, 92)
ACCENT = (124, 108, 255)
AMBER = (245, 190, 80)

FONT = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
FONTB = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONOB = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def font(path, size):
    return ImageFont.truetype(path, size)


def svg_png(name, out_h=90):
    src = os.path.join(VID, name)
    out = os.path.join(FRAMES, name.replace(".svg", ".png"))
    cairosvg.svg2png(url=src, write_to=out, output_height=out_h)
    return Image.open(out).convert("RGBA")


def base():
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, H - 8, W, H], fill=ACCENT)
    return img, d


def center_text(d, y, text, f, fill=INK):
    box = d.textbbox((0, 0), text, font=f)
    d.text(((W - (box[2] - box[0])) / 2, y), text, font=f, fill=fill)
    return y + (box[3] - box[1])


def logo_row(img, y, h=84):
    specs = [
        ("ic-logo.svg", (255, 255, 255)),
        ("genlayer-logo.svg", (255, 255, 255)),
        ("lifi-logo.svg", (17, 17, 23)),
    ]
    logos = []
    for name, card in specs:
        logo = svg_png(name, 120)
        max_w = 360
        if logo.width > max_w:
            logo = logo.resize((max_w, int(logo.height * max_w / logo.width)), Image.LANCZOS)
        logos.append((logo, card))
    gap = 28
    card_h = max(l.height for l, _ in logos) + 28
    total = sum(l.width + 28 for l, _ in logos) + gap * 2
    x = (W - total) // 2
    d = ImageDraw.Draw(img)
    for logo, card in logos:
        d.rounded_rectangle([x, y, x + logo.width + 28, y + card_h], 18, fill=card)
        img.paste(logo, (x + 14, y + (card_h - logo.height) // 2), logo)
        x += logo.width + 28 + gap
    return y + card_h + 16


def save(img, name):
    path = os.path.join(FRAMES, name)
    img.save(path)
    return path


def short_hash(h):
    return h[:10] + "..." + h[-6:] if h and len(h) > 20 else h


def main():
    result = json.load(open(os.path.join(ROOT, "demo-result.json")))
    contract = result["contract"]
    cases = {c["id"]: c for c in result["cases"]}
    honest = cases["deal-honest-1"]
    short = cases["deal-short-1"]

    scenes = []  # (path, seconds)

    # Scene 1: title with three logos
    img, d = base()
    y = logo_row(img, 120)
    y = center_text(d, y + 30, "DealCourt", font(FONTB, 96))
    y = center_text(d, y + 18, "Internet Court agent deals, judged by GenLayer", font(FONT, 36), MUTED)
    center_text(d, y + 10, "Execution evidence by LI.FI. Settlement on-chain.", font(FONT, 30), MUTED)
    scenes.append((save(img, "s1_title.png"), 5))

    # Scene 2: flow diagram
    img, d = base()
    center_text(d, 60, "One deal. One judge agreed upfront.", font(FONTB, 44))
    boxes = [
        ("BUYER AGENT", "escrows 5 GEN\n+ deal terms", ACCENT),
        ("LI.FI ROUTE", "100 USDC\nETH to ARB", AMBER),
        ("SELLER AGENT", "submits\nevidence", ACCENT),
        ("GENLAYER", "validators judge\nevidence vs terms", GREEN),
        ("SETTLEMENT", "RELEASE or\nREFUND", GREEN),
    ]
    bw, bh, gap = 216, 150, 24
    total = bw * len(boxes) + gap * (len(boxes) - 1)
    x = (W - total) // 2
    y = 280
    for i, (title, body, color) in enumerate(boxes):
        d.rounded_rectangle([x, y, x + bw, y + bh], 16, fill=PANEL, outline=color, width=3)
        center_text(d, y + 18, title, font(FONTB, 24), color)
        for j, line in enumerate(body.split("\n")):
            center_text(d, y + 62 + j * 30, line, font(FONT, 22), MUTED)
        if i < len(boxes) - 1:
            ax = x + bw + 2
            d.line([ax, y + bh // 2, ax + gap - 4, y + bh // 2], fill=INK, width=4)
            d.polygon([(ax + gap - 4, y + bh // 2 - 8), (ax + gap - 4, y + bh // 2 + 8), (ax + gap + 4, y + bh // 2)], fill=INK)
        x += bw + gap
    center_text(d, 520, "The judge is written into the deal before funds move.", font(FONT, 30), MUTED)
    center_text(d, 565, "No human arbitrator. No off-chain decision.", font(FONT, 30), MUTED)
    scenes.append((save(img, "s2_flow.png"), 6))

    def terminal_scene(name, title, lines, verdict, color):
        img, d = base()
        center_text(d, 44, title, font(FONTB, 40))
        d.rounded_rectangle([70, 130, W - 70, 560], 18, fill=(8, 10, 18), outline=(50, 58, 90), width=2)
        y = 158
        for line in lines:
            d.text((100, y), line, font=font(MONO, 25), fill=INK)
            y += 38
        center_text(d, 592, verdict, font(FONTB, 52), color)
        return save(img, name)

    # Scene 3: honest case
    scenes.append((terminal_scene(
        "s3_honest.png",
        "Case 1: honest delivery",
        [
            "$ node scripts/demo.mjs --case=honest",
            f"[lifi] route {honest['routeId'][:18]}... toAmountMin={honest['toAmountMin']}",
            f"[escrow] 5 GEN locked   tx {short_hash(honest['createTx'])}",
            f"[evidence] delivered={honest['delivered']}   tx {short_hash(honest['evidenceTx'])}",
            "[judge] validators compare evidence vs terms...",
            f"[judge] verdict stored, tx {short_hash(honest['adjudicateTx'])}",
            f"[settle] tx {short_hash(honest['settleTx'])} finalized",
        ],
        "VERDICT: RELEASE  ->  seller paid",
        GREEN,
    ), 10))

    # Scene 4: short case
    scenes.append((terminal_scene(
        "s4_short.png",
        "Case 2: short delivery",
        [
            "$ node scripts/demo.mjs --case=short",
            f"[lifi] route {short['routeId'][:18]}... toAmountMin={short['toAmountMin']}",
            f"[escrow] 5 GEN locked   tx {short_hash(short['createTx'])}",
            f"[evidence] delivered={short['delivered']}  (95% of minimum)",
            "[judge] amount gate fails, validators agree...",
            f"[judge] verdict stored, tx {short_hash(short['adjudicateTx'])}",
            f"[settle] tx {short_hash(short['settleTx'])} finalized",
        ],
        "VERDICT: REFUND  ->  buyer repaid",
        RED,
    ), 10))

    # Scene 5: proof
    img, d = base()
    center_text(d, 56, "Real run. Real consensus. Public proof.", font(FONTB, 42))
    y = 170
    rows = [
        ("DealCourt contract", contract),
        ("Deploy tx", short_hash(result["deployTx"])),
        ("Case 1 adjudication", short_hash(honest["adjudicateTx"])),
        ("Case 1 settlement", short_hash(honest["settleTx"])),
        ("Case 2 adjudication", short_hash(short["adjudicateTx"])),
        ("Case 2 settlement", short_hash(short["settleTx"])),
        ("Network", "GenLayer Studio (61999)"),
        ("Explorer", "explorer-studio.genlayer.com"),
    ]
    for k, v in rows:
        d.text((150, y), k, font=font(FONTB, 28), fill=MUTED)
        d.text((520, y), v, font=font(MONO, 26), fill=INK)
        y += 52
    center_text(d, y + 24, "Reasoning is stored on-chain with every verdict.", font(FONT, 28), MUTED)
    scenes.append((save(img, "s5_proof.png"), 7))

    # Scene 6: end card
    img, d = base()
    y = logo_row(img, 110)
    y = center_text(d, y + 26, "GenLayer judges. LI.FI executes.", font(FONTB, 48))
    y = center_text(d, y + 8, "Internet Court settles.", font(FONTB, 48), ACCENT)
    center_text(d, y + 36, "github.com/pavelryandrop/internet-court-dealcourt", font(MONO, 30), MUTED)
    center_text(d, y + 84, "Reproduce it: npm install && node scripts/demo.mjs", font(MONO, 26), MUTED)
    scenes.append((save(img, "s6_end.png"), 6))

    total = sum(s for _, s in scenes)
    print(f"scenes: {len(scenes)}, total {total}s")
    assert total <= 45, f"video too long: {total}s"

    # Assemble with xfade transitions.
    inputs = []
    for path, _ in scenes:
        inputs += ["-loop", "1", "-t", "12", "-i", path]
    filters = []
    for i, (_, dur) in enumerate(scenes):
        filters.append(f"[{i}:v]trim=0:{dur},setpts=PTS-STARTPTS,fps=30,format=yuv420p[v{i}]")
    fade = 0.6
    prev = "v0"
    offset = scenes[0][1] - fade
    for i in range(1, len(scenes)):
        out = f"x{i}"
        filters.append(f"[{prev}][v{i}]xfade=transition=fade:duration={fade}:offset={offset:.2f}[{out}]")
        prev = out
        offset += scenes[i][1] - fade
    out_path = os.path.join(VID, "dealcourt-demo.mp4")
    cmd = ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters),
           "-map", f"[{prev}]", "-c:v", "libx264", "-preset", "medium",
           "-crf", "20", "-movflags", "+faststart", out_path]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration,size",
         "-of", "json", out_path], capture_output=True, text=True)
    print(probe.stdout)
    print(f"video: {out_path}")


if __name__ == "__main__":
    main()
