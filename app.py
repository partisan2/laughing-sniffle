import imageio_ffmpeg
from moviepy import VideoFileClip, ImageClip, TextClip, CompositeVideoClip
import numpy as np
from PIL import Image, ImageColor, ImageTk
import os
import queue
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, font as tkfont, messagebox, ttk


CAPTION_MARGIN = (10, 10)
DEFAULT_FONT_FAMILY = "Nirmala UI"
PREFERRED_FONTS = (
    "Nirmala UI",
    "Iskoola Pota",
    "Noto Sans Sinhala",
    "Segoe UI",
    "Arial",
    "Tahoma",
    "Yu Gothic",
    "Malgun Gothic",
    "Microsoft YaHei",
    "SimSun",
)


def getVideo(folder="."):
    with os.scandir(folder) as entries:
        video_files = [
            entry.path
            for entry in entries
            if entry.is_file() and entry.name.lower().endswith(".mp4")
        ]
    return sorted(video_files, key=lambda path: os.path.basename(path).lower())


def normalize_output_path(output_name, default_folder="."):
    cleaned = (output_name or "").strip().strip('"').strip("'")
    if not cleaned:
        cleaned = "output.gif"
    elif not cleaned.lower().endswith(".gif"):
        cleaned += ".gif"

    if not os.path.isabs(cleaned):
        cleaned = os.path.join(default_folder, cleaned)
    return os.path.abspath(cleaned)


def parse_color_rgb(color):
    cleaned = (color or "").strip() or "white"
    try:
        return ImageColor.getrgb(cleaned)[:3]
    except ValueError:
        return (255, 255, 255)


def _escape_ass_text(text):
    # Preserve Unicode including Sinhala ZWJ (\u200d) while escaping ASS control sequences.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.replace("\\", "\\\u200b")
    normalized = normalized.replace("{", r"\{").replace("}", r"\}")
    return normalized.replace("\n", r"\N")


def _escape_ffmpeg_filter_path(path):
    return path.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _sanitize_font_family(font_family):
    cleaned = (font_family or "").replace(",", "").replace("{", "").replace("}", "").replace("\\", "").strip()
    return cleaned or DEFAULT_FONT_FAMILY


def render_caption_image(
    text,
    font_size=24,
    color="white",
    font_family=DEFAULT_FONT_FAMILY,
    bold=False,
    italic=False,
    margin=CAPTION_MARGIN,
):
    """Render a caption to a tightly cropped RGBA PIL.Image using ffmpeg/libass.

    Uses HarfBuzz + FriBidi + DirectWrite via libass for accurate complex-script
    shaping (Sinhala, Tamil, Hindi, Arabic RTL, CJK, etc.) plus bold and italic
    (including synthetic oblique when a font lacks a native italic face).
    """
    font_size = max(1, int(font_size))
    margin_x, margin_y = int(margin[0]), int(margin[1])
    rgb = parse_color_rgb(color)
    safe_font = _sanitize_font_family(font_family)

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    max_chars = max((len(line) for line in lines), default=1)
    pad_start_x = max(24, int(font_size * 0.7))
    pad_start_y = max(20, int(font_size * 0.5))

    canvas_w = max(256, int(pad_start_x * 2 + max_chars * font_size * 1.5) + 64)
    canvas_h = max(128, int(pad_start_y * 2 + len(lines) * font_size * 2.2) + 64)
    canvas_w = min(8192, canvas_w + (canvas_w % 2))
    canvas_h = min(4096, canvas_h + (canvas_h % 2))

    bold_flag = 1 if bold else 0
    italic_flag = 1 if italic else 0
    escaped_text = _escape_ass_text(text)

    ass_content = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {canvas_w}\n"
        f"PlayResY: {canvas_h}\n"
        "WrapStyle: 2\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{safe_font},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,"
        f"{{\\an7\\pos({pad_start_x},{pad_start_y})\\b{bold_flag}\\i{italic_flag}}}{escaped_text}\n"
    )

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    try:
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = os.path.join(tmp, "caption.ass")
            png_path = os.path.join(tmp, "caption.png")
            with open(ass_path, "w", encoding="utf-8-sig") as f:
                f.write(ass_content)

            esc_ass = _escape_ffmpeg_filter_path(ass_path)
            cmd = [
                ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c=black:s={canvas_w}x{canvas_h}:d=0.1",
                "-vf",
                f"ass=filename='{esc_ass}'",
                "-update",
                "1",
                "-frames:v",
                "1",
                png_path,
            ]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                creationflags=creationflags,
            )
            if result.returncode != 0 or not os.path.exists(png_path):
                raise RuntimeError(result.stderr.strip() or "ffmpeg/libass failed to render text")

            with Image.open(png_path) as rendered:
                alpha_mask = rendered.convert("L").copy()

        bbox = alpha_mask.getbbox()
        if not bbox:
            return Image.new("RGBA", (max(1, margin_x * 2), max(1, margin_y * 2)), (*rgb, 0))

        cropped_mask = alpha_mask.crop(bbox)
        solid = Image.new("RGBA", cropped_mask.size, (*rgb, 255))
        solid.putalpha(cropped_mask)

        out_w = cropped_mask.width + margin_x * 2
        out_h = cropped_mask.height + margin_y * 2
        result_img = Image.new("RGBA", (out_w, out_h), (*rgb, 0))
        result_img.paste(solid, (margin_x, margin_y))
        return result_img
    except Exception:
        # Fallback to MoviePy TextClip if ffmpeg/libass is unavailable.
        fallback_clip = TextClip(
            text=text,
            font_size=font_size,
            color=color or "white",
            margin=margin,
        )
        try:
            rgb_arr = fallback_clip.get_frame(0)
            rgba = Image.fromarray(rgb_arr).convert("RGBA")
            if fallback_clip.mask is not None:
                mask_arr = (np.clip(fallback_clip.mask.get_frame(0), 0.0, 1.0) * 255).astype(np.uint8)
                rgba.putalpha(Image.fromarray(mask_arr, mode="L"))
            return rgba
        finally:
            fallback_clip.close()


def get_available_fonts(root=None):
    try:
        installed = set(tkfont.families(root))
    except Exception:
        installed = set()

    preferred_present = [name for name in PREFERRED_FONTS if name in installed]
    remaining = sorted(
        name for name in installed if name not in preferred_present and not name.startswith("@")
    )
    fonts = preferred_present + remaining
    return fonts if fonts else [DEFAULT_FONT_FAMILY, "Segoe UI", "Arial"]


def inspect_video(video_path):
    clip = VideoFileClip(video_path)
    try:
        return clip.size[0], clip.size[1], float(clip.duration)
    finally:
        clip.close()


def extract_video_frame(video_path, timestamp=0.0):
    clip = VideoFileClip(video_path)
    try:
        width, height = int(clip.size[0]), int(clip.size[1])
        duration = float(clip.duration)
        safe_time = max(0.0, min(float(timestamp), max(0.0, duration - 1e-3)))
        frame = clip.get_frame(safe_time)
        pil_image = Image.fromarray(frame)
        return pil_image, width, height, duration, safe_time
    finally:
        clip.close()


def _safe_close(*clips):
    seen = set()
    for clip in clips:
        if clip is None or id(clip) in seen:
            continue
        seen.add(id(clip))
        try:
            clip.close()
        except Exception:
            pass


def render_gif(
    video_path,
    output_gif_path,
    start_time,
    end_time,
    captions=None,
    fps=12,
    resize_factor=1.0,
    on_status=None,
):
    video_path = video_path.strip().strip('"').strip("'")
    output_gif_path = normalize_output_path(output_gif_path)

    if start_time < 0:
        raise ValueError("Start time must be 0 or greater.")
    if end_time <= start_time:
        raise ValueError("End time must be greater than start time.")
    if fps <= 0:
        raise ValueError("FPS must be greater than 0.")
    if resize_factor <= 0:
        raise ValueError("Resize scale factor must be greater than 0.")

    def report(message):
        if on_status:
            on_status(message)

    base_clip = None
    clip = None
    text_clips = []
    composited_clip = None
    final_clip = None

    try:
        report("Loading video clip...")
        base_clip = VideoFileClip(video_path)
        duration = float(base_clip.duration)

        if start_time >= duration:
            raise ValueError(
                f"Start time ({start_time:.2f}s) must be less than video duration ({duration:.2f}s)."
            )
        if end_time > duration + 1e-3:
            raise ValueError(
                f"End time ({end_time:.2f}s) exceeds video duration ({duration:.2f}s)."
            )
        clamped_end = min(end_time, duration)

        clip = base_clip.subclipped(start_time, clamped_end)
        overlay_clips = [clip]

        for caption in captions or []:
            rgba_image = render_caption_image(
                text=caption["text"],
                font_size=caption["font_size"],
                color=caption["color"],
                font_family=caption.get("font_family", DEFAULT_FONT_FAMILY),
                bold=caption.get("bold", False),
                italic=caption.get("italic", False),
                margin=CAPTION_MARGIN,
            )
            txt_clip = (
                ImageClip(np.array(rgba_image), transparent=True)
                .with_duration(clip.duration)
                .with_position((caption["x"], caption["y"]))
            )
            text_clips.append(txt_clip)
            overlay_clips.append(txt_clip)

        report("Compositing layers...")
        composited_clip = CompositeVideoClip(overlay_clips)
        final_clip = (
            composited_clip.resized(resize_factor)
            if resize_factor != 1.0
            else composited_clip
        )

        report(f"Rendering GIF to '{os.path.basename(output_gif_path)}'...")
        final_clip.write_gif(output_gif_path, fps=fps)
        return output_gif_path
    finally:
        _safe_close(final_clip, composited_clip, *text_clips, clip, base_clip)


def create_dynamic_gif(video_path=None):
    print("--- Dynamic Video-to-GIF Generator (MoviePy v2.x) ---")

    if not video_path:
        video_files = getVideo()
        if not video_files:
            print("No video files found!")
        video_path = input("Enter video file path (e.g., input.mp4): ").strip()
    video_path = video_path.strip().strip('"').strip("'")
    print(f"Selected video: {video_path}")

    output_gif_path = normalize_output_path(
        input("Enter output GIF name (e.g., output.gif): ")
    )

    try:
        start_time = float(input("Enter start time in seconds (e.g., 2.5): "))
        end_time = float(input("Enter end time in seconds (e.g., 7.0): "))
    except ValueError:
        print("[Error] Time format must be a number.")
        return

    captions = []
    while True:
        add_more = input("\nDo you want to add a caption? (y/n): ").strip().lower()
        if add_more != "y":
            break

        text_content = input("  -> Enter caption text: ")
        try:
            x_coord = int(input("  -> Enter X coordinate (pixels from left): "))
            y_coord = int(input("  -> Enter Y coordinate (pixels from top): "))
            font_size = int(input("  -> Enter font size (e.g., 24): "))
        except ValueError:
            print("  [Error] Coordinates and font size must be integers. Skipping this caption.")
            continue

        font_color = input("  -> Enter text color (e.g., 'white', 'yellow', 'red'): ").strip() or "white"
        font_family = input(f"  -> Enter font family [Default '{DEFAULT_FONT_FAMILY}']: ").strip() or DEFAULT_FONT_FAMILY
        bold = input("  -> Bold? (y/n) [Default n]: ").strip().lower() == "y"
        italic = input("  -> Italic? (y/n) [Default n]: ").strip().lower() == "y"
        captions.append(
            {
                "text": text_content,
                "x": x_coord,
                "y": y_coord,
                "font_size": font_size,
                "color": font_color,
                "font_family": font_family,
                "bold": bold,
                "italic": italic,
            }
        )

    try:
        fps_input = input("\nEnter FPS for GIF [Default 12]: ").strip()
        fps = int(fps_input) if fps_input else 12
        resize_input = input(
            "Enter resize scale factor (e.g., 0.5 to shrink, 1.0 for original) [Default 1.0]: "
        ).strip()
        resize_factor = float(resize_input) if resize_input else 1.0
    except ValueError:
        fps = 12
        resize_factor = 1.0

    try:
        saved_path = render_gif(
            video_path=video_path,
            output_gif_path=output_gif_path,
            start_time=start_time,
            end_time=end_time,
            captions=captions,
            fps=fps,
            resize_factor=resize_factor,
            on_status=print,
        )
        print(f"\nGIF creation complete! Saved to '{saved_path}'.")
    except Exception as e:
        print(f"[Error]: {e}")


def show(msg):
    messagebox.showinfo("info", msg)


class GifApp:
    def __init__(self, window, initial_folder=None):
        self.window = window
        self.window.title("GIF APP")
        self.window.geometry("1140x740")
        self.window.minsize(920, 620)

        self.current_folder = os.path.abspath(initial_folder or os.getcwd())
        self.video_paths = []
        self.selected_video = None
        self.video_size = None
        self.video_duration = None
        self.captions = []
        self._selected_caption_idx = None

        self._is_rendering = False
        self._frame_token = 0
        self._output_customized = False
        self._end_customized = False
        self._ui_queue = queue.Queue()

        # Preview state and rendered caption caches
        self._preview_source_image = None
        self._preview_photo = None
        self._preview_display_size = (0, 0)
        self._preview_scale = 1.0
        self._preview_offset = (0, 0)
        self._preview_image_id = None
        self._caption_image_cache = {}   # style key -> RGBA PIL.Image
        self._caption_photo_cache = {}   # (style key, disp_w, disp_h) -> ImageTk.PhotoImage
        self._caption_photos = []        # strong refs for currently displayed PhotoImages
        self._caption_bboxes = []        # list of (idx, (x1, y1, x2, y2)) in drawing order
        self._drag_state = None

        self.available_fonts = get_available_fonts(self.window)
        default_font = (
            DEFAULT_FONT_FAMILY if DEFAULT_FONT_FAMILY in self.available_fonts else self.available_fonts[0]
        )
        self._ui_unicode_font = (default_font, 10)

        self.folder_var = tk.StringVar(value=self.current_folder)
        self.folder_status_var = tk.StringVar(value="")
        self.video_info_var = tk.StringVar(value="Selected: None")

        self.output_var = tk.StringVar(value="output.gif")
        self.start_var = tk.StringVar(value="0")
        self.end_var = tk.StringVar(value="")
        self.fps_var = tk.StringVar(value="12")
        self.resize_var = tk.StringVar(value="1.0")

        self.caption_text_var = tk.StringVar(value="")
        self.caption_font_var = tk.StringVar(value=default_font)
        self.caption_bold_var = tk.BooleanVar(value=False)
        self.caption_italic_var = tk.BooleanVar(value=False)
        self.caption_x_var = tk.StringVar(value="10")
        self.caption_y_var = tk.StringVar(value="10")
        self.caption_size_var = tk.StringVar(value="32")
        self.caption_color_var = tk.StringVar(value="white")

        self.preview_time_var = tk.DoubleVar(value=0.0)
        self.preview_hint_var = tk.StringVar(
            value="Select a video to preview. Add captions (Sinhala/Unicode supported), then drag them."
        )
        self.render_status_var = tk.StringVar(value="Select an MP4 file to get started.")

        self._build_ui()
        self.load_folder(self.current_folder)
        self._process_ui_queue()

    def _build_ui(self):
        container = tk.Frame(self.window, padx=12, pady=12)
        container.pack(fill=tk.BOTH, expand=True)

        body = tk.Frame(container)
        body.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        body.columnconfigure(0, weight=0, minsize=470)
        body.columnconfigure(1, weight=1, minsize=420)
        body.rowconfigure(0, weight=1)

        left_col = tk.Frame(body)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        right_col = tk.Frame(body)
        right_col.grid(row=0, column=1, sticky="nsew")

        # 1. Input Video section
        video_frame = tk.LabelFrame(left_col, text="1. Input Video", padx=10, pady=8)
        video_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        folder_row = tk.Frame(video_frame)
        folder_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(folder_row, text="Folder:").pack(side=tk.LEFT, padx=(0, 6))
        tk.Entry(folder_row, textvariable=self.folder_var, state="readonly").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
        )
        self.choose_folder_button = tk.Button(
            folder_row, text="Choose Folder", command=self.choose_folder
        )
        self.choose_folder_button.pack(side=tk.RIGHT)

        list_frame = tk.Frame(video_frame)
        list_frame.pack(fill=tk.BOTH, expand=True)

        video_scrollbar = tk.Scrollbar(list_frame, orient=tk.VERTICAL)
        self.video_listbox = tk.Listbox(
            list_frame,
            height=5,
            selectmode=tk.SINGLE,
            exportselection=False,
            yscrollcommand=video_scrollbar.set,
        )
        video_scrollbar.config(command=self.video_listbox.yview)
        self.video_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        video_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.video_listbox.bind("<<ListboxSelect>>", self._on_video_select)

        tk.Label(video_frame, textvariable=self.folder_status_var, anchor="w", fg="#555555").pack(
            fill=tk.X, pady=(4, 0)
        )
        tk.Label(video_frame, textvariable=self.video_info_var, anchor="w").pack(fill=tk.X, pady=(2, 0))

        # 2. Output & Clip Settings section
        settings_frame = tk.LabelFrame(left_col, text="2. Output & Clip Settings", padx=10, pady=8)
        settings_frame.pack(fill=tk.X, pady=(0, 8))

        output_row = tk.Frame(settings_frame)
        output_row.pack(fill=tk.X, pady=(0, 8))

        tk.Label(output_row, text="Output GIF:").pack(side=tk.LEFT, padx=(0, 6))
        self.output_entry = tk.Entry(output_row, textvariable=self.output_var)
        self.output_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.output_entry.bind("<KeyRelease>", self._mark_output_customized)
        self.browse_output_button = tk.Button(
            output_row, text="Browse...", command=self.browse_output
        )
        self.browse_output_button.pack(side=tk.RIGHT)

        params_row = tk.Frame(settings_frame)
        params_row.pack(fill=tk.X)

        tk.Label(params_row, text="Start (s):").pack(side=tk.LEFT)
        tk.Entry(params_row, textvariable=self.start_var, width=7).pack(
            side=tk.LEFT, padx=(4, 10)
        )

        tk.Label(params_row, text="End (s):").pack(side=tk.LEFT)
        self.end_entry = tk.Entry(params_row, textvariable=self.end_var, width=7)
        self.end_entry.pack(side=tk.LEFT, padx=(4, 10))
        self.end_entry.bind("<KeyRelease>", self._mark_end_customized)

        tk.Label(params_row, text="FPS:").pack(side=tk.LEFT)
        tk.Entry(params_row, textvariable=self.fps_var, width=5).pack(
            side=tk.LEFT, padx=(4, 10)
        )

        tk.Label(params_row, text="Scale:").pack(side=tk.LEFT)
        tk.Entry(params_row, textvariable=self.resize_var, width=5).pack(side=tk.LEFT, padx=(4, 0))

        # 3. Captions section
        caption_frame = tk.LabelFrame(left_col, text="3. Captions (Optional)", padx=10, pady=8)
        caption_frame.pack(fill=tk.BOTH, expand=True)

        text_row = tk.Frame(caption_frame)
        text_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(text_row, text="Text:").pack(side=tk.LEFT, padx=(0, 6))
        tk.Entry(
            text_row,
            textvariable=self.caption_text_var,
            font=self._ui_unicode_font,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        font_row = tk.Frame(caption_frame)
        font_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(font_row, text="Font:").pack(side=tk.LEFT, padx=(0, 6))
        self.font_combobox = ttk.Combobox(
            font_row,
            textvariable=self.caption_font_var,
            values=self.available_fonts,
            state="readonly",
            width=22,
        )
        self.font_combobox.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        tk.Checkbutton(font_row, text="Bold", variable=self.caption_bold_var).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        tk.Checkbutton(font_row, text="Italic", variable=self.caption_italic_var).pack(side=tk.LEFT)

        style_row = tk.Frame(caption_frame)
        style_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(style_row, text="X:").pack(side=tk.LEFT)
        tk.Entry(style_row, textvariable=self.caption_x_var, width=6).pack(
            side=tk.LEFT, padx=(3, 8)
        )

        tk.Label(style_row, text="Y:").pack(side=tk.LEFT)
        tk.Entry(style_row, textvariable=self.caption_y_var, width=6).pack(
            side=tk.LEFT, padx=(3, 8)
        )

        tk.Label(style_row, text="Size:").pack(side=tk.LEFT)
        tk.Entry(style_row, textvariable=self.caption_size_var, width=5).pack(
            side=tk.LEFT, padx=(3, 8)
        )

        tk.Label(style_row, text="Color:").pack(side=tk.LEFT)
        tk.Entry(style_row, textvariable=self.caption_color_var, width=9).pack(
            side=tk.LEFT, padx=(3, 6)
        )
        tk.Button(style_row, text="Pick", command=self.pick_caption_color).pack(side=tk.LEFT)

        caption_buttons = tk.Frame(caption_frame)
        caption_buttons.pack(fill=tk.X, pady=(0, 6))
        tk.Button(caption_buttons, text="Add Caption", command=self.add_caption).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        tk.Button(
            caption_buttons, text="Update Selected", command=self.update_selected_caption
        ).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(caption_buttons, text="Remove", command=self.remove_caption).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        tk.Button(caption_buttons, text="Clear All", command=self.clear_captions).pack(side=tk.LEFT)

        caption_list_frame = tk.Frame(caption_frame)
        caption_list_frame.pack(fill=tk.BOTH, expand=True)

        caption_scrollbar = tk.Scrollbar(caption_list_frame, orient=tk.VERTICAL)
        self.caption_listbox = tk.Listbox(
            caption_list_frame,
            height=5,
            selectmode=tk.SINGLE,
            exportselection=False,
            font=self._ui_unicode_font,
            yscrollcommand=caption_scrollbar.set,
        )
        caption_scrollbar.config(command=self.caption_listbox.yview)
        self.caption_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        caption_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.caption_listbox.bind("<<ListboxSelect>>", self._on_caption_list_select)

        # 4. Interactive Preview section
        preview_frame = tk.LabelFrame(
            right_col, text="4. Video Preview (Drag Text to Position)", padx=10, pady=8
        )
        preview_frame.pack(fill=tk.BOTH, expand=True)

        self.preview_canvas = tk.Canvas(
            preview_frame,
            bg="#1e1e1e",
            highlightthickness=1,
            highlightbackground="#444444",
            width=480,
            height=360,
        )
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self.preview_canvas.bind("<Configure>", self._on_canvas_configure)
        self.preview_canvas.bind("<ButtonPress-1>", self._on_canvas_press)
        self.preview_canvas.bind("<B1-Motion>", self._on_canvas_drag)
        self.preview_canvas.bind("<ButtonRelease-1>", self._on_canvas_release)

        scrub_row = tk.Frame(preview_frame)
        scrub_row.pack(fill=tk.X, pady=(8, 4))

        tk.Label(scrub_row, text="Frame (s):").pack(side=tk.LEFT, padx=(0, 6))
        self.time_scale = tk.Scale(
            scrub_row,
            from_=0.0,
            to=1.0,
            resolution=0.1,
            orient=tk.HORIZONTAL,
            variable=self.preview_time_var,
            state=tk.DISABLED,
        )
        self.time_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.time_scale.bind("<ButtonRelease-1>", self._on_scrub_release)

        self.show_frame_button = tk.Button(
            scrub_row,
            text="Load Frame",
            state=tk.DISABLED,
            command=self._load_current_preview_frame,
        )
        self.show_frame_button.pack(side=tk.RIGHT)

        tk.Label(preview_frame, textvariable=self.preview_hint_var, anchor="w", fg="#555555").pack(
            fill=tk.X
        )

        # Bottom status & actions
        status_row = tk.Frame(container)
        status_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(status_row, textvariable=self.render_status_var, anchor="w", fg="#333333").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        self.progress = ttk.Progressbar(status_row, mode="indeterminate", length=180)
        self.progress.pack(side=tk.RIGHT)

        action_row = tk.Frame(container)
        action_row.pack(fill=tk.X)
        tk.Button(action_row, text="Close", command=self.window.destroy).pack(side=tk.RIGHT)
        self.generate_button = tk.Button(
            action_row,
            text="Generate GIF",
            state=tk.DISABLED,
            command=self.start_generation,
        )
        self.generate_button.pack(side=tk.RIGHT, padx=(0, 8))

    def _caption_cache_key(self, caption):
        return (
            caption["text"],
            int(caption["font_size"]),
            caption["color"],
            caption.get("font_family", DEFAULT_FONT_FAMILY),
            bool(caption.get("bold", False)),
            bool(caption.get("italic", False)),
        )

    def _get_caption_rgba(self, caption):
        key = self._caption_cache_key(caption)
        cached = self._caption_image_cache.get(key)
        if cached is None:
            cached = render_caption_image(
                text=caption["text"],
                font_size=caption["font_size"],
                color=caption["color"],
                font_family=caption.get("font_family", DEFAULT_FONT_FAMILY),
                bold=caption.get("bold", False),
                italic=caption.get("italic", False),
                margin=CAPTION_MARGIN,
            )
            self._caption_image_cache[key] = cached
        return key, cached

    def _get_caption_photo(self, caption, scale):
        key, rgba = self._get_caption_rgba(caption)
        disp_w = max(1, int(round(rgba.width * scale)))
        disp_h = max(1, int(round(rgba.height * scale)))
        photo_key = (key, disp_w, disp_h)
        photo = self._caption_photo_cache.get(photo_key)
        if photo is None:
            resized = rgba.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(resized)
            self._caption_photo_cache[photo_key] = photo
        return photo, disp_w, disp_h

    def _mark_output_customized(self, _event=None):
        self._output_customized = True

    def _mark_end_customized(self, _event=None):
        self._end_customized = True

    def choose_folder(self):
        chosen_folder = filedialog.askdirectory(
            parent=self.window,
            initialdir=self.current_folder,
            title="Select Folder Containing MP4 Videos",
        )
        if chosen_folder:
            self.load_folder(chosen_folder)

    def load_folder(self, folder):
        folder = os.path.abspath(folder)
        self.current_folder = folder
        self.folder_var.set(folder)

        self._frame_token += 1
        self.video_listbox.delete(0, tk.END)
        self.video_paths = []
        self.selected_video = None
        self.video_size = None
        self.video_duration = None
        self._preview_source_image = None
        self._preview_photo = None
        self._preview_display_size = (0, 0)
        self._clear_preview_canvas("No video selected")
        self.video_info_var.set("Selected: None")
        self.time_scale.config(state=tk.DISABLED, from_=0.0, to=1.0)
        self.preview_time_var.set(0.0)
        self._update_controls_state()

        try:
            self.video_paths = getVideo(folder)
        except OSError as e:
            self.folder_status_var.set(f"Error reading folder: {e}")
            messagebox.showerror("Error", f"Could not read folder:\n{e}", parent=self.window)
            return

        for path in self.video_paths:
            self.video_listbox.insert(tk.END, os.path.basename(path))

        if not self.video_paths:
            self.folder_status_var.set("No MP4 files found in this folder.")
            self.render_status_var.set("Choose a folder containing MP4 files.")
        else:
            self.folder_status_var.set(f"{len(self.video_paths)} MP4 file(s) found.")
            self.render_status_var.set("Select an MP4 file to configure and generate a GIF.")

    def _on_video_select(self, _event=None):
        selection = self.video_listbox.curselection()
        if not selection:
            self._frame_token += 1
            self.selected_video = None
            self.video_size = None
            self.video_duration = None
            self._preview_source_image = None
            self._preview_photo = None
            self._preview_display_size = (0, 0)
            self._clear_preview_canvas("No video selected")
            self.video_info_var.set("Selected: None")
            self.time_scale.config(state=tk.DISABLED, from_=0.0, to=1.0)
            self._update_controls_state()
            return

        selected_path = self.video_paths[selection[0]]
        self.selected_video = selected_path
        self.video_size = None
        self.video_duration = None
        self._end_customized = False

        if not self._output_customized or not self.output_var.get().strip():
            stem = os.path.splitext(os.path.basename(selected_path))[0]
            self.output_var.set(f"{stem}.gif")
            self._output_customized = False

        self.video_info_var.set(f"Selected: {os.path.basename(selected_path)} (loading preview...)")
        self.preview_hint_var.set("Loading video frame...")
        self.render_status_var.set("Ready to configure GIF settings.")
        self._clear_preview_canvas("Loading preview frame...")
        self._update_controls_state()

        try:
            initial_t = max(0.0, float(self.start_var.get().strip() or 0.0))
        except ValueError:
            initial_t = 0.0
        self.preview_time_var.set(initial_t)
        self._request_preview_frame(selected_path, initial_t, update_metadata=True)

    def _request_preview_frame(self, video_path, timestamp, update_metadata=False):
        self._frame_token += 1
        token = self._frame_token
        threading.Thread(
            target=self._preview_frame_worker,
            args=(video_path, timestamp, token, update_metadata),
            daemon=True,
        ).start()

    def _preview_frame_worker(self, video_path, timestamp, token, update_metadata):
        try:
            pil_image, width, height, duration, safe_time = extract_video_frame(
                video_path, timestamp
            )
        except Exception as e:
            self._schedule_ui(self._on_preview_error, token, video_path, str(e))
            return
        self._schedule_ui(
            self._on_preview_loaded,
            token,
            video_path,
            pil_image,
            width,
            height,
            duration,
            safe_time,
            update_metadata,
        )

    def _on_preview_loaded(
        self, token, video_path, pil_image, width, height, duration, safe_time, update_metadata
    ):
        if token != self._frame_token:
            return
        self.video_size = (width, height)
        self.video_duration = duration
        self._preview_source_image = pil_image
        self._preview_display_size = (0, 0)

        if update_metadata:
            self.video_info_var.set(
                f"Selected: {os.path.basename(video_path)}  |  {width}x{height} px  |  {duration:.2f}s"
            )
            if not self._end_customized:
                self.end_var.set(f"{duration:.2f}")
            self.time_scale.config(
                state=tk.NORMAL,
                from_=0.0,
                to=max(0.1, round(duration, 2)),
            )

        self.preview_time_var.set(round(safe_time, 2))
        self.preview_hint_var.set(
            "Drag any caption directly on the preview to reposition it."
        )
        self._redraw_preview(force_resize=True)

    def _on_preview_error(self, token, video_path, error_msg):
        if token != self._frame_token:
            return
        self.video_info_var.set(
            f"Selected: {os.path.basename(video_path)}  |  Could not load preview ({error_msg})"
        )
        self.preview_hint_var.set("Preview unavailable for this file.")
        self._clear_preview_canvas(f"Could not load preview:\n{error_msg}")

    def _on_scrub_release(self, _event=None):
        if not self.selected_video or self.video_duration is None:
            return
        self._request_preview_frame(
            self.selected_video, self.preview_time_var.get(), update_metadata=False
        )

    def _load_current_preview_frame(self):
        if not self.selected_video:
            return
        self._request_preview_frame(
            self.selected_video, self.preview_time_var.get(), update_metadata=False
        )

    def _clear_preview_canvas(self, message=""):
        self.preview_canvas.delete("all")
        self._preview_image_id = None
        self._caption_photos.clear()
        self._caption_bboxes.clear()
        if message:
            canvas_w = max(200, self.preview_canvas.winfo_width())
            canvas_h = max(150, self.preview_canvas.winfo_height())
            self.preview_canvas.create_text(
                canvas_w // 2,
                canvas_h // 2,
                text=message,
                fill="#cccccc",
                justify=tk.CENTER,
                width=max(160, canvas_w - 40),
            )

    def _on_canvas_configure(self, _event=None):
        if self._preview_source_image is not None:
            self._redraw_preview(force_resize=False)

    def _redraw_preview(self, force_resize=False):
        if self._preview_source_image is None or not self.video_size:
            return

        vid_w, vid_h = self.video_size
        canvas_w = self.preview_canvas.winfo_width()
        canvas_h = self.preview_canvas.winfo_height()
        if canvas_w <= 1:
            canvas_w = int(self.preview_canvas.cget("width"))
        if canvas_h <= 1:
            canvas_h = int(self.preview_canvas.cget("height"))

        scale = min(canvas_w / vid_w, canvas_h / vid_h)
        disp_w = max(1, int(round(vid_w * scale)))
        disp_h = max(1, int(round(vid_h * scale)))
        offset_x = (canvas_w - disp_w) // 2
        offset_y = (canvas_h - disp_h) // 2

        self._preview_scale = scale
        self._preview_offset = (offset_x, offset_y)

        if force_resize or (disp_w, disp_h) != self._preview_display_size or self._preview_photo is None:
            resized = self._preview_source_image.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
            self._preview_photo = ImageTk.PhotoImage(resized)
            self._preview_display_size = (disp_w, disp_h)
            self.preview_canvas.delete("all")
            self._preview_image_id = self.preview_canvas.create_image(
                offset_x, offset_y, anchor="nw", image=self._preview_photo, tags=("bg",)
            )
        else:
            if self._preview_image_id is not None:
                self.preview_canvas.coords(self._preview_image_id, offset_x, offset_y)

        self._redraw_caption_overlays()

    def _redraw_caption_overlays(self):
        self.preview_canvas.delete("caption_overlay")
        self._caption_photos.clear()
        self._caption_bboxes.clear()

        if self._preview_source_image is None or not self.video_size:
            return

        scale = self._preview_scale
        offset_x, offset_y = self._preview_offset

        for idx, caption in enumerate(self.captions):
            photo, disp_w, disp_h = self._get_caption_photo(caption, scale)
            self._caption_photos.append(photo)

            x1 = offset_x + caption["x"] * scale
            y1 = offset_y + caption["y"] * scale
            x2 = x1 + disp_w
            y2 = y1 + disp_h

            is_selected = idx == self._selected_caption_idx
            outline_color = "#00e5ff" if is_selected else "#999999"
            dash = () if is_selected else (3, 3)

            self.preview_canvas.create_rectangle(
                x1,
                y1,
                x2,
                y2,
                outline=outline_color,
                width=2 if is_selected else 1,
                dash=dash,
                tags=("caption_overlay", f"caption_{idx}"),
            )
            self.preview_canvas.create_image(
                x1,
                y1,
                anchor="nw",
                image=photo,
                tags=("caption_overlay", f"caption_{idx}"),
            )
            self._caption_bboxes.append((idx, (x1, y1, x2, y2)))

    def _hit_test_caption(self, canvas_x, canvas_y):
        for idx, (x1, y1, x2, y2) in reversed(self._caption_bboxes):
            if x1 <= canvas_x <= x2 and y1 <= canvas_y <= y2:
                return idx
        return None

    def _on_canvas_press(self, event):
        if self._preview_source_image is None or not self.video_size:
            return
        idx = self._hit_test_caption(event.x, event.y)
        if idx is None:
            return

        self._select_caption_index(idx, populate_fields=True)

        offset_x, offset_y = self._preview_offset
        scale = self._preview_scale
        caption = self.captions[idx]
        cap_cx = offset_x + caption["x"] * scale
        cap_cy = offset_y + caption["y"] * scale

        self._drag_state = {
            "index": idx,
            "dx": event.x - cap_cx,
            "dy": event.y - cap_cy,
        }
        self.preview_canvas.config(cursor="fleur")
        self._redraw_caption_overlays()

    def _on_canvas_drag(self, event):
        if not self._drag_state or not self.video_size:
            return

        idx = self._drag_state["index"]
        if idx >= len(self.captions):
            self._drag_state = None
            return

        offset_x, offset_y = self._preview_offset
        scale = self._preview_scale
        vid_w, vid_h = self.video_size

        new_cx = event.x - self._drag_state["dx"]
        new_cy = event.y - self._drag_state["dy"]
        new_vx = int(round((new_cx - offset_x) / scale))
        new_vy = int(round((new_cy - offset_y) / scale))

        new_vx = max(0, min(new_vx, max(0, vid_w - 1)))
        new_vy = max(0, min(new_vy, max(0, vid_h - 1)))

        caption = self.captions[idx]
        caption["x"] = new_vx
        caption["y"] = new_vy

        self.caption_x_var.set(str(new_vx))
        self.caption_y_var.set(str(new_vy))
        self.preview_hint_var.set(f"Moving caption: x={new_vx} px, y={new_vy} px")
        self._redraw_caption_overlays()

    def _on_canvas_release(self, _event=None):
        if not self._drag_state:
            return
        idx = self._drag_state["index"]
        self._drag_state = None
        self.preview_canvas.config(cursor="")

        if 0 <= idx < len(self.captions):
            self._refresh_caption_listbox_item(idx)
            c = self.captions[idx]
            self.preview_hint_var.set(
                f'Moved "{c["text"]}" to x={c["x"]} px, y={c["y"]} px'
            )

    def _populate_caption_fields(self, caption):
        self.caption_text_var.set(caption["text"])
        self.caption_x_var.set(str(caption["x"]))
        self.caption_y_var.set(str(caption["y"]))
        self.caption_size_var.set(str(caption["font_size"]))
        self.caption_color_var.set(caption["color"])
        self.caption_font_var.set(caption.get("font_family", DEFAULT_FONT_FAMILY))
        self.caption_bold_var.set(bool(caption.get("bold", False)))
        self.caption_italic_var.set(bool(caption.get("italic", False)))

    def _select_caption_index(self, idx, populate_fields=False):
        self._selected_caption_idx = idx
        self.caption_listbox.selection_clear(0, tk.END)
        if idx is not None and 0 <= idx < len(self.captions):
            self.caption_listbox.selection_set(idx)
            if populate_fields:
                self._populate_caption_fields(self.captions[idx])

    def _on_caption_list_select(self, _event=None):
        selection = self.caption_listbox.curselection()
        if not selection:
            self._selected_caption_idx = None
        else:
            idx = selection[0]
            self._selected_caption_idx = idx
            self._populate_caption_fields(self.captions[idx])
        self._redraw_caption_overlays()

    def _refresh_caption_listbox_item(self, idx):
        selected = self._selected_caption_idx == idx
        self.caption_listbox.delete(idx)
        self.caption_listbox.insert(idx, self._format_caption(self.captions[idx]))
        if selected:
            self.caption_listbox.selection_set(idx)

    def browse_output(self):
        current_name = self.output_var.get().strip() or "output.gif"
        if not current_name.lower().endswith(".gif"):
            current_name += ".gif"
        initial_dir = (
            os.path.dirname(current_name) if os.path.isabs(current_name) else self.current_folder
        )
        initial_file = os.path.basename(current_name)

        chosen_path = filedialog.asksaveasfilename(
            parent=self.window,
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=".gif",
            filetypes=[("GIF files", "*.gif"), ("All files", "*.*")],
            title="Save Output GIF As",
        )
        if chosen_path:
            self.output_var.set(chosen_path)
            self._output_customized = True

    def pick_caption_color(self):
        result = colorchooser.askcolor(
            parent=self.window,
            title="Choose Caption Text Color",
        )
        if result and result[1]:
            self.caption_color_var.set(result[1])

    def _format_caption(self, caption):
        flags = []
        if caption.get("bold"):
            flags.append("B")
        if caption.get("italic"):
            flags.append("I")
        style_tag = f"  |  {' '.join(flags)}" if flags else ""
        font_name = caption.get("font_family", DEFAULT_FONT_FAMILY)
        return (
            f'"{caption["text"]}"  |  ({caption["x"]}, {caption["y"]})'
            f'  |  {caption["font_size"]}px  |  {font_name}{style_tag}  |  {caption["color"]}'
        )

    def _parse_caption_inputs(self):
        text = self.caption_text_var.get()
        if not text.strip():
            messagebox.showwarning("Invalid Caption", "Please enter caption text.", parent=self.window)
            return None

        try:
            x_coord = int(self.caption_x_var.get().strip())
            y_coord = int(self.caption_y_var.get().strip())
            font_size = int(self.caption_size_var.get().strip())
        except ValueError:
            messagebox.showwarning(
                "Invalid Caption",
                "X, Y, and Size must be whole numbers.",
                parent=self.window,
            )
            return None

        if font_size <= 0:
            messagebox.showwarning(
                "Invalid Caption",
                "Font size must be greater than 0.",
                parent=self.window,
            )
            return None

        color = self.caption_color_var.get().strip() or "white"
        font_family = _sanitize_font_family(self.caption_font_var.get())
        return {
            "text": text,
            "x": x_coord,
            "y": y_coord,
            "font_size": font_size,
            "color": color,
            "font_family": font_family,
            "bold": bool(self.caption_bold_var.get()),
            "italic": bool(self.caption_italic_var.get()),
        }

    def add_caption(self):
        caption = self._parse_caption_inputs()
        if caption is None:
            return
        self.captions.append(caption)
        idx = len(self.captions) - 1
        self.caption_listbox.insert(tk.END, self._format_caption(caption))
        self._select_caption_index(idx, populate_fields=False)
        self.caption_text_var.set("")
        self._redraw_caption_overlays()

    def update_selected_caption(self):
        selection = self.caption_listbox.curselection()
        if not selection:
            messagebox.showinfo(
                "No Caption Selected",
                "Select a caption from the list or preview to update.",
                parent=self.window,
            )
            return
        caption = self._parse_caption_inputs()
        if caption is None:
            return
        idx = selection[0]
        self.captions[idx] = caption
        self._selected_caption_idx = idx
        self._refresh_caption_listbox_item(idx)
        self._redraw_caption_overlays()

    def remove_caption(self):
        selection = self.caption_listbox.curselection()
        if not selection:
            return
        index = selection[0]
        self.caption_listbox.delete(index)
        del self.captions[index]
        self._selected_caption_idx = None
        self._redraw_caption_overlays()

    def clear_captions(self):
        self.caption_listbox.delete(0, tk.END)
        self.captions.clear()
        self._selected_caption_idx = None
        self._caption_image_cache.clear()
        self._caption_photo_cache.clear()
        self._redraw_caption_overlays()

    def _validate_and_collect_settings(self):
        if not self.selected_video:
            raise ValueError("Please select an MP4 video first.")

        try:
            start_time = float(self.start_var.get().strip())
        except ValueError:
            raise ValueError("Start time must be a number (in seconds).")

        try:
            end_time = float(self.end_var.get().strip())
        except ValueError:
            raise ValueError("End time must be a number (in seconds).")

        if start_time < 0:
            raise ValueError("Start time must be 0 or greater.")
        if end_time <= start_time:
            raise ValueError("End time must be greater than start time.")
        if self.video_duration is not None and end_time > self.video_duration + 1e-3:
            raise ValueError(
                f"End time ({end_time:.2f}s) exceeds video duration ({self.video_duration:.2f}s)."
            )

        fps_text = self.fps_var.get().strip()
        try:
            fps = int(fps_text) if fps_text else 12
        except ValueError:
            raise ValueError("FPS must be a whole number.")
        if fps <= 0:
            raise ValueError("FPS must be greater than 0.")

        resize_text = self.resize_var.get().strip()
        try:
            resize_factor = float(resize_text) if resize_text else 1.0
        except ValueError:
            raise ValueError("Resize scale must be a number.")
        if resize_factor <= 0:
            raise ValueError("Resize scale must be greater than 0.")

        output_path = normalize_output_path(self.output_var.get(), self.current_folder)

        return {
            "video_path": self.selected_video,
            "output_gif_path": output_path,
            "start_time": start_time,
            "end_time": end_time,
            "captions": [dict(c) for c in self.captions],
            "fps": fps,
            "resize_factor": resize_factor,
        }

    def start_generation(self):
        if self._is_rendering:
            return

        try:
            params = self._validate_and_collect_settings()
        except ValueError as e:
            messagebox.showwarning("Invalid Settings", str(e), parent=self.window)
            return

        output_path = params["output_gif_path"]
        if os.path.exists(output_path):
            overwrite = messagebox.askyesno(
                "Overwrite Existing File?",
                f"The file already exists:\n{output_path}\n\nDo you want to overwrite it?",
                parent=self.window,
            )
            if not overwrite:
                return

        self._is_rendering = True
        self._update_controls_state()
        self.progress.start(12)
        self.render_status_var.set("Starting GIF generation...")

        threading.Thread(target=self._render_worker, args=(params,), daemon=True).start()

    def _render_worker(self, params):
        try:
            saved_path = render_gif(
                **params,
                on_status=lambda msg: self._schedule_ui(self.render_status_var.set, msg),
            )
        except Exception as e:
            self._schedule_ui(self._on_render_error, str(e))
            return
        self._schedule_ui(self._on_render_success, saved_path)

    def _on_render_success(self, saved_path):
        self._is_rendering = False
        self.progress.stop()
        self._update_controls_state()
        self.render_status_var.set(f"Done! Saved to {os.path.basename(saved_path)}")
        messagebox.showinfo(
            "GIF Created",
            f"GIF saved successfully to:\n{saved_path}",
            parent=self.window,
        )

    def _on_render_error(self, error_msg):
        self._is_rendering = False
        self.progress.stop()
        self._update_controls_state()
        self.render_status_var.set("GIF generation failed.")
        messagebox.showerror("Error", f"Could not create GIF:\n{error_msg}", parent=self.window)

    def _update_controls_state(self):
        can_generate = bool(self.selected_video) and not self._is_rendering
        self.generate_button.config(state=tk.NORMAL if can_generate else tk.DISABLED)
        folder_state = tk.DISABLED if self._is_rendering else tk.NORMAL
        self.choose_folder_button.config(state=folder_state)
        self.browse_output_button.config(state=folder_state)
        frame_btn_state = tk.NORMAL if self.selected_video else tk.DISABLED
        self.show_frame_button.config(state=frame_btn_state)

    def _schedule_ui(self, callback, *args):
        self._ui_queue.put((callback, args))

    def _process_ui_queue(self):
        try:
            if not self.window.winfo_exists():
                return
        except tk.TclError:
            return

        while True:
            try:
                callback, args = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            callback(*args)

        try:
            if self.window.winfo_exists():
                self.window.after(50, self._process_ui_queue)
        except tk.TclError:
            pass


if __name__ == "__main__":
    window = tk.Tk()
    app = GifApp(window)
    window.mainloop()
