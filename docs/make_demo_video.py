"""Assemble the demo walkthrough video from live UI captures + Sarvam TTS narration.

Source frames are real screenshots of the running app captured with the
in-app browser (docs/demo/frames/). Hinglish narration is spoken offline by
the macOS Lekha (hi_IN) voice and cached in outputs/demo-audio/ on first run
(Sarvam Bulbul TTS is the fallback where `say` is unavailable).
Output: docs/demo/fineprint-doctor-demo.mp4 and docs/demo/demo.gif.
Run from repo root: .venv/bin/python docs/make_demo_video.py
(needs imageio-ffmpeg in the venv for the ffmpeg binary)
"""
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

FRAMES = ROOT / "docs" / "demo" / "frames"
OUT_DIR = ROOT / "outputs" / "demo"
AUDIO_DIR = OUT_DIR / "audio"
RENDER_DIR = OUT_DIR / "rendered"
W, H = 720, 1280

BOLD_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"]
REG_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"]


def font(candidates, size):
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def wrap(draw, text, fnt, max_width):
    lines, current = [], ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=fnt) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def draw_block(draw, x, y, text, fnt, fill, max_width, line_gap=8):
    yy = y
    for line in wrap(draw, text, fnt, max_width):
        draw.text((x, yy), line, font=fnt, fill=fill)
        yy += fnt.size + line_gap
    return yy


SEGMENTS = [
    {
        "frame": "01-intro.png",
        "title": "1 · Upload documents",
        "caption": "Sample loan set loaded. Or upload your own sanction letter, agreement and statement.",
        "narration": "Yeh hai FinePrint Doctor. Apne loan ya rent documents upload karo, aur sign karne se pehle unhe ek dusre se cross-check karo.",
    },
    {
        "frame": "02-findings.png",
        "title": "2 · Findings with rupee impact",
        "caption": "Interest 11.5% vs 14% → Rs. 38,269.80 extra. Deterministic code calculates; the LLM only narrates.",
        "narration": "Har document se Sarvam Document AI fields nikalta hai, page citations ke saath. Phir deterministic code har mismatch ka rupee impact calculate karta hai. Yeh interest mismatch lagbhag adtis hazaar do sau unhattar rupaye ka hai. Language model sirf verified findings explain karta hai.",
    },
    {
        "frame": "03-voice.png",
        "title": "3 · Ask by voice, in Hinglish",
        "caption": "A real WebM voice clip: transcribed, answered only from cited data, spoken back.",
        "narration": "Ab voice clip bhejo. Saaras tumhara Hinglish sawal sunta hai, aur jawab sirf extracted, cited data se banta hai. Phir wahi jawab bolkar sunaya jata hai.",
    },
    {
        "frame": None,
        "title": "Measured, not claimed.",
        "caption": "Eval schema-v1: 376/376 fields, P/R/F1 1.00 (24 cases). Schema-v2 cached rerun: 16/16 perfect, remainder pending credits. Voice: STT 0.7s · LLM 0.5s · TTS 2.6s. Ask the lender, in writing, before you sign.",
        "narration": "Har number ek citation tak trace hota hai, aur latency aur cost live measure hote hain. FinePrint Doctor. Sign karne se pehle lender se likhit mein confirm karo.",
    },
]


def render_segment(spec, index):
    title_font = font(BOLD_CANDIDATES, 36)
    caption_font = font(REG_CANDIDATES, 26)
    if spec["frame"]:
        canvas = Image.new("RGB", (W, H), (244, 246, 250))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, W, 140], fill=(30, 58, 138))
        draw_block(draw, 24, 22, spec["title"], title_font, (255, 255, 255), W - 48)
        shot = Image.open(FRAMES / spec["frame"]).convert("RGB")
        shot = shot.resize((680, int(680 * shot.height / shot.width)))
        shot = shot.crop((0, 0, 680, 940))
        canvas.paste(shot, (20, 160))
        draw.rectangle([20, 160, 700, 1100], outline=(185, 196, 218), width=2)
        draw.rectangle([0, 1120, W, H], fill=(255, 255, 255))
        draw_block(draw, 24, 1138, spec["caption"], caption_font, (28, 35, 51), W - 48)
    else:
        canvas = Image.new("RGB", (W, H), (23, 37, 84))
        draw = ImageDraw.Draw(canvas)
        small = font(REG_CANDIDATES, 30)
        draw_block(draw, 40, 170, spec["title"], font(BOLD_CANDIDATES, 48), (255, 255, 255), W - 80)
        draw_block(draw, 40, 330, spec["caption"], small, (219, 234, 254), W - 80, line_gap=14)
        draw_block(draw, 40, 1050, "FinePrint Doctor", font(BOLD_CANDIDATES, 34), (255, 255, 255), W - 80)
    out = RENDER_DIR / f"segment-{index}.png"
    canvas.save(out)
    return out


def ensure_narration(index, text, ffmpeg):
    """Narration cache: macOS Lekha (hi_IN) speaks roman Hinglish offline;
    falls back to Sarvam Bulbul TTS if `say` is unavailable."""
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    wav_path = AUDIO_DIR / f"segment-{index}-hinglish.wav"
    if not wav_path.exists():
        aiff_path = AUDIO_DIR / f"segment-{index}-hinglish.aiff"
        try:
            subprocess.run(["say", "-v", "Lekha", "-o", str(aiff_path), text], check=True, capture_output=True, text=True)
            run_ffmpeg([ffmpeg, "-y", "-i", str(aiff_path), "-ar", "22050", "-ac", "1", str(wav_path)])
        except Exception:
            from app.sarvam_client import speak

            wav_path.write_bytes(speak(
                text, language_code="en-IN", speaker="simran_en_customer", model="bulbul:v4-flash"
            ))
        print(f"generated narration segment {index}")
    with wave.open(str(wav_path)) as wf:
        return wav_path, wf.getnframes() / wf.getframerate()


def run_ffmpeg(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{result.stderr[-2000:]}")


def main():
    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    RENDER_DIR.mkdir(parents=True, exist_ok=True)
    segment_mp4s, durations, rendered = [], [], []
    voice_wav = ROOT / "samples" / "demo" / "voice_answer.wav"
    for i, spec in enumerate(SEGMENTS):
        frame_png = render_segment(spec, i)
        rendered.append(frame_png)
        if i == 2 and voice_wav.exists():
            # Play the product's own Bulbul answer audio over the voice frame.
            wav_path = voice_wav
            with wave.open(str(wav_path)) as wf:
                duration = wf.getnframes() / wf.getframerate()
        else:
            wav_path, duration = ensure_narration(i, spec["narration"], ffmpeg)
        durations.append(duration)
        seg_mp4 = OUT_DIR / f"segment-{i}.mp4"
        run_ffmpeg([
            ffmpeg, "-y", "-loop", "1", "-i", str(frame_png), "-i", str(wav_path),
            "-c:v", "libx264", "-tune", "stillimage", "-c:a", "aac", "-b:a", "128k",
            "-pix_fmt", "yuv420p", "-shortest", str(seg_mp4),
        ])
        segment_mp4s.append(seg_mp4)
        print(f"segment {i}: {duration:.1f}s")

    list_file = OUT_DIR / "concat.txt"
    list_file.write_text("".join(f"file '{p.resolve()}'\n" for p in segment_mp4s))
    out_mp4 = ROOT / "docs" / "demo" / "fineprint-doctor-demo.mp4"
    run_ffmpeg([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_mp4)])

    gif_frames = [Image.open(p).convert("RGB").resize((540, 960)) for p in rendered]
    out_gif = ROOT / "docs" / "demo" / "demo.gif"
    gif_frames[0].save(
        out_gif, save_all=True, append_images=gif_frames[1:],
        duration=[int(d * 1000) for d in durations], loop=0, optimize=True,
    )
    print(f"total narration: {sum(durations):.1f}s")
    print(f"video: {out_mp4} ({out_mp4.stat().st_size} bytes)")
    print(f"gif:   {out_gif} ({out_gif.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
