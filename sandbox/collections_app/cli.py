"""python -m collections_app.cli <endpoint> '<json params>'  -> prints JSON."""
import json
import sys

from collections_app.api import ENDPOINTS

if __name__ == "__main__":
    name, params = sys.argv[1], json.loads(sys.argv[2] if len(sys.argv) > 2 else "{}")
    print(json.dumps(ENDPOINTS[name](**params)))
