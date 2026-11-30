import os
import re
import json
import asyncio
import subprocess
from aiohttp import web
import edge_tts
from google import genai
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ALLOWED_CHAT_ID = int(os.environ.get("ALLOWED_CHAT_ID", "0").strip())
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
WATERMARK = os.environ.get("WATERMARK", "JK")
NUM_CLIPS = 3
CLIP_DURATION = 22
VOICE_ID = "hi-IN-MadhurNeural"

if not BOT_TOKEN or ALLOWED_CHAT_ID == 0:
    raise RuntimeError("BOT_TOKEN aur numeric ALLOWED_CHAT_ID environment variables set karein!")

ai_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

def clean_youtube_url(url: str) -> str:
    match = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11}).*', url)
    return f"https://www.youtube.com/watch?v={match.group(1)}" if match else url.strip()

def run_cmd(cmd: list):
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return res.returncode, res.stdout, res.stderr

def generate_ai_script(video_title: str, clip_num: int, start_sec: int) -> dict:
    if ai_client:
        prompt = (
            f"You are a viral Indian gaming YouTuber. Write strictly valid JSON with 3 keys ('script', 'title', 'description') "
            f"for a {CLIP_DURATION}-second clip at {start_sec}s from GTA 6 gameplay '{video_title}'. "
            f"'script': 35-45 word high-energy Roman Hinglish voiceover (no emojis) with a 3-second hook. "
            f"'title': under 60 chars with #shorts #gta6. 'description': 2 lines with 5 viral GTA 6 hashtags."
        )
        try:
            response = ai_client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
            raw = response.text
            return json.loads(raw[raw.find("{"):raw.rfind("}")+1])
        except Exception:
            pass

    return {
        "script": "Bhai GTA 6 ke is scene ko gaur se dekho! Rockstar ne jo details aur physics is game me dale hain, wo bilkul real life lag rahe hain. Aapko ye graphics kaise lage comment me zaroor batana!",
        "title": f"GTA 6 Insane Realism & Details! Part {clip_num} #shorts #gta6",
        "description": "GTA 6 next-level gameplay and hidden details.\n#gta6 #gtavi #rockstargames #gamingindia #shorts"
    }

async def build_single_clip(clean_url: str, video_title: str, idx: int, start_sec: int):
    raw_clip = f"/tmp/raw_{idx}.mp4"
    voice_mp3 = f"/tmp/voice_{idx}.mp3"
    srt_file = f"/tmp/sub_{idx}.srt"
    final_mp4 = f"/tmp/GTA6_Short_{idx}_{start_sec}s.mp4"

    for f in [raw_clip, voice_mp3, srt_file, final_mp4]:
        if os.path.exists(f):
            os.remove(f)

    # 720p + ultrafast preset taaki cloud 512MB RAM me kabhi crash na ho
    dl_cmd = [
        "yt-dlp", "--no-playlist",
        "-f", "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
        "--merge-output-format", "mp4",
        "--download-sections", f"*{start_sec}-{start_sec + CLIP_DURATION}",
        "--force-keyframes-at-cuts",
        "-o", raw_clip, clean_url
    ]
    code, _, err = await asyncio.to_thread(run_cmd, dl_cmd)
    if code != 0 or not os.path.exists(raw_clip):
        return None, None, f"Download failed: {err[:150]}"

    ai_data = await asyncio.to_thread(generate_ai_script, video_title, idx, start_sec)
    script_text = ai_data.get("script")

    communicate = edge_tts.Communicate(script_text, VOICE_ID, rate="+12%")
    submaker = edge_tts.SubMaker()
    with open(voice_mp3, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                submaker.feed(chunk)

    srt_content = submaker.get_srt().strip()
    if not srt_content:
        srt_content = f"1\n00:00:00,000 --> 00:00:{CLIP_DURATION:02d},000\n{script_text}\n"
    with open(srt_file, "w", encoding="utf-8") as f:
        f.write(srt_content)

    safe_wm = re.sub(r"[^A-Za-z0-9 _-]", "", WATERMARK) or "JK"
    filter_complex = (
        f"[0:v]crop=ih*9/16:ih:(iw-ih*9/16)/2:0,scale=720:1280,"
        f"subtitles={srt_file}:force_style='FontName=DejaVu Sans,FontSize=16,Bold=1,PrimaryColour=&H0000FFFF,OutlineColour=&H00000000,BorderStyle=3,Alignment=2,MarginV=110',"
        f"drawtext=text='{safe_wm}':fontcolor=cyan@0.85:fontsize=34:x=w-tw-35:y=50[vout];"
        f"[0:a]volume=0.12[bg];[1:a]volume=1.6[vo];[bg][vo]amix=inputs=2:duration=first[aout]"
    )

    ff_cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-threads", "1",
        "-i", raw_clip, "-i", voice_mp3,
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
        "-c:a", "aac", "-shortest", final_mp4
    ]
    code, _, err = await asyncio.to_thread(run_cmd, ff_cmd)

    if code != 0 or not os.path.exists(final_mp4):
        ff_no_audio = [
            "ffmpeg", "-y", "-loglevel", "error", "-threads", "1",
            "-i", raw_clip, "-i", voice_mp3,
            "-filter_complex", (
                f"[0:v]crop=ih*9/16:ih:(iw-ih*9/16)/2:0,scale=720:1280,"
                f"subtitles={srt_file}:force_style='FontName=DejaVu Sans,FontSize=16,Bold=1,PrimaryColour=&H0000FFFF,OutlineColour=&H00000000,BorderStyle=3,Alignment=2,MarginV=110',"
                f"drawtext=text='{safe_wm}':fontcolor=cyan@0.85:fontsize=34:x=w-tw-35:y=50[vout]"
            ),
            "-map", "[vout]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
            "-c:a", "aac", "-shortest", final_mp4
        ]
        code, _, err = await asyncio.to_thread(run_cmd, ff_no_audio)

    for f in [raw_clip, voice_mp3, srt_file]:
        if os.path.exists(f):
            os.remove(f)

    if os.path.exists(final_mp4):
        return final_mp4, ai_data, None
    return None, None, f"FFmpeg failed: {err[:150]}"

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != ALLOWED_CHAT_ID:
        return
    await update.message.reply_text("🎮 GTA 6 Auto-Shorts Bot Live hai! Koi bhi YouTube gameplay link bhejo.")

async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != ALLOWED_CHAT_ID:
        return

    text = update.message.text or ""
    if "youtube.com" not in text and "youtu.be" not in text:
        await update.message.reply_text("❌ Sahi YouTube video link bhejein.")
        return

    clean_url = clean_youtube_url(text)
    status_msg = await update.message.reply_text("🔍 Best scenes scan ho rahe hain...")

    meta_cmd = ["yt-dlp", "--dump-single-json", "--no-playlist", "--ignore-no-formats-error", clean_url]
    code, out, err = await asyncio.to_thread(run_cmd, meta_cmd)
    if code != 0 or not out.strip():
        await status_msg.edit_text(f"❌ YouTube Error:\n{err[:250]}")
        return

    video_data = json.loads(out)
    video_title = video_data.get("title", "GTA 6 Gameplay")
    heatmap = video_data.get("heatmap") or []

    timestamps = []
    if heatmap:
        sorted_peaks = sorted(heatmap, key=lambda x: x.get("value", 0), reverse=True)
        for peak in sorted_peaks:
            start_sec = max(0, int(peak.get("start_time", 0)) - 3)
            if all(abs(start_sec - t) > 25 for t in timestamps):
                timestamps.append(start_sec)
            if len(timestamps) == NUM_CLIPS:
                break

    if not timestamps:
        total_dur = int(video_data.get("duration") or 300)
        step = max(30, total_dur // (NUM_CLIPS + 1))
        timestamps = [step * (i + 1) for i in range(NUM_CLIPS)]

    await status_msg.edit_text(f"✅ {video_title}\n🎯 Moments: {timestamps}s\n⏳ Clips ban rahe hain...")

    for idx, ts in enumerate(timestamps, 1):
        video_path, ai_data, err = await build_single_clip(clean_url, video_title, idx, ts)
        if video_path:
            caption = f"🎬 Clip {idx}/{len(timestamps)}\n\n📌 Title:\n{ai_data.get('title')}\n\n📝 Description:\n{ai_data.get('description')}"
            with open(video_path, "rb") as vf:
                await update.message.reply_video(video=vf, caption=caption, supports_streaming=True)
            os.remove(video_path)
        else:
            await update.message.reply_text(f"⚠️ Clip {idx} failed: {err}")

    await update.message.reply_text("🎉 Saare ready-to-upload Shorts bhej diye gaye hain!")

async def health_check(request):
    return web.Response(text="Bot is running!")

async def main():
    # Health server for Koyeb/Render port check
    web_app = web.Application()
    web_app.router.add_get("/", health_check)
    runner = web.AppRunner(web_app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
