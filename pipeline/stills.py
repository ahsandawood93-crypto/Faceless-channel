"""Stage 3, free version (engines.video: images): one still picture per scene,
turned into a clip with a slow zoom ("Ken Burns" effect). No API, no cost.

For each scene the picture is, in order of preference:
1. your own image: episodes/<slug>/images/scene_05.png (or .jpg/.jpeg/.webp).
   Make them with any image tool you like; image_prompts.md in the episode
   folder has a ready prompt per scene.
2. otherwise a picture built from your assets: a background from
   assets/backgrounds/ (or a soft colour gradient) with the scene's
   characters from assets/characters/ standing on it.

Each clip lasts as long as the scene's narration, so nothing is frozen.
Adding or changing an image later and rerunning `python run.py video <slug>`
rebuilds only the scenes whose picture changed.
"""

from PIL import Image, ImageDraw, ImageFilter

from pipeline.assemble import TAIL_PAD
from pipeline.config import ROOT
from pipeline.util import StageError, ffmpeg, info, require_ffmpeg, step
from pipeline.video import clip_name

W, H, FPS = 1920, 1080, 30
ZOOM = 0.10                              # zoom 10% in (or out) over each clip
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
BACKGROUNDS = ROOT / "assets" / "backgrounds"
GRADIENTS = [((142, 202, 230), (255, 244, 214)), ((255, 214, 165), (255, 250, 235)),
             ((184, 230, 180), (245, 255, 240)), ((244, 190, 220), (255, 245, 250)),
             ((205, 180, 219), (245, 240, 255))]


# ---- choosing and building the picture ------------------------------------------------

def own_image(episode, scene):
    for ext in IMAGE_TYPES:
        path = episode.dir / "images" / f"scene_{scene['n']:02d}{ext}"
        if path.exists():
            return path
    return None


def cover(img, size):
    """Scale and centre-crop img to fill size."""
    scale = max(size[0] / img.width, size[1] / img.height)
    img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    left, top = (img.width - size[0]) // 2, (img.height - size[1]) // 2
    return img.crop((left, top, left + size[0], top + size[1]))


def background(n, size, backgrounds_dir=None):
    folder = backgrounds_dir or BACKGROUNDS
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in IMAGE_TYPES) if folder.exists() else []
    if files:
        return cover(Image.open(files[(n - 1) % len(files)]).convert("RGB"), size)
    top, bottom = GRADIENTS[n % len(GRADIENTS)]
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(size[1]):
        t = y / max(1, size[1] - 1)
        draw.line([(0, y), (size[0], y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    soft = Image.new("RGBA", size, (255, 255, 255, 0))  # soft "bokeh" circles (white base: no dark rims)
    d = ImageDraw.Draw(soft)
    for i in range(6):
        r = size[1] // (6 + i)
        x = (n * 397 + i * 331) % size[0]
        y = (n * 211 + i * 173) % (size[1] // 2)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 70))
    return Image.alpha_composite(img.convert("RGBA"), soft.filter(ImageFilter.GaussianBlur(20))).convert("RGB")


def character_image(path, height):
    """The character scaled to height. Pictures without transparency get a rounded white card."""
    img = Image.open(path).convert("RGBA")
    img = img.resize((max(1, round(img.width * height / img.height)), height), Image.LANCZOS)
    if img.getextrema()[3][0] == 255:  # fully opaque: frame it so it doesn't look pasted on
        border = max(4, height // 40)
        card = Image.new("RGBA", (img.width + 2 * border, img.height + 2 * border), (0, 0, 0, 0))
        mask = Image.new("L", card.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, *card.size], radius=height // 10, fill=255)
        card.paste((255, 255, 255, 255), (0, 0), mask)
        inner = Image.new("L", img.size, 0)
        ImageDraw.Draw(inner).rounded_rectangle([0, 0, *img.size], radius=height // 12, fill=255)
        card.paste(img, (border, border), inner)
        img = card
    return img


def compose(scene, channel, out, size=None, backgrounds_dir=None):
    """Background + the scene's characters standing along the bottom."""
    size = size or (W, H)
    canvas = background(scene["n"], size, backgrounds_dir).convert("RGBA")
    keys = [k for k in scene.get("characters") or [] if k in channel["characters"]]
    paths = [ROOT / channel["characters"][k]["reference_image"] for k in keys]
    missing = [p for p in paths if not p.exists()]
    paths = [p for p in paths if p.exists()]
    if paths:
        height = int(size[1] * (0.68 if len(paths) == 1 else 0.58))
        imgs = [character_image(p, height) for p in paths]
        slot = size[0] / (len(imgs) + 1)
        for i, img in enumerate(imgs):  # spread out, a little left of centre (letter bubble is top-right)
            x = int(slot * (i + 1) - img.width / 2 - size[0] * 0.04)
            y = size[1] - img.height - int(size[1] * 0.04)
            canvas.alpha_composite(img, (max(0, x), max(0, y)))
    canvas.convert("RGB").save(out)
    return missing


# ---- clip ---------------------------------------------------------------------------

def clip_seconds(scene):
    return round(max(scene["clip_seconds"], (scene.get("audio_seconds") or 0) + TAIL_PAD), 2)


def ken_burns(image, out, seconds, zoom_in=True, size=None):
    """Turn one picture into a smooth slow-zoom clip."""
    size = size or (W, H)
    frames = max(1, round(seconds * FPS))
    z = f"1+{ZOOM}*on/{frames}" if zoom_in else f"{1 + ZOOM}-{ZOOM}*on/{frames}"
    big = (size[0] * 2, size[1] * 2)  # zoom on a 2x image to avoid jitter
    vf = (f"scale={big[0]}:{big[1]}:force_original_aspect_ratio=increase,crop={big[0]}:{big[1]},"
          f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={size[0]}x{size[1]}:fps={FPS},"
          "format=yuv420p")
    ffmpeg("-i", image, "-vf", vf, "-frames:v", frames, "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out)


def image_prompts(episode):
    """Write image_prompts.md: one prompt per scene for making your own pictures."""
    lines = [f"# Picture prompts · {episode.data['title']}", "",
             "Optional. The pipeline already builds a picture for every scene. To use your own",
             "instead, make a 16:9 image per scene with any image tool, save it as",
             f"`episodes/{episode.slug}/images/scene_01.png` (02, 03, ...) and rerun:",
             f"`python run.py video {episode.slug}` (then `assemble`).",
             "Check the tool's terms allow commercial use on YouTube.", ""]
    for s in episode.data["scenes"]:
        lines += [f"## scene_{s['n']:02d}.png", "", f"Narration: {s['narration']}", "",
                  f"Prompt: {s['veo_prompt']} Still image, 16:9, no text or letters.", ""]
    path = episode.path("image_prompts.md")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def run_stage(episode, channel, backgrounds_dir=None):
    step(f"Stage 3 · Pictures (free) · {episode.slug}")
    if not episode.reached("voiced"):
        raise StageError(f"Make the voiceover first: python run.py voice {episode.slug}")
    require_ffmpeg()
    prompts = image_prompts(episode)
    episode.data["review_notes"] = [n for n in episode.data["review_notes"] if n.get("stage") != "video"]
    made = kept = 0
    for scene in episode.data["scenes"]:
        label = f"Scene {scene['n']:02d}: "
        clip = episode.path(clip_name(scene))
        mine = own_image(episode, scene)
        source = str(mine.relative_to(episode.dir).as_posix()) if mine else "composed"
        seconds = clip_seconds(scene)
        up_to_date = (clip.exists() and not scene.get("clip_placeholder")
                      and scene.get("clip_from") == source and scene.get("clip_length") == seconds
                      and (not mine or mine.stat().st_mtime <= clip.stat().st_mtime))
        if up_to_date:
            kept += 1
            continue
        try:
            if mine:
                picture = mine
            else:
                picture = episode.path("images", f"auto_scene_{scene['n']:02d}.png")
                for p in compose(scene, channel, picture, backgrounds_dir=backgrounds_dir):
                    episode.add_review_note(f"Character image missing: {p}", stage="video", scene=scene["n"])
            ken_burns(picture, clip, seconds, zoom_in=scene["n"] % 2 == 1)
        except Exception as e:  # noqa: BLE001
            raise StageError(f"{label}could not build the clip ({e}). Fix the picture, then rerun: "
                             f"python run.py video {episode.slug}") from e
        scene.update(clip_file=clip_name(scene), clip_placeholder=False, clip_from=source, clip_length=seconds)
        episode.save()
        made += 1
        info(f"{label}{'your image' if mine else 'built picture'}, {seconds:.1f} s")

    if kept:
        info(f"{kept} clip(s) already up to date, skipped")
    if not episode.reached("clips_ready"):
        episode.set_status("clips_ready")
    else:
        episode.save()
    info(f"All {len(episode.data['scenes'])} clips ready ({made} built). Want your own pictures? See {prompts}")
    return episode
