"""What upload.js says and does when an upload fails, waits or is chosen again."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from odoo_open_file_upload import web

HARNESS = Path(__file__).with_name("upload_js_states.js")
WAIT = "Connection lost. The upload continues by itself."
LOST = "There is no connection. Try again."
STOPPED = "The upload stopped. Try again."

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def run(scenario):
    out = subprocess.run(
        ["node", str(HARNESS), str(web.path() / "upload.js"), scenario],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout)


def _waiting(name, on):
    return {
        "type": "waiting",
        "name": name,
        "waiting": on,
        "message": WAIT if on else None,
    }


def test_a_product_hears_the_waiting_start_and_end():
    out = run("waiting")
    assert out["events"] == [
        _waiting("a.zip", True),
        _waiting("a.zip", False),
        _waiting("a.zip", True),
        _waiting("a.zip", False),
        {"type": "error", "name": "a.zip", "reason": "unreachable", "message": LOST},
    ]
    assert (out["first"], out["after"], out["last"]) == (WAIT, "", f"a.zip: {LOST}")


def test_the_waiting_ends_when_bytes_move_again():
    out = run("progress")
    assert out["lines"] == ["", WAIT, WAIT, WAIT, "", WAIT, WAIT, ""]
    kinds = [e.get("waiting", e["type"]) for e in out["events"]]
    assert kinds == [True, False, True, False, "error"]


def test_done_and_error_come_after_uppy_let_go():
    assert run("destroyed_in_handler")["within"] == [["error", False], ["done", False]]


def test_offline_is_waiting_for_every_file_under_way():
    out = run("offline")
    assert out["events"] == [_waiting(f"{n}.zip", on) for on in (True, False) for n in "ab"]
    assert (out["first"], out["after"]) == (WAIT, "")


def test_removing_the_last_waiting_file_clears_the_line():
    out = run("removed_waiting")
    assert (out["first"], out["after"]) == (WAIT, "")
    assert out["events"][-1] == _waiting("b.zip", False)


def test_removing_a_failed_file_clears_its_line_only():
    out = run("removed_failed")
    assert (out["first"], out["after"]) == (f"a.zip: {STOPPED}", "")


def test_another_files_retry_does_not_wipe_a_failure():
    assert run("other_file_retries")["first"] == f"a.zip: {STOPPED}"


def test_tries_are_counted_anew_after_every_part():
    out = run("counts_per_part")
    assert out["retries"] == 6  # two delays, six lost lines with a part in between
    assert not [e for e in out["events"] if e["type"] == "error"]


def test_a_programming_error_is_logged_not_shown():
    out = run("raw_text")
    assert out["last"] == f"a.zip: {STOPPED}"
    assert out["events"] == [
        {"type": "error", "name": "a.zip", "reason": "failed", "message": STOPPED}
    ]
    assert "x is not a function" in out["logged"][0]


def test_what_the_bucket_says_is_final_or_not():
    full = "a.zip: The storage is full. Try again later."
    assert run("bucket_says")["said"] == [*["goes on"] * 4, full, full, f"a.zip: {STOPPED}"]


def test_a_put_whose_answer_got_lost_goes_to_the_same_key():
    out = run("put_again")
    assert out["urls"] == ["u1", "u1", "u2"]
    assert out["events"][-1]["key"] == "p/2"


def test_complete_that_says_done_is_not_asked_twice():
    out = run("done_already")
    assert out["posts"] == ["complete"]
    assert [e["type"] for e in out["events"]] == ["done"]


def test_the_same_file_goes_on():
    out = run("resume_same")
    assert out["resumed"] is True
    assert len(out["record"].pop("mark")) == 64
    out["record"].pop("at")
    assert out["record"] == {"key": "p/k", "uploadId": "U", "size": 20 << 20, "sizeSig": "S"}


@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_another_file_of_the_same_name_size_and_date_starts_over(where):
    assert run(f"resume_{where}")["resumed"] is False


def test_without_crypto_nothing_is_resumed_or_remembered():
    assert run("resume_no_crypto")["resumed"] is False
    assert run("record_no_crypto")["record"] == 0


def test_a_tampered_record_is_dropped():
    out = run("resume_tampered")
    assert out["resumed"] == [False] * 9
    assert out["left"] == [False] * 9
