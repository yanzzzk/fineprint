"""Record the product demo by driving the real app in Chrome.

    pip install playwright
    python tools/record_demo.py https://<service-url>

Writes docs/demo.mp4 (a captioned, narrated walkthrough, about a minute) and the
screenshots used in the README and slides to docs/img/. Nothing is mocked: the
script clicks through whatever instance the URL points at, so the recording
shows the deployed product, including real model latency.

The narration is the caption text, spoken by the macOS ``say`` command and mixed
in with ffmpeg. Each caption stays on screen until its line has been spoken, so
sound and picture cannot drift apart. Without ``say`` the video is silent, and
without ffmpeg the raw recording is left at docs/demo.webm.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "If I break the lease early, what will it cost me?"
VOICE = "Samantha"
GAP_SECONDS = 0.35  # silence left between two spoken lines
# The review is a live model call, so the wait is real. These lines fill it.
WAITING_LINES = (
    "This is a live call to the model, so it takes a few seconds. Progress is streamed.",
    "The answer must fit a fixed schema, and every quote is then located in the original text.",
)

# A visible cursor and a caption bar, because recorded video shows neither the
# mouse pointer nor a narrator. Styles are set through the CSSOM so the app's
# Content-Security-Policy does not need loosening.
OVERLAY = """
(() => {
  const build = () => {
    if (document.getElementById("demo-cursor")) return;
    const cursor = document.createElement("div");
    cursor.id = "demo-cursor";
    Object.assign(cursor.style, {
      position: "fixed", left: "-40px", top: "-40px", width: "22px", height: "22px",
      borderRadius: "50%", background: "rgba(214, 69, 40, .30)",
      border: "2px solid rgba(214, 69, 40, .95)", zIndex: "2147483647",
      pointerEvents: "none", transform: "translate(-50%, -50%)",
      transition: "width .12s, height .12s",
    });
    const caption = document.createElement("div");
    caption.id = "demo-caption";
    Object.assign(caption.style, {
      position: "fixed", left: "32%", bottom: "26px", transform: "translateX(-50%)",
      background: "rgba(22, 22, 26, .92)", color: "#fff", padding: "11px 20px",
      font: "600 18px/1.35 system-ui, -apple-system, sans-serif", borderRadius: "10px",
      zIndex: "2147483647", pointerEvents: "none", maxWidth: "56%", textAlign: "center",
      boxShadow: "0 6px 24px rgba(0, 0, 0, .28)", opacity: "0", transition: "opacity .3s",
    });
    document.documentElement.append(cursor, caption);
    addEventListener("mousemove", (e) => {
      cursor.style.left = e.clientX + "px";
      cursor.style.top = e.clientY + "px";
    }, true);
    const resize = (size) => () => { cursor.style.width = cursor.style.height = size; };
    addEventListener("mousedown", resize("13px"), true);
    addEventListener("mouseup", resize("22px"), true);
    window.demoCaption = (text) => {
      caption.textContent = text;
      caption.style.opacity = text ? "1" : "0";
    };
  };
  if (document.body) build();
  else addEventListener("DOMContentLoaded", build);
})();
"""


class Narration:
    """One spoken clip per caption, plus the moment each was shown in the video."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.clips: dict[str, tuple[Path, float]] = {}
        self.cues: list[tuple[float, Path]] = []

    @staticmethod
    def available() -> bool:
        return bool(shutil.which("say") and shutil.which("ffmpeg"))

    def clip(self, text: str) -> tuple[Path, float]:
        """The clip for a line and its length in seconds, synthesised on first use."""
        if text not in self.clips:
            path = self.folder / f"line-{len(self.clips):02d}.wav"
            subprocess.run(
                ["say", "-v", VOICE, "-o", str(path), "--data-format=LEI16@44100", text],
                check=True,
            )
            with wave.open(str(path)) as audio:
                seconds = audio.getnframes() / audio.getframerate()
            self.clips[text] = (path, seconds)
        return self.clips[text]


class Demo:
    """One walkthrough. With ``shots`` set it saves stills instead of pausing for viewers."""

    def __init__(
        self, page: Page, base: str, shots: Path | None, voice: Narration | None = None
    ) -> None:
        self.page, self.base, self.shots, self.voice = page, base.rstrip("/"), shots, voice
        self.started = time.monotonic()  # the video starts when its page is created
        self.voice_free_at = self.started

    def pause(self, seconds: float) -> None:
        if not self.shots:
            self.page.wait_for_timeout(int(seconds * 1000))

    def let_voice_finish(self) -> None:
        self.pause(max(0.0, self.voice_free_at - time.monotonic()))

    def caption(self, text: str) -> None:
        if self.shots:
            # The stills pass doubles as a rehearsal: it synthesises every line, so
            # the video pass only looks clips up and never waits on the synthesiser.
            if self.voice:
                self.voice.clip(text)
            return
        if self.voice:
            self.let_voice_finish()
            clip, seconds = self.voice.clip(text)
            self.voice.cues.append((time.monotonic() - self.started, clip))
            self.voice_free_at = time.monotonic() + seconds + GAP_SECONDS
        self.page.evaluate("(text) => window.demoCaption && window.demoCaption(text)", text)

    def shot(self, name: str) -> None:
        if self.shots:
            self.page.wait_for_timeout(400)  # let transitions settle
            self.page.screenshot(path=str(self.shots / f"{name}.png"))

    def click(self, target: Locator) -> None:
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        assert box, "element is not visible"
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.page.mouse.move(x, y, steps=1 if self.shots else 28)
        self.pause(0.35)
        self.page.mouse.click(x, y)

    def scroll(self, pixels: int) -> None:
        for _ in range(abs(pixels) // 40):
            self.page.mouse.wheel(0, 40 if pixels > 0 else -40)
            self.pause(0.03)

    def run(self) -> None:
        page = self.page
        page.goto(self.base + "/")
        page.wait_for_selector("#sample-list .chip")
        self.caption("FinePrint reads the fine print for you.")
        self.pause(2.5)

        self.caption("Paste or upload any contract. Here: a sample apartment lease.")
        self.click(page.locator("#sample-list .chip").first)
        # A function, not an expression string: the app's CSP forbids eval().
        page.wait_for_function("() => document.getElementById('doc-text').value.length > 500")
        self.pause(2.2)
        self.shot("landing")

        self.caption("One click starts the review.")
        self.click(page.locator("#analyze-btn"))
        self.pause(1.0)
        self.caption("The model reads the whole document and returns a structured report.")
        report = "#view-report:not([hidden]) .flag-head"
        for line in WAITING_LINES:  # said only while the model is still working
            self.let_voice_finish()
            if not self.shots and page.locator(report).count():
                break
            self.caption(line)
        page.wait_for_selector(report, timeout=240_000)
        page.mouse.move(430, 330, steps=1 if self.shots else 20)
        self.pause(0.8)
        self.shot("report")

        self.caption("A risk score, a verdict in plain English, and the key terms.")
        self.pause(3.8)
        self.caption("Red flags, ranked by severity. Each one quotes the document.")
        self.scroll(520)
        self.pause(3.4)
        self.shot("flags")

        self.caption("Click a quote to check it against the original text.")
        self.click(page.locator("#view-report button.quote").first)
        page.wait_for_selector("#doc-view mark")
        self.pause(1.0)
        self.caption("The exact clause is highlighted. Nothing is shown that cannot be traced.")
        self.pause(3.8)
        self.shot("clause")

        self.caption("Then ask follow-up questions about your document.")
        self.click(page.locator("#tab-ask"))
        self.pause(0.6)
        self.click(page.locator("#chat-input"))
        page.keyboard.type(QUESTION, delay=0 if self.shots else 38)
        self.pause(0.5)
        page.keyboard.press("Enter")
        page.wait_for_selector("#chat-log .msg.assistant:not(.pending)", timeout=120_000)
        self.caption("Answers are streamed and grounded in the document.")
        self.pause(5.0)
        self.shot("chat")

        self.caption("FinePrint: know what you are signing.")
        self.pause(2.5)
        self.let_voice_finish()


def encode(recording: Path, cues: list[tuple[float, Path]], out: Path) -> None:
    """Encode the recording as MP4, mixing each narration clip in at its cue."""
    command = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(recording)]
    picture = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", "-movflags", "+faststart"]
    if not cues:
        subprocess.run([*command, *picture, "-an", str(out)], check=True)
        return
    filters = []
    for number, (at, clip) in enumerate(cues, start=1):
        command += ["-i", str(clip)]
        filters.append(f"[{number}:a]adelay={round(at * 1000)}:all=1[a{number}]")
    inputs = "".join(f"[a{number}]" for number in range(1, len(cues) + 1))
    filters.append(f"{inputs}amix=inputs={len(cues)}:normalize=0[voice]")
    sound = ["-map", "0:v", "-map", "[voice]", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    subprocess.run(
        [*command, "-filter_complex", ";".join(filters), *sound, *picture, str(out)], check=True
    )


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    base = sys.argv[1]
    docs = ROOT / "docs"
    images = docs / "img"
    images.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as scratch, sync_playwright() as playwright:
        voice = Narration(Path(scratch)) if Narration.available() else None
        browser = playwright.chromium.launch(channel="chrome", headless=True)

        # Pass 1: crisp stills at 2x for the README and slides.
        stills = browser.new_context(viewport={"width": 1360, "height": 850}, device_scale_factor=2)
        Demo(stills.new_page(), base, images, voice).run()
        stills.close()

        # Pass 2: the video, with cursor, captions and narration cues.
        size = {"width": 1280, "height": 720}
        video = browser.new_context(viewport=size, record_video_dir=scratch, record_video_size=size)
        video.add_init_script(OVERLAY)
        page = video.new_page()
        Demo(page, base, None, voice).run()
        video.close()  # finalises the file
        browser.close()

        recording = Path(page.video.path())
        if shutil.which("ffmpeg"):
            encode(recording, voice.cues if voice else [], docs / "demo.mp4")
            written = "docs/demo.mp4" + (" (narrated)" if voice else " (silent)")
        else:
            shutil.move(recording, docs / "demo.webm")
            written = "docs/demo.webm (install ffmpeg to get an MP4)"

    print("Wrote", written, "and", ", ".join(sorted(p.name for p in images.glob("*.png"))))


if __name__ == "__main__":
    main()
