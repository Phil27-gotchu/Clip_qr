"""Static mobile and native-Tk accessibility checks; no upload or input injection."""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
MOBILE = ROOT / "mobile"
FAILURES: list[str] = []


class Elements(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.nodes: list[dict[str, str]] = []
        self._button: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = {"tag": tag, "text": "", **{k: v or "" for k, v in attrs}}
        self.nodes.append(node)
        if tag == "button":
            self._button = node

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._button["text"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "button":
            self._button = None


def fail(message: str) -> None:
    raise AssertionError(message)


def mobile_checks() -> None:
    parser = Elements()
    parser.feed((MOBILE / "index.html").read_text(encoding="utf-8"))
    labels = {node.get("for") for node in parser.nodes if node["tag"] == "label"}
    for node in parser.nodes:
        tag, ident = node["tag"], node.get("id", "")
        if tag in {"button", "textarea", "select"} or (
            tag == "input" and node.get("type") not in {"hidden", "file"}
        ):
            named = bool(node.get("aria-label") or node.get("aria-labelledby"))
            named |= bool(ident and ident in labels)
            named |= bool(node.get("title") or node.get("value"))
            named |= bool(node.get("type") == "file" and ident in labels)
            if tag == "button":
                named |= bool(node.get("text", "").strip())
            if not named:
                fail(f"mobile control {ident or tag!r} lacks an accessible name")
    for target in ("status", "batch-status", "review"):
        node = next((n for n in parser.nodes if n.get("id") == target), None)
        if node is None:
            continue
        if not (node.get("aria-live") or node.get("role") == "status"):
            fail(f"mobile update region #{target} has no live/status semantics")
    css = (MOBILE / "style.css").read_text(encoding="utf-8")
    if not re.search(r":focus-visible|:focus\b", css):
        fail("mobile stylesheet has no explicit keyboard-focus styling")
    if not re.search(r"prefers-contrast\s*:\s*more|forced-colors\s*:", css):
        print("UNTESTED: no explicit high/forced-contrast stylesheet override found")
    print(f"PASS: parsed {len(parser.nodes)} mobile HTML elements; labels/live/focus checks")


def windows_fixture_checks() -> None:
    if sys.platform != "win32":
        print("UNTESTED: real Tk traversal requires an interactive Windows desktop")
        return
    sys.path.insert(0, str(ROOT))
    import clipqr_gui

    backend = clipqr_gui.load_clipqr()
    backend.clipboard_payload = Mock(side_effect=AssertionError("clipboard access"))
    backend.windows_lan_choices = Mock(return_value=[])
    widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=True)
    issues: list[str] = []
    try:
        widget._dpi = 96
        widget.ui.refresh(dpi=96)
        for view in ("approve", "scan", "recent"):
            widget._receive_view = view
            widget._receive_items = [{"kind": "text", "value": "Synthetic fixture"}]
            widget._receive_code = "482 716"
            widget._receive_expiry_text = "Synthetic expiry"
            widget._receive_progress = {}
            widget._popup_hidden = False
            widget._display_receive_view()
            widget.deiconify()
            widget.update()
            widgets = []
            def visit(parent, collected):
                for child in parent.winfo_children():
                    collected.append(child)
                    visit(child, collected)
            visit(widget.panel, widgets)
            focusable = [w for w in widgets if w.winfo_viewable() and
                         w.cget("takefocus") not in (0, "0", False)]
            if not focusable:
                issues.append(f"{view}: no focusable control")
                continue
            start = focusable[0]
            chain = []
            current = start
            for _ in range(len(focusable) + 2):
                current = current.tk_focusNext()
                if current == start:
                    break
                chain.append(current)
            reachable = set(chain + [start])
            missing = [str(w) for w in focusable if w not in reachable]
            if missing:
                issues.append(f"{view}: unreachable focus controls {missing}")
            actions = {str(w.cget("text")): w for w in reachable
                       if hasattr(w, "text") and hasattr(w, "invoke")}
            expected = ("Reject", "Connect") if view == "approve" else ()
            for name in expected:
                action = actions.get(name)
                if action is None:
                    issues.append(f"{view}: {name} action is not keyboard reachable")
                    continue
                if not action.bind("<Return>") or not action.bind("<space>"):
                    issues.append(f"{view}: {name} lacks Return/Space bindings")
                activated = []
                action.command = lambda name=name, log=activated: log.append(name)
                action.focus_set()
                widget.update()
                action.event_generate("<Return>")
                widget.update()
                if activated != [name]:
                    issues.append(f"{view}: {name} Return activation failed")
                action.command = lambda: None
            print(f"Tk {view}: {len(reachable)} reachable focusable controls")
            widget.withdraw()
    finally:
        widget.shutdown()
    if issues:
        FAILURES.extend(issues)
        print("ACCESSIBILITY FAILURE: " + "; ".join(issues))
    else:
        print("PASS: Tk synthetic approve/scan/recent focus traversal and button names")


def phone_keyboard_checks() -> None:
    from playwright.sync_api import sync_playwright
    sys.path.insert(0, str(ROOT / "tools"))
    from receive_browser_qa import browser_path

    executable = browser_path()
    if not executable:
        print("UNTESTED: no installed Edge/Chrome for mobile keyboard and target checks")
        return
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, executable_path=executable, args=["--no-sandbox"]
        )
        try:
            page = browser.new_page(viewport={"width": 390, "height": 770}, is_mobile=True)
            responses = {}
            def serve(route):
                name = route.request.url.rsplit("/", 1)[-1]
                files = {"index.html": "text/html", "style.css": "text/css",
                         "app.js": "text/javascript", "hash.js": "text/javascript"}
                if name not in files:
                    route.abort()
                    return
                responses[name] = True
                route.fulfill(path=str(MOBILE / name),
                              content_type=files[name] + "; charset=utf-8")
            page.route("http://accessibility.test/**", serve)
            page.goto("http://accessibility.test/index.html")
            page.wait_for_function(
                "() => [...document.styleSheets].some(s => s.href?.endsWith('/style.css'))"
            )
            if not responses.get("style.css"):
                fail("390px browser check did not load mobile/style.css")
            page.keyboard.press("Tab")
            focused = page.evaluate("""() => {
              const e=document.activeElement, r=e.getBoundingClientRect();
              return {tag:e.tagName,id:e.id,label:e.innerText||e.getAttribute('aria-label'),
                width:r.width,height:r.height};
            }""")
            if focused["tag"] == "BODY":
                fail("390px mobile page: Tab did not focus a control")
            targets = page.locator("button:visible, a:visible, input:visible, textarea:visible")
            small = []
            for index in range(targets.count()):
                target = targets.nth(index)
                rect = target.bounding_box()
                if rect and (rect["width"] < 48 or rect["height"] < 48):
                    small.append(f"{target.get_attribute('id') or target.inner_text()!r}:"
                                 f"{rect['width']:.0f}x{rect['height']:.0f}")
            print(f"Phone 390px: first Tab -> {focused['id'] or focused['label']!r} "
                  f"({focused['width']:.0f}x{focused['height']:.0f}); "
                  f"{len(small)} visible targets below 48px: {small}; CSS loaded")
            print("UNTESTED: interactive receive states need phone.py synthetic handshake; "
                  "this browser check covers the initial screen.")
        finally:
            browser.close()


def main() -> int:
    mobile_checks()
    windows_fixture_checks()
    phone_keyboard_checks()
    if FAILURES:
        raise AssertionError("; ".join(FAILURES))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as error:
        print(f"ACCESSIBILITY FAILURE: {error}", file=sys.stderr)
        raise SystemExit(1) from error
