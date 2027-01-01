"""Read one already open Chrome document on Windows. No browser actions or network."""
import argparse
import json
from pathlib import Path
import subprocess

from bankrotai.connectors.registry.fedresurs_visible import visible_prices
from bankrotai.connectors.registry.fedresurs_browser_demo import _guid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guid", type=_guid)
    parser.add_argument("number")
    args = parser.parse_args()
    command = Path(__file__).with_name("read_fedresurs_document.ps1")
    raw = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(command), args.guid],
                         check=True, stdout=subprocess.PIPE, timeout=25).stdout
    doc = json.loads(raw.decode("utf-8-sig"))
    result = visible_prices(doc["url"], doc["title"], doc["document"], guid=args.guid, number=args.number)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
