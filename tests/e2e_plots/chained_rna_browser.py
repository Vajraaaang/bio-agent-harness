"""Drive the live, authenticated Studio UI. Input is a temporary fixture on stdin."""

from __future__ import annotations

import json
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def check_traces(name, chart):
    data = chart["data"]
    assert data and all(
        trace.get("x") or trace.get("y") or trace.get("z") for trace in data
    ), name
    types = {t["type"] for t in data}
    if name in {"counts", "retention", "composition"}:
        assert types == {"bar"}
        if name in {"composition", "retention"}:
            assert (
                chart["barmode"] == {"composition": "stack", "retention": "group"}[name]
            )
            assert len(data) == 2
    elif name == "heat":
        assert types == {"heatmap"} and len(data[0]["z"]) == 3
        assert all(len(row) == 3 for row in data[0]["z"])
    elif name == "box":
        assert types == {"box"} and len(data[0]["median"]) == 3
    elif name == "violin":
        assert any(t.get("fill") == "toself" for t in data)
    elif name == "dot":
        assert types == {"scatter"} and len(data) == 1
        assert len(set(data[0]["marker"]["size"])) >= 2
        assert len(set(data[0]["marker"]["color"])) >= 2
    elif name in {"stages", "numeric"}:
        assert types == {"scatter"} and len(data) == 3
        assert all(t["error_y"]["visible"] and "lines" in t["mode"] for t in data)
        assert all(
            t["x"] == (["early", "middle", "late"] if name == "stages" else [0, 0.5, 1])
            for t in data
        )
    elif name == "interval":
        assert types == {"scatter"} and data[0]["error_x"]["visible"]
    elif name == "discrete":
        assert types == {"scatter"} and {t["name"] for t in data} == {
            "motor",
            "precursor",
        }
    else:
        assert name == "continuous", name
        assert types == {"scattergl"} and len(set(data[0]["marker"]["color"])) >= 2
    # Confirm that Plotly recognized the declared trace family.
    assert set(chart["fullTypes"]) == types, name


def check_layout(context, fixture, theme, width, errors):
    page = context.new_page()
    try:
        page.set_viewport_size({"width": width, "height": 900})
        page.emulate_media(color_scheme=theme)
        origin, sid, expected = fixture["origin"], fixture["sid"], fixture["figures"]
        page.goto(
            f"{origin}/?session_id={sid}&view=figures#studio-theme={theme}",
            wait_until="networkidle",
        )
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        gallery = page.locator("#studio-session-content")
        frames = gallery.locator("iframe.studio-plotly-frame")
        expect(frames).to_have_count(len(expected), timeout=30_000)
        for title, output in expected.items():
            card = gallery.locator(".studio-table-card").filter(
                has=page.get_by_role("heading", name=title, exact=True)
            )
            frame = card.locator("iframe.studio-plotly-frame")
            expect(frame).to_have_attribute("data-state", "ready", timeout=30_000)
            assert f"theme={theme}" in frame.get_attribute("src")
            plot = frame.content_frame.locator(".js-plotly-plot")
            expect(plot).to_be_visible()
            assert 0 < plot.bounding_box()["width"] <= width
            chart = plot.evaluate("""el => ({
                data: el.data, fullTypes: el._fullData.map(t => t.type),
                barmode: el.layout.barmode
            })""")
            check_traces(output["name"], chart)
            png_path = "**/" + output["sha256"] + ".png"
            with page.expect_response(png_path) as png:
                card.locator("summary").filter(
                    has_text="Host-rendered figure (PNG)"
                ).click()
            img = card.locator("img.studio-retained-figure")
            expect(img).to_be_visible()
            assert png.value.ok
            assert int(png.value.headers["content-length"]) == output["bytes"]
            pixels = img.evaluate("""async el => {
                await el.decode();
                const w = el.naturalWidth, h = el.naturalHeight;
                if (!w || !h) throw Error("PNG has no intrinsic dimensions");
                const canvas = new OffscreenCanvas(w, 12);
                const ctx = canvas.getContext("2d", {willReadFrequently: true});
                for (let i = 1; i <= 12; i++) {
                    const y = Math.floor(h * i / 13);
                    ctx.drawImage(el, 0, y, w, 1, 0, i - 1, w, 1);
                }
                const rows = ctx.getImageData(0, 0, w, 12).data;
                const hash = await crypto.subtle.digest("SHA-256", rows);
                const hex = b => b.toString(16).padStart(2, "0");
                return Array.from(new Uint8Array(hash), hex).join("");
            }""")
            assert pixels == output["pixel_digest"], title
        assert gallery.locator("img.studio-retained-figure").count() == len(expected)
        for frame in page.frames:
            assert frame.evaluate("window.__studioCspViolations || []") == []
        page.wait_for_load_state("networkidle")
        assert not errors, ("before closing the view", errors)
    finally:
        page.close()


def run(fixture):
    origin = fixture["origin"]
    assert urlsplit(origin).hostname == "127.0.0.1"
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=[
                "--enable-webgl",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ],
        )
        try:
            ctx = browser.new_context()
            # Establish the real HttpOnly cookie and worker before opening any figure
            # views. Studio intentionally responds 401 with the sign-in form.
            login = ctx.new_page()
            challenge = login.goto(origin, wait_until="networkidle")
            assert challenge.status == 401
            login.get_by_label("Workspace token").fill(fixture["token"])
            with login.expect_navigation(wait_until="networkidle"):
                login.get_by_role("button", name="Connect").click()
            expect(login.locator("#app")).to_be_visible()
            assert login.evaluate("!!navigator.serviceWorker.controller")
            login.close()

            def request(request):
                target = urlsplit(request.url)
                if target.scheme in {"http", "https", "ws", "wss"} and (
                    target.scheme != "http" or target.netloc != urlsplit(origin).netloc
                ):
                    errors.append(f"External request to {target.netloc}")

            ctx.on("request", request)
            ctx.on(
                "response",
                lambda r: errors.append(f"HTTP {r.status} {r.url}")
                if r.status >= 400
                else None,
            )
            ctx.on(
                "console",
                lambda msg: errors.append(msg.text) if msg.type == "error" else None,
            )
            ctx.on("weberror", lambda error: errors.append(str(error.error)))

            def failed(req):
                response = req.response()
                errors.append(
                    (
                        req.url,
                        req.failure,
                        "worker" if req.service_worker else "page",
                        req.resource_type,
                        response.status if response else None,
                        response.from_service_worker if response else None,
                    )
                )

            ctx.on("requestfailed", failed)
            ctx.add_init_script("""window.__studioCspViolations = [];
                document.addEventListener("securitypolicyviolation", e =>
                    window.__studioCspViolations.push(e.effectiveDirective));""")
            for theme in ("light", "dark"):
                for width in (1440, 390):
                    try:
                        check_layout(ctx, fixture, theme, width, errors)
                    except Exception as exc:
                        raise AssertionError(
                            f"{theme}/{width} browser errors: {errors}"
                        ) from exc
                    assert not errors, (theme, width, errors)

            private = fixture["private"]
            page = ctx.new_page()
            page.goto(
                f"{origin}/?session_id={private['session_id']}&view=workflows",
                wait_until="networkidle",
            )
            expect(page.locator("#workspace-title")).to_have_text(
                "Offline sentinel exploration"
            )

            def get(path):
                return page.evaluate(
                    """async path => {
                    const r = await fetch(path);
                    if (!r.ok) throw Error('HTTP ' + r.status);
                    return r.json();
                }""",
                    path,
                )

            assert get("/api/config")["offline_only"] is True
            for identity in [private, fixture["confirmatory"]]:
                view = get(f"/api/scientific/adaptive/{identity['session_id']}")[
                    "control_plane"
                ]
                assert view["private"] is (identity == private)
                held = next(
                    p for p in view["plans"] if p["plan_id"] == identity["plan_id"]
                )
                assert held["approval_required"] and not held["approved"]
                if identity != private:
                    assert (
                        held["blocker"] == "outcome_blind_critic_required"
                        and not held["can_run"]
                    )
            assert not errors, errors
            ctx.close()
        finally:
            browser.close()
    return {"layouts": 4, "figures_per_layout": len(fixture["figures"])}


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin))))
