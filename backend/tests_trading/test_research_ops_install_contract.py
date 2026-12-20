"""Static install contracts for research automation and feed remediation."""

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_watchdog_requires_consecutive_polls_of_the_same_process(tmp_path):
    script = ROOT / "scripts/pi-feed-watchdog.sh"
    harness = r"""
    systemctl() {
        case "$*" in
          *ActiveEnterTimestamp*) echo boot ;;
          *MainPID*) cat "$HOME/pid" ;;
        esac
    }
    date() {
        if [ "$1" = -d ]; then echo 100; else echo 1000; fi
    }
    curl() {
        echo "$NEXT" > "$HOME/pid"
        echo "$STATUS"
    }
    kill() { echo "signal $book $1"; }
    source "$1"
    """
    stale = '{"bots":[{"timeout_s":10,"bars_silent_s":90,"quote_alive_until":"2099-01-01T00:00:00+00:00"}]}'

    def poll(pid, status=stale, next_pid=None):
        (tmp_path / "pid").write_text(str(pid))
        return subprocess.run(
            ["bash", "-c", harness, "watchdog", str(script)],
            env={"HOME": str(tmp_path), "NEXT": str(next_pid or pid), "STATUS": status},
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()

    assert not poll(100)
    assert not poll(101)
    assert not poll(101, stale.replace("2099", "2000"))
    assert not poll(101)
    assert not poll(101, '{"bots":[{"timeout_s":10,"bars_silent_s":90}]}')
    assert not poll(101)
    assert not poll(101, "offline")
    assert not poll(101)
    assert not poll(101, next_pid=102)
    assert not poll(102, "offline")
    assert not poll(102)
    assert poll(102) == [f"signal {book} 102" for book in ("main", "crypto", "tradflow")]


def test_release_installer_wires_nightly_validation_grid():
    text = (ROOT / "scripts/pi-release-install.sh").read_text()
    assert "/etc/systemd/system/hedgefund-validate-grid.service" in text
    assert 'ExecStart=$RELEASE_DIR/scripts/pi-validate-grid.sh "$RELEASE_DIR/backend"' in text
    assert "OnCalendar=*-*-* 02:20:00 UTC" in text
    enable_block = text[text.index("sudo systemctl enable --now hedgefund-web"):text.index("systemctl --user enable --now")]
    assert "hedgefund-validate-grid.timer" in enable_block
    grid = (ROOT / "scripts/pi-validate-grid.sh").read_text()
    assert "DAYS=365" in grid
    assert '--days "$DAYS"' in grid
    assert 'collect_trad_asset_quant.py --days "$DAYS"' in grid


def test_release_installer_wires_feed_watchdog_without_trading_or_promotion():
    text = (ROOT / "scripts/pi-release-install.sh").read_text()
    assert "/etc/systemd/system/hedgefund-feed-watchdog.service" in text
    assert "ExecStart=$RELEASE_DIR/scripts/pi-feed-watchdog.sh" in text
    assert "OnUnitActiveSec=5min" in text
    enable_block = text[text.index("sudo systemctl enable --now hedgefund-web"):text.index("systemctl --user enable --now")]
    assert "hedgefund-feed-watchdog.timer" in enable_block
    service_block = text[text.index("hedgefund-feed-watchdog.service"):text.index("scaledown_unit()")]
    assert "register" not in service_block
    assert "promote" not in service_block


def test_legacy_installer_bootstrap_and_ops_check_include_research_timers():
    installer = (ROOT / "scripts/pi-install-units.sh").read_text()
    bootstrap = (ROOT / "scripts/pi-bootstrap.sh").read_text()
    ops = (ROOT / "scripts/pi-ops-check.sh").read_text()
    for name in (
        "hedgefund-validate-grid.service",
        "hedgefund-validate-grid.timer",
        "hedgefund-feed-watchdog.service",
        "hedgefund-feed-watchdog.timer",
    ):
        assert name in installer
    deploy = (ROOT / "scripts/deploy-pi.sh").read_text()
    assert "hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer" in bootstrap
    assert "hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer" in ops
    assert "systemctl enable --now hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer" in deploy
    assert "feed watchdog ordered" in ops


def test_committed_research_units_are_low_privilege_oneshots():
    validate = (ROOT / "deploy/systemd/hedgefund-validate-grid.service").read_text()
    watchdog = (ROOT / "deploy/systemd/hedgefund-feed-watchdog.service").read_text()
    assert "Type=oneshot" in validate
    assert "pi-validate-grid.sh /home/dawe/HedgeFund/backend" in validate
    assert "Nice=10" in validate
    assert "IOSchedulingClass=idle" in validate
    assert "Type=oneshot" in watchdog
    assert "pi-feed-watchdog.sh" in watchdog


def test_feed_watchdog_reads_runner_written_api_feed_state_and_user_bus():
    text = (ROOT / "scripts/pi-feed-watchdog.sh").read_text()
    assert "XDG_RUNTIME_DIR" in text
    assert ".get('bots', [])" in text
    assert "bars_silent_s" in text
    assert "never_delivered" in text
    assert "ActiveEnterTimestamp" in text
    assert "threshold_s = 2 * timeout_s" in text
    assert "$HOME/.local/state/hedgefund" in text
    assert "/tmp/hf-feed-watchdog" not in text
    assert "systemctl --user show -p MainPID" in text
