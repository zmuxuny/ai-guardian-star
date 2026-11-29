"""Export private board observations as the existing five-minute rule CSV."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from src.routine_sampling import export_csv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--start', type=datetime.fromisoformat)
    parser.add_argument('--end', type=datetime.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(export_csv(args.db, args.output, args.start, args.end)))


if __name__ == '__main__':
    main()
