"""Read-only offline diagnostics. Inputs are local journal and snapshot receipts, never live providers."""
import argparse
import json
from pathlib import Path

from bankrotai.services.catalogue_reconciliation import (
    compare_historical_inventory, coverage, load_journal, reconcile_journal, snapshot_index, snapshot_state,
)
from bankrotai.services.electro_catalogue_replay import replay_electro


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--electro-directory", type=Path)
    parser.add_argument("--historical-inventory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    snapshot_meta, index = snapshot_index(args.manifest, args.snapshot)
    journal_meta, records = load_journal(args.journal)
    result = {"snapshot": snapshot_meta, "journal": journal_meta,
              "temporal_relationship": "independent_timestamps_comparison_not_same_time_loss_proof",
              "sources": [reconcile_journal(record, index) for record in records]}
    if args.electro_directory:
        electro = replay_electro(args.electro_directory)
        if args.historical_inventory:
            electro["same_sample_comparison"] = compare_historical_inventory(electro, args.historical_inventory)
        for row in electro["publications"]:
            row["active_snapshot"] = snapshot_state(index, electro["source"], row["id"])
        confirmed = [row for row in electro["publications"] if row["sale_property_confirmed"] is True]
        electro["confirmed_property_to_active_map"] = coverage(confirmed, index, electro["source"])
        result["electro_replay"] = electro
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps({r["source"]: {"issues": r["issues"], "publications": r["unique_normalized_publications"]}
                      for r in result["sources"]}, ensure_ascii=True))
    if "electro_replay" in result:
        electro = result["electro_replay"]
        print(json.dumps({"electro": electro["counts"], "outcomes": electro["outcomes"],
                          "active_map": electro["confirmed_property_to_active_map"],
                          "same_sample": electro.get("same_sample_comparison")}, ensure_ascii=True))


if __name__ == "__main__":
    main()
