"""Manual test script for the Dobiss TCP client.

Development tool only — lives outside custom_components/ so it is not
shipped to users via HACS.

Usage: python3 scripts/test_dobiss.py [ip] [port]
"""

import asyncio
import sys
import time
from pathlib import Path

# Make the integration's dobiss.py importable from this location.
sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "custom_components" / "dobiss")
)

import dobiss  # noqa: E402

DEFAULT_IP = "192.168.1.118"
DEFAULT_PORT = 10001


async def main():
    # IP address of the installation
    ip = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_IP
    # TCP port
    port = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_PORT

    d = dobiss.DobissSystem(ip, port)
    await d.connect()
    await d.importFullInstallation()
    d.disconnect()

    while True:
        await d.pollAllStatus()
        print(f"time: {time.time()} value: {d.values}")
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
