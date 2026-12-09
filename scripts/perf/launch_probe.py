"""Execute exactly the product main entry; probe is selected only by its env flag."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import main

raise SystemExit(main())
