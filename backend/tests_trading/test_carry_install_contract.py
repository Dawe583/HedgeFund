"""Static install contracts for the rejected carry evidence collector."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_committed_carry_unit_pins_central_book_and_refuses_other_venues():
    text = (ROOT / "deploy/systemd/hedgefund-carry-paper.service").read_text()
    central = "/home/dawe/HedgeFund/backend/data/carry-paper/book.db"
    assert f"--path {central}" in text
    assert "--perp-venue hyperliquid" in text
    assert "tick --enter --require-perp-venue hyperliquid" in text


def test_release_installer_does_not_start_carry_and_pins_central_book():
    text = (ROOT / "scripts/pi-release-install.sh").read_text()
    central = "$STATE_BACKEND/data/carry-paper/book.db"
    assert f"--path {central}" in text
    assert "tick --enter --require-perp-venue hyperliquid" in text
    enable_line = next(line for line in text.splitlines() if "sudo systemctl enable --now hedgefund-web" in line)
    enable_block = text[text.index(enable_line):text.index("systemctl --user enable --now", text.index(enable_line))]
    assert "hedgefund-carry-paper.timer" not in enable_block
    assert "opt in explicitly" in text


def test_legacy_bootstrap_does_not_start_carry():
    text = (ROOT / "scripts/pi-bootstrap.sh").read_text()
    systemd_lines = [line for line in text.splitlines() if line.startswith("sudo systemctl")]
    assert all("hedgefund-carry-paper.timer" not in line for line in systemd_lines)
