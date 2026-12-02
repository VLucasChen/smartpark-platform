"""The headline numbers in docs/EVALUATION.md must be the ones the committed per-image results give."""
import csv
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "docs" / "EVALUATION.md").read_text()


def _rows(name):
    with (ROOT / "results" / "evaluation" / name).open() as fh:
        return [{k: (v if k == "image" else int(v)) for k, v in r.items()} for r in csv.DictReader(fh)]


@pytest.mark.parametrize("name", ["acpds_448.csv", "cnr_ext_448.csv"])
def test_headline_numbers_match_the_results(name):
    rows = _rows(name)
    n = len(rows)
    spaces = sum(r["spaces"] for r in rows)
    matched = sum(r["matched"] for r in rows)
    correct = sum(r["matched_correct"] for r in rows)
    expected = [
        f"{matched} of {spaces:,}",                                          # spaces matched to a box
        f"({100 * matched / spaces:.1f}%)",
        f"{sum(r['boxes'] for r in rows) / n:.2f}",                         # boxes per image
        f"{sum(1 for r in rows if r['boxes'] == 0)} of {n} images",
        f"{sum(r['true_free'] for r in rows) / n:.1f} and {sum(r['reported_free'] for r in rows) / n:.1f}",
        f"{100 * correct / matched:.1f}% of {matched}",                      # accuracy on matched spaces
        f"{100 * correct / spaces:.1f}%",                                    # end to end
    ]
    missing = [s for s in expected if s not in PAGE]
    assert not missing, f"docs/EVALUATION.md does not show {missing} from {name}"
