"""Check the public evidence index after Vercel's asynchronous Git build."""
import re
import time
from pathlib import Path
from urllib.request import urlopen

URL = "https://hedgefund-evidence.vercel.app/"


def normalized(html: bytes) -> bytes:
    return re.sub(rb"generated \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC", b"generated UTC", html)


if __name__ == "__main__":
    expected = normalized(Path("portal/dist/index.html").read_bytes())
    for attempt in range(12):
        try:
            with urlopen(URL, timeout=10) as response:
                if normalized(response.read()) == expected:
                    print("Public evidence index matches the build")
                    break
        except OSError as error:
            print(f"Portal unavailable: {error}")
        if attempt < 11:
            time.sleep(10)
    else:
        raise SystemExit("Public portal did not match the evidence build")
