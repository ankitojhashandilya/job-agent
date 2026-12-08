"""Inspect saved discovery versions and verified field-recovery experience."""

import json

from agent.experience import Experience
from discovery_cache import DiscoveryCache
from discovery_state import DiscoveryState


def main():
    DiscoveryCache().import_legacy()
    print(
        json.dumps(
            {
                "saved_work": DiscoveryCache().stats(),
                "application_learning": Experience().stats(),
                "latest_discovery": DiscoveryState().report(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
