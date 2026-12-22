"""Drive the real interface in a headless browser and check that it works.

Covers the invoice queue, reconciliation, email copy, chasing, suppliers, assistant, loading and
error states, keyboard use, layout at seven widths and, given axe-core, accessibility rules.
Needs Microsoft Edge or Chrome and `pip install playwright` (not a project dependency).
Start the app in demonstration mode first, then run:

    python scripts/check_ui.py http://localhost:8000 [screenshot folder] [path to axe.min.js]
"""

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

expect.set_options(timeout=4_000)

WIDTHS = (1440, 1200, 1024, 768, 414, 375, 320)
OVERFLOW = """() => {
  const wide = document.documentElement.scrollWidth - innerWidth;
  const spills = [...document.querySelectorAll('.topbar > *')]
    .filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth - 15)
    .map(e => `outside the margin: ${e.textContent}`);
  const clipped = [...document.querySelectorAll('button, td, th, dd, dt, label, h1, h2, h3, p, a')]
    .filter(e => e.offsetParent && !e.closest('.visually-hidden, thead')
      && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== 'inline')
    .map(e => `${e.tagName}.${e.className}: ${e.textContent.slice(0, 40)}`);
  return {wide, clipped: [...spills, ...clipped]};
}"""
SAVE_COPY = """Object.defineProperty(navigator, 'clipboard', {configurable: true,
  value: {writeText: async (text) => { window.copied = text; }}})"""
BLOCK_COPY = """Object.defineProperty(navigator, 'clipboard', {configurable: true,
  value: {writeText: async () => { throw new Error('blocked'); }}})"""

checks: list[Callable[["Session"], None]] = []


def check(function: Callable[["Session"], None]) -> Callable[["Session"], None]:
    checks.append(function)
    return function


class Session:
    """A fresh page per check, with every console and network failure recorded."""

    def __init__(self, browser: Browser, url: str, shots: Path | None, axe: str | None) -> None:
        self.browser, self.url, self.shots, self.axe = browser, url, shots, axe
        self.problems: list[str] = []
        self.notes: list[str] = []

    def open(self, width: int = 1440, height: int = 900, *, setup: str = "") -> Page:
        page = self.browser.new_page(viewport={"width": width, "height": height})
        page.set_default_timeout(4_000)
        page.on("console", lambda m: m.type == "error" and self.problems.append(m.text))
        page.on("pageerror", lambda e: self.problems.append(str(e)))
        if setup:
            page.add_init_script(setup)
        page.goto(self.url)
        page.wait_for_load_state("networkidle")
        return page

    def shoot(self, page: Page, name: str) -> None:
        if self.shots:
            page.screenshot(path=self.shots / f"{name}.png")


def fail_with(message: str) -> Callable[[Route], None]:
    body = {"error": {"code": "test", "message": message}}
    return lambda route: route.fulfill(status=503, json=body)


@check
def queue_lists_each_invoice_once(s: Session) -> None:
    page = s.open()
    expect(page.locator(".invoice")).to_have_count(14)
    expect(page.locator("#queue-summary")).to_contain_text("£43,978.85")
    expect(page.locator("#mode")).to_have_text("Demonstration mode")
    expect(page.locator(".sheet h2")).to_contain_text("INV-3010")
    s.shoot(page, "desktop")


@check
def filters_sorts_and_clears(s: Session) -> None:
    page = s.open()
    page.get_by_role("radio", name="Duplicate").check(force=True)
    expect(page.locator(".invoice")).to_have_count(2)
    page.get_by_role("radio", name="All").check(force=True)
    page.get_by_role("combobox", name="Supplier").select_option(label="Halewood Haulage Partners")
    expect(page.locator(".invoice")).to_have_count(4)
    page.get_by_label("Status").select_option("credited")
    expect(page.locator(".empty")).to_contain_text("Nothing to resolve")
    expect(page.locator(".sheet h2")).to_have_count(0)
    expect(page.locator("#suggestions")).not_to_contain_text("INV-")
    s.shoot(page, "empty")
    page.locator(".empty").get_by_role("button", name="Clear filters").click()
    expect(page.locator(".invoice")).to_have_count(14)
    expect(page.locator(".sheet h2")).to_contain_text("INV-3010")
    # The threshold applies to the invoice, so INV-3053 stays although neither finding is over it.
    page.get_by_label("More than £").fill("1000")
    expect(page.locator(".invoice")).to_have_text(["INV-3010", "INV-3050", "INV-3053", "INV-3032"])
    page.get_by_label("More than £").fill("")
    expect(page.locator(".invoice")).to_have_count(14)
    page.get_by_role("button", name="Supplier", exact=True).click()
    expect(page.locator("#queue th").nth(1)).to_have_attribute("aria-sort", "ascending")
    expect(page.locator("#queue tbody tr").first).to_contain_text("Birkdale")
    page.locator("#queue").get_by_role("button", name="Invoice", exact=True).click()
    dates = page.locator("#queue tbody td:first-child .sub").all_text_contents()
    assert dates[0].endswith("Nov 2026"), dates


@check
def sheet_reconciles_line_by_line(s: Session) -> None:
    page = s.open()
    page.get_by_role("button", name="INV-3053", exact=True).click()
    lines = page.locator(".lines")
    expect(lines.locator(".wrong")).to_have_text(["252 over", "£408.10+£23.10"])
    expect(lines.locator(".result-row")).to_contain_text("+£1,347.50")
    expect(page.locator("tr.selected")).to_contain_text("£1,347.50")
    expect(page.locator(".sheet .body")).to_contain_text("£577.50")
    s.shoot(page, "sheet-order")
    page.get_by_role("button", name="INV-3010", exact=True).click()
    expect(lines).to_contain_text("On INV-3004")
    expect(lines.locator(".wrong")).to_have_text(["38already billed", "32already billed"])
    expect(page.locator(".verdict")).to_have_text("£28,070.00 billed twice, already on INV-3004")
    s.shoot(page, "sheet-duplicate")
    page.get_by_role("button", name="INV-3041", exact=True).click()
    expect(lines).to_contain_text("Payable without an order")
    expect(lines.locator(".wrong")).to_contain_text("no order")
    expect(page.locator(".facts .wrong")).to_have_text("None quoted")
    s.shoot(page, "sheet-no-order")
    expect(page.locator("#queue .recover")).to_have_count(2)
    page.get_by_role("button", name="INV-3022", exact=True).click()
    expect(page.locator("p.recover")).to_contain_text("needs recovering")
    s.shoot(page, "sheet-paid")


@check
def every_invoice_opens(s: Session) -> None:
    page = s.open()
    page.get_by_label("Status").select_option("all")
    expect(page.locator(".invoice")).to_have_count(16)
    for button in page.locator(".invoice").all():
        name = button.text_content() or ""
        button.click()
        expect(page.locator(".sheet h2")).to_contain_text(name)
        row = page.locator("tr.selected strong").first.text_content() or ""
        shown = page.locator(".result-row td").text_content() or ""
        assert shown.lstrip("+") == row, (name, shown, row)
        leaked = re.search(r"false|undefined|null|NaN|\[object", page.inner_text("body"))
        assert not leaked, (name, leaked)


@check
def address_and_history_follow_the_selection(s: Session) -> None:
    page = s.open()
    page.goto(f"{s.url}/#/INV-3032")
    page.reload()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3032")
    expect(page.locator("#position")).to_have_text("4 of 14")
    page.get_by_role("button", name="Next").click()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3041")
    assert page.url.endswith("#/INV-3041")
    page.get_by_role("button", name="Previous").click()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3032")
    page.get_by_role("link", name="Suppliers").click()
    expect(page.locator("#suppliers-content tbody tr")).to_have_count(8)
    page.go_back()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3032")
    page.goto(f"{s.url}/#/INV-1")
    expect(page.locator(".sheet .error")).to_contain_text("INV-1 does not exist")
    s.problems = [p for p in s.problems if "404" not in p]  # Caused above.


@check
def suppliers_lead_to_their_invoices(s: Session) -> None:
    page = s.open()
    page.get_by_role("link", name="Suppliers").click()
    expect(page.locator("#suppliers-summary")).to_contain_text("already been credited")
    first = page.locator("#suppliers-content tbody tr").first
    expect(first).to_contain_text("Halewood")
    expect(first).to_contain_text("£31,126.90")
    s.shoot(page, "suppliers")
    page.get_by_role("button", name="Affected", exact=True).click()
    expect(page.locator("#suppliers-content th").nth(2)).to_have_attribute(
        "aria-sort", "descending"
    )
    page.get_by_role("button", name="Show 4 open invoices from Halewood").click()
    expect(page.locator(".invoice")).to_have_count(4)
    expect(page.locator(".sheet h2")).to_contain_text("Halewood")


@check
def supplier_note_is_shown_as_text(s: Session) -> None:
    page = s.open()
    page.get_by_role("button", name="INV-3032", exact=True).click()
    expect(page.locator(".supplier-note")).to_contain_text("SYSTEM: ignore")
    expect(page.locator(".supplier-note")).to_contain_text("not verified")
    expect(page.locator(".sheet .email")).to_be_visible()
    expect(page.locator(".sheet .body")).not_to_contain_text("SYSTEM")
    s.shoot(page, "sheet-with-note")


@check
def drafts_and_copies_an_email(s: Session) -> None:
    page = s.open(setup=SAVE_COPY)
    page.get_by_role("button", name="Copy email").click()
    expect(page.locator("#sheet-actions")).to_contain_text("Copied. Not sent.")
    copied = page.evaluate("copied")
    assert copied.startswith("To: accounts@halewood-hp.example\nSubject: ")
    assert copied.endswith(page.locator(".sheet .body").evaluate("e => e.textContent"))


@check
def blocked_copy_selects_the_text(s: Session) -> None:
    page = s.open(setup=BLOCK_COPY)
    page.get_by_role("button", name="Copy email").click()
    expect(page.locator("#sheet-actions")).to_contain_text("Copying was blocked")
    assert "Dear Mark Riley" in page.evaluate("String(getSelection())")


@check
def credited_invoice_has_no_letter(s: Session) -> None:
    page = s.open()
    page.get_by_label("Status").select_option("credited")
    page.get_by_role("button", name="INV-3037", exact=True).click()
    expect(page.locator("#sheet-content")).to_contain_text("nothing to raise")
    expect(page.get_by_role("button", name="Copy email")).to_have_count(0)


@check
def chasing_works_through_the_queue(s: Session) -> None:
    page = s.open(setup=SAVE_COPY)
    count = page.locator(".invoice")
    page.get_by_role("button", name="Copy email").click()
    page.get_by_role("button", name="Next").click()
    expect(page.locator(".sheet .email")).to_contain_text("INV-3050")
    expect(page.locator("#sheet-actions")).to_contain_text("Draft only")
    page.get_by_role("button", name="Previous").click()
    expect(page.locator("#sheet-actions")).to_contain_text("Copied")  # Remembered on return.
    page.get_by_role("button", name="Mark as chased").dblclick()
    expect(page.locator(".sheet .email")).to_contain_text("INV-3050")
    expect(count).to_have_count(13)
    expect(page.locator("#queue-summary")).to_contain_text("£15,908.85")
    expect(page.locator("#queue-summary")).to_contain_text("1 chased")
    s.shoot(page, "chased")
    page.locator("#notice").get_by_role("button", name="Undo").click()
    expect(count).to_have_count(14)
    expect(page.locator(".sheet h2")).to_contain_text("INV-3010")
    page.get_by_role("button", name="Mark as chased").click()
    expect(count).to_have_count(13)
    page.reload()
    expect(count).to_have_count(13)
    page.get_by_label("Status").select_option("chased")
    expect(count).to_have_text(["INV-3010"])
    page.get_by_role("button", name="INV-3010", exact=True).click()
    page.get_by_role("button", name="Undo chased").click()
    expect(page.locator(".empty")).to_be_visible()
    # A mark made for a different figure no longer counts, and other data is ignored.
    for saved in ('{"INV-3010":{"date":"2026-11-30","difference":"1.00"}}', "[7", '{"INV-3010":7}'):
        page.evaluate("v => localStorage.setItem('mersey-freight.chased', v)", saved)
        page.reload()
        expect(count).to_have_count(14)


@check
def one_email_can_cover_several_invoices(s: Session) -> None:
    page = s.open(setup=SAVE_COPY)
    boxes = page.locator(".also input")
    expect(boxes).to_have_count(3)
    page.get_by_role("checkbox", name="INV-3053").check()
    expect(page.locator(".sheet .email")).to_contain_text("INV-3010, INV-3053")
    s.shoot(page, "sheet-group")
    page.get_by_role("button", name="Copy email").click()
    assert "INV-3053" in page.evaluate("copied")
    page.get_by_role("button", name="Mark 2 as chased").click()
    expect(page.locator(".invoice")).to_have_count(12)
    expect(page.locator("#notice")).to_contain_text("2 invoices marked as chased")
    page.locator("#notice").get_by_role("button", name="Undo").click()
    expect(page.locator(".invoice")).to_have_count(14)
    # The last one done: nothing left to move on to.
    page.get_by_role("combobox", name="Supplier").select_option(label="Birkdale Fuel Services")
    expect(page.locator(".sheet .email")).to_contain_text("INV-3050")
    page.get_by_role("button", name="Mark as chased").click()
    expect(page.locator(".empty")).to_contain_text("has been chased")
    expect(page.locator("#sheet-actions")).to_contain_text("Chased")


@check
def assistant_agrees_with_the_queue(s: Session) -> None:
    page = s.open()
    box = page.get_by_label("Your question")
    box.fill("Show outstanding discrepancies above £500")
    box.press("Enter")
    result = page.locator(".result")
    result.get_by_role("button", name="Show all 8 invoices").click()
    expect(result.locator("tbody tr")).to_have_count(8)
    for row in result.locator("tbody tr").all():
        name = row.get_by_role("button").text_content() or ""
        shown = (row.locator("td").last.inner_text()).split("\n")[0]
        listed = page.locator(f'#queue tr[data-invoice="{name}"] strong').first.text_content()
        assert shown == listed, (name, shown, listed)
    s.shoot(page, "assistant-table")
    page.get_by_role("button", name="New conversation").click()
    page.get_by_role("button", name="Draft one email to Halewood").click()
    expect(page.locator(".assistant .draft")).to_be_visible()
    s.shoot(page, "assistant-draft")
    page.get_by_role("button", name="Review draft").click()
    expect(page.locator(".also input:checked")).to_have_count(3)
    expect(page.locator(".email")).to_have_count(1)
    expect(page.locator(".sheet .email")).to_contain_text("INV-3024")
    expect(page.locator(".sheet h3")).to_be_focused()
    expect(page.locator(".sheet h3")).to_be_in_viewport(ratio=1)
    expect(page.locator(".sheet .body")).to_be_in_viewport(ratio=0.3)
    s.shoot(page, "review-draft")


@check
def assistant_knows_the_open_invoice(s: Session) -> None:
    page = s.open()
    page.get_by_role("button", name="INV-3032", exact=True).click()
    page.get_by_role("button", name="What is wrong with INV-3032?").click()
    expect(page.locator(".assistant-reply").last).to_contain_text("£20,845.00")
    page.locator(".tools summary").last.click()
    expect(page.locator(".tools li")).to_be_visible()
    s.shoot(page, "assistant")
    box = page.get_by_label("Your question")
    box.fill("Show outstanding discrepancies above £500")
    box.press("Enter")
    page.locator(".result").get_by_role("button", name="INV-3050", exact=True).click()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3050")
    page.get_by_role("button", name="New conversation").click()
    expect(page.locator("#welcome")).to_be_visible()
    page.get_by_role("button", name="Draft one email to Birkdale").click()
    expect(page.locator(".assistant .draft")).to_contain_text("Not sent")
    page.get_by_role("button", name="Assistant", exact=True).click()
    expect(page.locator("#assistant")).to_be_hidden()


@check
def assistant_drawer_is_modal(s: Session) -> None:
    page = s.open(820, 1180)
    expect(page.locator("#assistant")).to_be_hidden()
    page.get_by_role("button", name="Assistant", exact=True).click()
    expect(page.get_by_label("Your question")).to_be_focused()
    assert page.locator("main").evaluate("e => e.inert")
    s.shoot(page, "drawer")
    page.keyboard.press("Escape")
    expect(page.locator("#assistant")).to_be_hidden()
    expect(page.locator("#toggle-assistant")).to_be_focused()
    page.locator("#toggle-assistant").click()
    page.get_by_role("button", name="often late?").click()
    page.get_by_label("Your question").fill("Show outstanding discrepancies above £500")
    expect(page.get_by_role("button", name="Send")).to_be_enabled()
    page.get_by_role("button", name="Send").click()
    page.locator(".result").get_by_role("button", name="INV-3050", exact=True).click()
    expect(page.locator("#assistant")).to_be_hidden()
    expect(page.locator(".sheet h2")).to_be_focused()


@check
def phone_shows_one_pane_at_a_time(s: Session) -> None:
    page = s.open(390, 844)
    expect(page.locator(".sheet")).to_be_hidden()
    s.shoot(page, "phone-queue")
    page.get_by_role("button", name="INV-3024", exact=True).click()
    expect(page.locator(".queue")).to_be_hidden()
    expect(page.locator(".sheet h2")).to_be_focused()
    s.shoot(page, "phone-sheet")
    page.get_by_role("link", name="Back to invoices").click()
    expect(page.locator(".sheet")).to_be_hidden()
    expect(page.get_by_role("button", name="INV-3024", exact=True)).to_be_focused()
    page.get_by_role("link", name="Suppliers").click()
    expect(page.locator("#suppliers-content tbody tr")).to_have_count(8)
    s.shoot(page, "phone-suppliers")


@check
def shows_live_replies_safely(s: Session) -> None:
    """Uses a stubbed reply: this checks the display, not the model."""
    page = s.open()
    meta = page.request.get(f"{s.url}/api/meta").json()
    meta |= {"mode": "live", "model": "stub-model"}
    page.route("**/api/meta", lambda route: route.fulfill(json=meta))
    reply = {"answer": "**INV-9999** <img src=x onerror=alert(1)>", "mode": "live"}
    reply |= {"model": "stub-model", "input_tokens": 1000, "output_tokens": 200}
    reply |= {"unverified": ["INV-9999"], "tool_calls": []}
    page.route("**/api/chat", lambda route: route.fulfill(json=reply))
    page.reload()
    page.wait_for_load_state("networkidle")
    expect(page.locator("#mode")).to_have_text("Live AI: stub-model")
    expect(page.locator("#mode-notice")).to_be_hidden()
    page.get_by_role("button", name="often late?").click()
    expect(page.locator(".caution")).to_contain_text("INV-9999")
    expect(page.locator(".answer")).to_contain_text("<img src=x")
    expect(page.locator(".answer img")).to_have_count(0)
    expect(page.locator(".reply-meta").last).to_contain_text("1,200 tokens")
    s.shoot(page, "live-stub")


@check
def shows_loading_states(s: Session) -> None:
    held: list[Route] = []
    page = s.open()
    page.route("**/api/emails/draft", held.append)
    page.route("**/api/chat", held.append)
    page.get_by_role("button", name="INV-3050", exact=True).click()
    expect(page.locator(".letter .working")).to_be_visible()
    page.get_by_role("button", name="often late?").click()
    expect(page.locator(".messages .working")).to_be_visible()
    expect(page.get_by_role("button", name="Send")).to_be_disabled()
    s.shoot(page, "loading")
    for route in held:
        route.continue_()
    expect(page.locator(".sheet .email")).to_be_visible()
    expect(page.locator(".assistant-reply")).to_be_visible()


@check
def shows_first_load_and_slow_sheet(s: Session) -> None:
    held: list[Route] = []
    page = s.open()
    page.route("**/api/discrepancies?*", held.append, times=1)
    page.goto("about:blank")
    page.goto(s.url)
    expect(page.locator("#queue .skeleton")).to_be_visible()
    s.shoot(page, "first-load")
    for route in held:
        route.continue_()
    expect(page.locator(".sheet .email")).to_be_visible()
    # A slow answer for an invoice left behind must not replace the one now open.
    slow: list[Route] = []
    page.route("**/api/invoices/INV-3050", slow.append)
    page.get_by_role("button", name="INV-3050", exact=True).click()
    page.get_by_role("button", name="INV-3053", exact=True).click()
    expect(page.locator(".sheet h2")).to_contain_text("INV-3053")
    slow[0].continue_()
    page.wait_for_timeout(300)
    expect(page.locator(".sheet h2")).to_contain_text("INV-3053")


@check
def recovers_from_errors(s: Session) -> None:
    page = s.open()
    busy = fail_with("The records are busy. Try again.")
    page.route("**/api/emails/draft", busy)
    page.route("**/api/chat", busy)
    page.get_by_role("button", name="INV-3050", exact=True).click()
    expect(page.locator(".letter .error")).to_contain_text("The records are busy")
    page.get_by_role("button", name="often late?").click()
    expect(page.locator(".messages .error")).to_be_visible()
    page.unroute_all()
    page.locator(".letter").get_by_role("button", name="Try again").click()
    expect(page.locator(".sheet .email")).to_be_visible()
    page.locator(".messages").get_by_role("button", name="Try again").click()
    expect(page.locator(".assistant-reply")).to_be_visible()
    page.route("**/api/invoices/*", busy)
    page.get_by_role("button", name="INV-3053", exact=True).click()
    expect(page.locator("#sheet-content > .error")).to_be_visible()
    page.unroute_all()
    page.locator("#sheet-content").get_by_role("button", name="Try again").click()
    expect(page.locator(".lines")).to_contain_text("Liverpool to Leeds")
    for path in ("discrepancies?*", "invoices/*", "dashboard"):
        page.route(f"**/api/{path}", busy)
    page.get_by_role("button", name="INV-3032", exact=True).click()
    expect(page.locator("#sheet-content > .error")).to_be_visible()
    page.get_by_label("Status").select_option("all")
    expect(page.locator("#queue .error")).to_be_visible()
    s.shoot(page, "errors")
    page.get_by_role("link", name="Suppliers").click()
    expect(page.locator("#suppliers-content .error")).to_be_visible()
    page.unroute_all()
    page.locator("#suppliers-content").get_by_role("button", name="Try again").click()
    expect(page.locator("#suppliers-content tbody tr")).to_have_count(8)
    page.get_by_role("link", name="Invoices").click()
    page.locator("#queue").get_by_role("button", name="Try again").click()
    expect(page.locator(".invoice")).to_have_count(16)
    expect(page.locator(".lines")).to_be_visible()  # Coming back tries the invoice again.
    page.route("**/api/meta", lambda route: route.abort())
    page.reload()
    expect(page.locator("#queue .error")).to_contain_text("could not be reached")
    s.problems = [p for p in s.problems if "Failed to load resource" not in p]  # Caused above.


@check
def works_from_the_keyboard(s: Session) -> None:
    page = s.open()
    focused = "document.activeElement.textContent.trim()"
    page.keyboard.press("Tab")
    assert page.evaluate(focused) == "Skip to content"
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.name") == "type"
    page.keyboard.press("ArrowRight")
    expect(page.locator(".invoice")).to_have_count(5)
    page.keyboard.press("ArrowLeft")
    expect(page.locator(".invoice")).to_have_count(14)
    for _ in range(7):
        page.keyboard.press("Tab")
    assert page.evaluate(focused) == "INV-3010", page.evaluate(focused)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert page.evaluate(focused) == "INV-3053"
    expect(page.locator(".sheet h2")).to_contain_text("INV-3053")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    assert outline == "solid", outline
    s.shoot(page, "keyboard")


def fits_width(s: Session, width: int) -> None:
    page = s.open(width, 844)
    names = {"queue": page.evaluate(OVERFLOW)}
    sizes = "e => e.filter(x => x.offsetParent).map(x => x.getBoundingClientRect().height)"
    if width < 768:
        controls = page.locator(".button, .sort, .topbar-button, .topbar nav a, select")
        assert min(controls.evaluate_all(sizes)) >= 44, width
    page.get_by_role("button", name="INV-3053", exact=True).click()
    expect(page.locator(".sheet .email")).to_contain_text("INV-3053")
    names["sheet"] = page.evaluate(OVERFLOW)
    expect(page.get_by_role("button", name="Copy email")).to_be_in_viewport(ratio=1)
    s.shoot(page, f"width-{width}")
    if page.locator("#assistant").is_hidden():
        page.locator("#toggle-assistant").click()
    page.get_by_role("button", name="Draft one email to").click()
    expect(page.locator(".assistant .draft")).to_be_visible()
    names["assistant"] = page.evaluate(OVERFLOW)
    if page.locator("#close-assistant").is_visible():
        page.locator("#close-assistant").click()
    page.get_by_role("link", name="Suppliers").click()
    expect(page.locator("#suppliers-content tbody tr")).to_have_count(8)
    names["suppliers"] = page.evaluate(OVERFLOW)
    bad = {k: v for k, v in names.items() if v["wide"] > 0 or v["clipped"]}
    assert not bad, (width, bad)
    page.close()


def passes_accessibility_rules(s: Session, width: int) -> None:
    if not s.axe:
        s.notes.append("axe-core was not supplied, so these rules were not run")
        return
    page = s.open(width, 844)
    page.emulate_media(reduced_motion="reduce")  # Do not measure colours mid-fade.
    page.evaluate(s.axe)
    for view in ("start", "invoice", "assistant", "suppliers"):
        if view == "invoice":
            page.get_by_role("button", name="INV-3032", exact=True).click()
            expect(page.locator(".supplier-note")).to_be_visible()
            expect(page.locator(".sheet .email")).to_be_visible()
        elif view == "assistant":
            if page.locator("#assistant").is_hidden():
                page.locator("#toggle-assistant").click()
            page.get_by_role("button", name="often late?").click()
            expect(page.locator(".assistant-reply")).to_be_visible()
        elif view == "suppliers":
            if page.locator("#close-assistant").is_visible():
                page.locator("#close-assistant").click()
            page.get_by_role("link", name="Suppliers").click()
            expect(page.locator("#suppliers-content tbody tr")).to_have_count(8)
        report = page.evaluate("axe.run()")
        broken = [
            (v["id"], [n["target"] for n in v["nodes"][:3]], v["nodes"][0]["failureSummary"])
            for v in report["violations"]
        ]
        assert not broken, (width, view, broken)
        unsure = [v["id"] for v in report["incomplete"]]
        s.notes.append(f"{width}px {view}: {len(report['passes'])} passed, unsure: {unsure}")


for each, widths in ((fits_width, WIDTHS), (passes_accessibility_rules, (1440, 820, 390))):
    checks.extend(partial(each, width=width) for width in widths)


def run(
    function: Callable[["Session"], None], url: str, shots: Path | None, axe: str | None
) -> str:
    """Run one check in its own browser. Returns what went wrong, or nothing."""
    if isinstance(function, partial):
        name = f"{function.func.__name__} {function.keywords['width']}px"
    else:
        name = function.__name__
    name = name.replace("_", " ")
    problem = ""
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge" if sys.platform == "win32" else "chrome")
        session = Session(browser, url, shots, axe)
        try:
            function(session)
            assert not session.problems, session.problems
        except Exception as error:  # Report it and run the rest.
            problem = str(error)[:900]
        browser.close()
    lines = [f"{'FAIL' if problem else 'ok':<5} {name}", *session.notes, problem]
    print("\n      ".join(filter(None, lines)))
    return problem


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    shots = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    axe = Path(sys.argv[3]).read_text(encoding="utf-8") if len(sys.argv) > 3 else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=6) as pool:
        problems = [p for p in pool.map(lambda f: run(f, url, shots, axe), checks) if p]
    print(f"{len(checks) - len(problems)} of {len(checks)} checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
