import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.monitoring.folder_lint import (
    classify_file_destination,
    is_correspondence_folder,
    lint_folder,
    lint_folder_rule2,
)


def _file(name):
    return {"name": name, "file": {"mimeType": "application/octet-stream"}}


def _folder(name):
    return {"name": name, "folder": {"childCount": 0}}


def test_correspondence_folder_detection():
    assert is_correspondence_folder("Correspondence with Court - SMITH")
    assert is_correspondence_folder("Correspondences - SMITH")
    assert is_correspondence_folder("LAA Correspondences - SMITH")
    assert not is_correspondence_folder("Client's Docs - SMITH")
    assert not is_correspondence_folder("Court Orders - SMITH")
    assert not is_correspondence_folder("")


def test_lint_flags_non_pdf_files_in_correspondence_folder():
    items = [
        _file("2026-06-01 Letter to client.pdf"),
        _file("scan.jpg"),
        _file("draft.docx"),
        _folder("Old Stuff"),
    ]
    findings = lint_folder("Clients/Correspondence with Court - SMITH", items)
    assert {f["name"] for f in findings} == {"scan.jpg", "draft.docx"}
    assert all(f["rule"] == "pdf_only_correspondence" for f in findings)


def test_pdf_only_folder_has_no_findings_case_insensitive():
    items = [_file("a.pdf"), _file("b.PDF")]
    assert lint_folder("Clients/Correspondences - SMITH", items) == []


def test_non_correspondence_folder_is_skipped():
    items = [_file("draft.docx")]
    assert lint_folder("Clients/Client's Docs - SMITH", items) == []


def test_folder_entries_never_flagged_even_without_extension():
    items = [_folder("Archive"), _file("README")]
    findings = lint_folder("Clients/Correspondence with Court - SMITH", items)
    assert [f["name"] for f in findings] == ["README"]
    assert findings[0]["ext"] == "(none)"



def test_classify_laa_evidence_patterns():
    assert classify_file_destination("LAA Evidence pack - SMITH.pdf") == "laa_evidence"
    assert classify_file_destination("Gateway Evidence - JONES.pdf") == "laa_evidence"
    assert classify_file_destination("Legal Aid Application - SMITH.pdf") == "laa_evidence"
    assert classify_file_destination("CW1 form - SMITH.pdf") == "laa_evidence"
    assert classify_file_destination("CW2 - JONES.pdf") == "laa_evidence"
    assert classify_file_destination("Notice of Issue - SMITH.pdf") == "laa_evidence"
    assert classify_file_destination("Civil Legal Advice confirmation - SMITH.pdf") == "laa_evidence"
    assert classify_file_destination("Means Test results.pdf") == "laa_evidence"


def test_classify_finance_patterns():
    assert classify_file_destination("Invoice - SMITH.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Fee Note 2026-06-01 - JONES.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Fee Notes - SMITH.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Receipt - SMITH.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Disbursement record.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Statement of Account - JONES.pdf") == "invoice_fee_notes"
    assert classify_file_destination("Counsel fee schedule.pdf") == "invoice_fee_notes"


def test_classify_no_match_for_ordinary_correspondence():
    assert classify_file_destination("Letter to client 2026-06-01.pdf") is None
    assert classify_file_destination("Court email 2026-05-14.pdf") is None
    assert classify_file_destination("Witness Statement - SMITH.pdf") is None
    assert classify_file_destination("Service confirmation.pdf") is None


def test_classify_laa_word_boundary_avoids_false_positives():
    assert classify_file_destination("delay notice.pdf") is None
    assert classify_file_destination("balaal.pdf") is None



def test_rule2_detects_laa_evidence_in_correspondence_folder():
    items = [
        _file("Letter to client.pdf"),
        _file("LAA Evidence - SMITH.pdf"),
        _file("Gateway Evidence - SMITH.pdf"),
    ]
    findings = lint_folder_rule2("Clients/Correspondence with Client - SMITH", items)
    assert {f["name"] for f in findings} == {
        "LAA Evidence - SMITH.pdf",
        "Gateway Evidence - SMITH.pdf",
    }
    assert all(f["rule"] == "laa_routing" for f in findings)
    assert all(f["dest_type"] == "laa_evidence" for f in findings)


def test_rule2_detects_finance_doc_in_correspondence_folder():
    items = [_file("Invoice 001 - SMITH.pdf")]
    findings = lint_folder_rule2("Clients/Correspondences - SMITH", items)
    assert len(findings) == 1
    assert findings[0]["dest_type"] == "invoice_fee_notes"
    assert "Invoice and Fee Notes" in findings[0]["suggested_action"]


def test_rule2_ignores_non_correspondence_folders():
    items = [_file("LAA Evidence - SMITH.pdf")]
    assert lint_folder_rule2("Clients/Client's Docs - SMITH", items) == []


def test_rule2_skips_non_pdf_files():
    items = [_file("Invoice - SMITH.docx")]
    findings = lint_folder_rule2("Clients/Correspondences - SMITH", items)
    assert findings == []


def test_rule2_skips_subfolders():
    items = [_folder("LAA Evidence")]
    assert lint_folder_rule2("Clients/Correspondences - SMITH", items) == []


def test_rule2_clean_correspondence_folder_returns_empty():
    items = [
        _file("2026-06-01 Letter to court.pdf"),
        _file("2026-06-10 Reply from court.pdf"),
    ]
    assert lint_folder_rule2("Clients/Correspondence with Court - SMITH", items) == []


from tools.monitoring.folder_lint import is_client_statement_name, lint_clients_docs, lint_statement_strays


def test_client_statement_names():
    for name in ("WS.SMITH.pdf", "WS2(Signed).SMITH.docx", "Draft-OO-Statement-Smith.pdf", "Witness Statement - Applicant.pdf",
                 "Supplementary statement.docx", "Further-Statement.pdf"):
        assert is_client_statement_name(name), name
    for name in ("Statement-of-Service-13.08.26-SMITH.pdf", "Statement of Means.pdf", "Inv-1-2-3.pdf", "Screenshot_1.jpg", "Charging Bundles Table.pdf"):
        assert not is_client_statement_name(name), name


def test_clients_docs_flags_anything_that_is_not_a_statement():
    items = [_file("WS.SMITH.pdf"), _file("Inv-973-0027937-06-10-2026.pdf"), _file("Undertaking 1.pdf"), _folder("Exhibits")]
    found = lint_clients_docs("Clients/Smith/Client's-Docs-SMITH", items)
    assert [f["name"] for f in found] == ["Inv-973-0027937-06-10-2026.pdf", "Undertaking 1.pdf"]
    assert {f["rule"] for f in found} == {"clients_docs_not_statement"}
    assert lint_clients_docs("Clients/Smith/Court-Orders-SMITH", items) == []


def test_our_statement_in_court_orders_or_other_sides_docs_is_a_stray_unless_named_sealed():
    items = [_file("WS.SMITH.pdf"), _file("Sealed WS.SMITH.pdf"), _file("Order 12.10.26.pdf"), _file("Statement-of-Service-1-SMITH.pdf")]
    for folder in ("Clients/Smith/Court-Orders-(FLA)-SMITH", "Clients/Smith/Other-Side's-Docs-SMITH"):
        assert [f["name"] for f in lint_statement_strays(folder, items)] == ["WS.SMITH.pdf"]
    assert lint_statement_strays("Clients/Smith/Client's-Docs-SMITH", items) == []


def test_index_report_reads_the_index_and_names_no_client(monkeypatch):
    import contextlib
    import sqlite3

    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import ops_db
    from tools.monitoring import folder_lint

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE onedrive_items (item_id TEXT, name TEXT, path TEXT, parent_item_id TEXT, item_type TEXT, deleted_at_utc TEXT)")
    rows = [
        ("m1", "Smith", "Live/Smith", "root", "folder"),
        ("cd", "Client's-Docs-SMITH", "Live/Smith/Client's-Docs-SMITH", "m1", "folder"),
        ("co", "Court-Orders-(FLA)-SMITH", "Live/Smith/Court-Orders-(FLA)-SMITH", "m1", "folder"),
        ("f1", "WS.SMITH.pdf", "x", "cd", "file"),
        ("f2", "Inv-1-2-3.pdf", "x", "cd", "file"),
        ("f3", "WS.SMITH.pdf", "x", "co", "file"),
        ("f4", "Order.pdf", "x", "co", "file"),
    ]
    db.executemany("INSERT INTO onedrive_items VALUES (?,?,?,?,?,NULL)", rows)

    @contextlib.contextmanager
    def connect(path=None):
        yield db

    monkeypatch.setattr(ops_db, "connect", connect)
    report = folder_lint.index_report()
    assert report["findings"] == {"clients_docs_not_statement": 1, "own_statement_stray": 1}
    assert report["matters"] == {"clients_docs_not_statement": 1, "own_statement_stray": 1}
    assert all(len(r["matter"]) == 8 for r in report["rows"])
