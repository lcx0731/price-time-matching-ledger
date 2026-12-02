import json
import subprocess


def test_installed_cli_and_example_outputs(tmp_path):
    result = subprocess.run(["matching-audit", "--output", str(tmp_path / "audit")], cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    report = json.loads((tmp_path / "audit/metrics.json").read_text())
    assert report["all_scenarios_passed_per_event_audit_and_json_replay"]
    assert report["execution_policies"]["Market IOC"]["filled_vwap_ticks"] == "508/5"
    assert json.loads(result.stdout)["queue_edits"]["Reduce in place"]["edited_order_filled"] == 3
    assert (tmp_path / "audit/matching_audit.png").stat().st_size > 10000
