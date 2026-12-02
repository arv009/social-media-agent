"""Import LinkedIn analytics exports (.xlsx) and retrain: python scripts/import_linkedin.py FILE [FILE ...]"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
from social_agent import linkedin_export, training  # noqa: E402

if __name__ == "__main__":
    files = [Path(f) for f in sys.argv[1:]]
    if not files:
        sys.exit(__doc__)
    print(linkedin_export.import_files([(f.name, f) for f in files]))
    print(training.retrain())
