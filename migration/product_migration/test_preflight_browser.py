"""Actual headless browser acceptance using fictional product records only."""
import json
import tempfile
from pathlib import Path
import pandas as pd
from playwright.sync_api import sync_playwright, expect
from preflight import scan, render_report
from test_v71_preflight import fixtures


def main():
    tabs, catalog, item = fixtures()
    records = pd.DataFrame([
        item(1),
        item(2, "Missing", "9"),
        item(3, "Missing", "9"),
        item(4, "Excluded Vendor", "10", qty="0"),
    ])
    data = scan(records, tabs, catalog, verified_live=True)
    data.update(source_hash="synthetic-source-hash", workbook_hash="synthetic-workbook-hash",
                source_time="2026-12-03T00:00:00Z", report_time="2026-12-03T00:01:00Z")
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        path = Path(folder) / "report.html"
        render_report(data, path)
        browser = pw.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(path.as_uri())
        expect(page.locator("#view")).to_have_value("review")
        expect(page.locator("article")).to_have_count(1)
        expect(page.get_by_role("heading", name="Missing", exact=True)).to_be_visible()
        expect(page.get_by_role("heading", name="Known", exact=True)).to_have_count(0)
        page.locator("#excluded").check()
        expect(page.get_by_role("heading", name="Excluded Vendor", exact=True)).to_be_visible()
        page.locator("#excluded").uncheck()
        page.locator("#view").select_option("resolved")
        expect(page.get_by_role("heading", name="Known", exact=True)).to_be_visible()
        page.locator("#view").select_option("review")
        page.get_by_role("combobox", name="Action for Missing").select_option("map")
        page.get_by_role("textbox", name="Filter destinations").fill("new live")
        page.get_by_role("combobox", name="Destination", exact=True).select_option("s3")
        page.get_by_role("button", name="Stage decision", exact=True).click()
        expect(page.locator("#count")).to_have_text("1 staged decision(s)")
        page.locator("#view").select_option("staged")
        expect(page.get_by_role("heading", name="Missing", exact=True)).to_be_visible()
        with page.expect_download() as event:
            page.locator("#export").click()
        download = event.value
        file = Path(folder) / "decisions.json"
        download.save_as(file)
        payload = json.loads(file.read_text(encoding="utf-8"))
        assert payload["proposal_only"] is True
        assert payload["source_hash"] == "synthetic-source-hash"
        assert payload["workbook_hash"] == "synthetic-workbook-hash"
        assert len(payload["decisions"]) == 1
        decision = payload["decisions"][0]
        assert decision["destination_uuid"] == "s3"
        assert set(decision["affected_item_ids"]) == {"2", "3"}
        assert decision["source_key"] == ["9", "missing"]
        page.get_by_role("button", name="Unstage", exact=True).click()
        expect(page.locator("#count")).to_have_text("0 staged decision(s)")
        page.locator("#restore").set_input_files(str(file))
        expect(page.locator("#count")).to_have_text("1 staged decision(s)")
        expect(page.locator("#restore-status")).to_contain_text("Restored 1")
        page.get_by_role("button", name="Unstage", exact=True).click()
        payload["source_hash"]="wrong"
        file.write_text(json.dumps(payload),encoding="utf-8")
        page.locator("#restore").set_input_files(str(file))
        expect(page.locator("#restore-status")).to_contain_text("Draft not loaded")
        expect(page.locator("#count")).to_have_text("0 staged decision(s)")
        assert not errors, errors
        browser.close()
    print("PASS: real Chromium default review, hidden mapped/excluded groups, verified destination filtering, staging, proposal download, and unstage.")


if __name__ == "__main__":
    main()
