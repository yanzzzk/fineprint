"""Record the product demo by driving the real app in Chrome.

    pip install playwright && playwright install ffmpeg
    python tools/record_demo.py https://<service-url>

Writes docs/demo.webm (a captioned walkthrough, about a minute) and the
screenshots used in the README and slides to docs/img/. Nothing is mocked: the
script clicks through whatever instance the URL points at, so the recording
shows the deployed product, including real model latency.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "If I break the lease early, what will it cost me?"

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


class Demo:
    """One walkthrough. With ``shots`` set it saves stills instead of pausing for viewers."""

    def __init__(self, page: Page, base: str, shots: Path | None) -> None:
        self.page, self.base, self.shots = page, base.rstrip("/"), shots

    def pause(self, seconds: float) -> None:
        if not self.shots:
            self.page.wait_for_timeout(int(seconds * 1000))

    def caption(self, text: str) -> None:
        if not self.shots:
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
        page.wait_for_selector("#view-report:not([hidden]) .flag-head", timeout=240_000)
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


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    base = sys.argv[1]
    images = ROOT / "docs" / "img"
    images.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)

        # Pass 1: crisp stills at 2x for the README and slides.
        stills = browser.new_context(viewport={"width": 1360, "height": 850}, device_scale_factor=2)
        Demo(stills.new_page(), base, images).run()
        stills.close()

        # Pass 2: the video, with cursor and captions.
        with tempfile.TemporaryDirectory() as scratch:
            size = {"width": 1280, "height": 720}
            video = browser.new_context(
                viewport=size, record_video_dir=scratch, record_video_size=size
            )
            video.add_init_script(OVERLAY)
            page = video.new_page()
            Demo(page, base, None).run()
            video.close()  # finalises the file
            shutil.move(page.video.path(), ROOT / "docs" / "demo.webm")
        browser.close()

    print("Wrote docs/demo.webm and", ", ".join(sorted(p.name for p in images.glob("*.png"))))


if __name__ == "__main__":
    main()
