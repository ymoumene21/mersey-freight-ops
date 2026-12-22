"""Record docs/walkthrough.mp4 and docs/screenshot.png from a running instance.

Silent, with captions, about two minutes. Needs ffmpeg, Microsoft Edge or Chrome, and
`pip install playwright` (not a project dependency). Start the app first, then run:

    python scripts/record_walkthrough.py http://localhost:8000 [msedge|chrome]
"""

import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

DOCS = Path(__file__).resolve().parent.parent / "docs"
SIZE = {"width": 1440, "height": 810}

CAPTION = """text => {
  let bar = document.getElementById('caption');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'caption';
    Object.assign(bar.style, {position: 'fixed', left: '0', right: '0', bottom: '0', zIndex: '99',
      padding: '16px 48px', background: '#14294a', color: '#fff', fontSize: '22px',
      lineHeight: '1.4', textAlign: 'center'});
    document.body.append(bar);
    document.body.style.height = 'calc(100vh - 63px)';
  }
  bar.textContent = text;
}"""


class Recorder:
    def __init__(self, page: Page, folder: Path) -> None:
        self.page, self.folder = page, folder
        self.frames: list[tuple[Path, float]] = []

    def hold(self, seconds: float, caption: str | None = None) -> None:
        if caption:
            self.page.evaluate(CAPTION, caption)
        frame = self.folder / f"{len(self.frames):04}.png"
        self.page.screenshot(path=frame)
        self.frames.append((frame, seconds))

    def type_question(self, question: str) -> None:
        box = self.page.get_by_label("Your question")
        for end in range(4, len(question) + 4, 4):
            box.fill(question[:end])
            self.hold(0.12)
        box.press("Enter")
        self.page.locator(".working").wait_for(state="detached")
        self.page.wait_for_timeout(150)

    def write(self, target: Path) -> None:
        listing = self.folder / "frames.txt"
        lines = [f"file '{f.as_posix()}'\nduration {s}" for f, s in self.frames]
        listing.write_text("\n".join([*lines, f"file '{self.frames[-1][0].as_posix()}'"]))
        command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0"]
        command += ["-i", str(listing), "-vf", "fps=15,format=yuv420p"]
        command += ["-c:v", "libx264", "-crf", "20", "-movflags", "+faststart", str(target)]
        subprocess.run(command, check=True)  # noqa: S603


def walkthrough(page: Page, rec: Recorder) -> None:
    page.wait_for_selector(".invoice")
    page.wait_for_load_state("networkidle")
    page.screenshot(path=DOCS / "screenshot.png")
    live = page.locator("#mode.live").count() > 0
    path = (
        "live AI mode"
        if live
        else "demonstration mode: keyword rules pick the tools, no AI model is running"
    )
    rec.hold(9, f"Mersey Freight AI Ops Assistant. Fictional data. Recorded in {path}.")
    rec.hold(
        12,
        "It matches every supplier invoice to its purchase order. "
        "£43,978.85 is affected on 14 open invoices.",
    )

    page.get_by_role("button", name="INV-3053", exact=True).click()
    page.wait_for_timeout(600)
    rec.hold(
        10, "Each line is set against the order. Here the quantity and the price are both wrong."
    )
    page.get_by_role("button", name="INV-3032", exact=True).click()
    page.locator(".supplier-note").wait_for()
    page.wait_for_timeout(600)
    rec.hold(
        12,
        "The email is ready under the evidence. "
        "This supplier's note gives orders, but notes are only data.",
    )

    page.get_by_role("button", name="Mark as chased").click()
    page.locator(".sheet h2", has_text="INV-3041").wait_for()
    page.wait_for_timeout(600)
    rec.hold(8, "Once an invoice is marked as chased, it leaves the list and the next one opens.")
    page.locator("#notice").get_by_role("button", name="Undo").click()
    page.locator(".sheet h2", has_text="INV-3032").wait_for()
    page.wait_for_timeout(600)

    rec.type_question("Which supplier is late most often?")
    rec.hold(12, "The answer comes from a tool call, with the supporting figures and definition.")
    page.locator(".tools summary").last.click()
    page.locator(".tools").last.scroll_into_view_if_needed()
    rec.hold(9, "Every reply lists the tools used, their exact inputs and the time taken.")

    rec.type_question("Draft an email to the supplier with the most mismatched invoices")
    rec.hold(13, "One request, three tools: rank suppliers, list discrepancies, draft the email.")
    page.get_by_role("button", name="Review draft").click()
    page.locator(".also input:checked").first.wait_for()
    page.locator(".sheet .email").wait_for()
    page.wait_for_timeout(600)
    rec.hold(
        12, "The wording and figures come from verified records. It is a draft and is never sent."
    )

    page.get_by_role("link", name="Suppliers").click()
    page.wait_for_selector("#suppliers-content tbody tr")
    rec.hold(9, "Late means after the promised date, so anyone can check the numbers.")
    page.get_by_role("link", name="Invoices").click()
    page.wait_for_timeout(300)
    rec.hold(
        12,
        "The matching rules are plain, tested Python. "
        "The model chooses tools and never does the sums.",
    )


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    channel = sys.argv[2] if len(sys.argv) > 2 else "msedge"
    with sync_playwright() as p, tempfile.TemporaryDirectory() as folder:
        browser = p.chromium.launch(channel=channel)
        page = browser.new_page(viewport=SIZE)
        page.goto(url)
        recorder = Recorder(page, Path(folder))
        walkthrough(page, recorder)
        browser.close()
        recorder.write(DOCS / "walkthrough.mp4")


if __name__ == "__main__":
    main()
