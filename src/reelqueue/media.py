"""Pre-flight checks on a reel folder, and the text sent to YouTube."""
import json
import re
import subprocess


def problems(reel, probe=True, platforms=("instagram", "youtube"), max_hashtags=5) -> list[str]:
    out = [f"missing {f.name}" for f in (reel.video, reel.cover) if not f.exists()]
    if not reel.meta.get("caption", "").strip():
        out.append("caption is empty in post.json")
    if "instagram" in platforms and len(reel.caption) > 2200:
        out.append("caption is over Instagram's 2200 characters")
    if "instagram" in platforms and len(reel.meta.get("hashtags", [])) > max_hashtags:
        out.append(f"{len(reel.meta['hashtags'])} hashtags, the Instagram limit is {max_hashtags} (max_hashtags in reelqueue.toml)")
    if out or not probe:
        return out
    try:
        info = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:format=duration",
             "-of", "json", str(reel.video)], capture_output=True, text=True, check=True).stdout)
    except FileNotFoundError:
        return ["ffprobe not found; install ffmpeg, or set check_media = false"]
    except subprocess.CalledProcessError as e:
        return [f"final.mp4 is unreadable: {e.stderr.strip()}"]
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if not video:
        return ["final.mp4 has no video stream"]
    if video["codec_name"] not in ("h264", "hevc"):
        out.append(f"video codec is {video['codec_name']}, needs h264 or hevc")
    if abs(video["width"] / video["height"] - 9 / 16) > 0.01:
        out.append(f"video is {video['width']}x{video['height']}, needs 9:16")
    seconds = float(info["format"]["duration"])
    if not 3 <= seconds <= 180:
        out.append(f"video is {seconds:.1f}s, needs 3 to 180 to count as both a Reel and a Short")
    for s in info["streams"]:
        if s["codec_type"] == "audio" and s["codec_name"] != "aac":
            out.append(f"audio codec is {s['codec_name']}, needs aac")
    return out


def duration(video) -> float | None:
    """Seconds, or None if it cannot be read here."""
    try:
        return round(float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                           str(video)], capture_output=True, text=True, check=True).stdout), 1)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None


def thumbnail(cover, out) -> bool:
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(cover), "-vf", "scale=360:-2", "-q:v", "4", str(out)],
                       check=True, capture_output=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def youtube_text(reel, cfg) -> tuple[str, str, list[str]]:
    """(title, description, tags), within YouTube's limits."""
    opts, m = cfg.youtube, reel.meta
    text = m.get("youtube_caption")
    if not text:
        text = m.get("caption", "")
        for old, new in opts.get("replace", {}).items():
            text = re.sub(re.escape(old), lambda _: new, text, flags=re.I)
    clean = lambda s: s.replace("<", "").replace(">", "").strip()
    suffix = opts.get("title_suffix", " #shorts")
    title = clean(m.get("youtube_title") or (text.strip().splitlines() or [reel.name])[0])
    title = title[:100 - len(suffix)].rstrip() + suffix
    hashtags = m.get("hashtags", [])
    desc = "\n\n".join(clean(p) for p in (text, opts.get("footer", ""), " ".join(hashtags)) if p.strip())
    tags, used = [], 0
    for t in [h.lstrip("#") for h in hashtags] + opts.get("tags", []):
        used += len(t) + 3
        if t not in tags and used < 500:
            tags.append(t)
    return title, desc.encode()[:5000].decode(errors="ignore"), tags
